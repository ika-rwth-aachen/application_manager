# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

"""Kopf operator for the Custom Resource 'mqttconnections'.

The spec of an 'mqttconnections' Custom Resource declares the complete desired state of an MQTT Connection, which is
shared by its requesters:
  - 'requests': requests by request key, each with the ID of its requester ('requesterId', e.g., an approaching
    vehicle) and the topics to be bridged for it as explicit pairs of ROS and MQTT topic ({'rosTopic', 'mqttTopic'}):
    'ros2mqtt' (bridged by the source client) and 'mqtt2ros' (bridged by the target client)
  - 'charts': chart of both clients (type 'TYPE_MQTT'), with reference ('chart') and version ('chartVersion')
  - 'sourceClient': Helm values of the source MQTT client, which bridges ROS topics to the MQTT broker
    (chart 'mqtt-client'), without the bridged topics
  - 'targetClient': Helm values of the target MQTT client, which bridges MQTT topics from the MQTT broker to ROS
    (chart 'mqtt-client'), without the bridged topics

The operator bridges the topics of all requests: it merges the topic pairs of all requests and sets them in the ROS
configuration of the clients (ROS parameter 'bridge'). So, requests with different topics (e.g., of different
applications) do not overwrite each other, and the topics of a withdrawn request are not bridged anymore. The clients
read their topics only at startup, so a client is restarted when its topics change.

Both clients are deployed as separate Helm releases. A client without bridged topics is not deployed (e.g., if no
request needs a topic in this direction). See 'operator_utils' for the reconciliation of the Helm releases and the
status.
"""

import asyncio
from collections.abc import Iterable, Mapping
from typing import Optional

import kopf
from operator_utils import (
    HelmReleaseDefinition,
    initialize_operator,
    reconcile_helm_releases,
    set_ros_parameters_checksum,
    uninstall_helm_releases,
    update_ros_parameters,
)

GROUP = "ika.rwth-aachen.de"
VERSION = "v1"
PLURAL = "mqttconnections"
LOG_PREFIX = "[MQTT Connection Operator]"

SPEC_KEY_SOURCE_CLIENT = "sourceClient"
SPEC_KEY_TARGET_CLIENT = "targetClient"

# Helm releases of the Custom Resource, one per ITS service (named after the Custom Resource)
RELEASE_DEFINITIONS = (
    HelmReleaseDefinition(
        spec_key=SPEC_KEY_SOURCE_CLIENT,
        app_type="TYPE_MQTT",
        release_suffix="-source",
    ),
    HelmReleaseDefinition(
        spec_key=SPEC_KEY_TARGET_CLIENT,
        app_type="TYPE_MQTT",
        release_suffix="-target",
    ),
)


@kopf.on.startup()
async def init(memo: kopf.Memo, **kwargs) -> None:
    """Initializes the operator on startup (configuration, Kubernetes client, Helm API, and Helm charts).

    Args:
        memo (kopf.Memo): A shared memory object for storing data across handlers
        **kwargs: Additional keyword arguments
    """
    await initialize_operator(memo, RELEASE_DEFINITIONS)


@kopf.on.create(GROUP, VERSION, PLURAL)
@kopf.on.update(GROUP, VERSION, PLURAL, field="spec")
async def reconcile_connection(memo, spec, status, meta, name, namespace, patch, logger, **kwargs) -> None:
    """Reconciles the MQTT Connection (Helm releases) with the spec of a Custom Resource 'mqttconnections'.

    Args:
        memo (kopf.Memo): A shared memory object for storing data across handlers
        spec (Mapping): The spec of the Custom Resource
        status (Mapping): The status of the Custom Resource
        meta (Mapping): The metadata of the Custom Resource
        name (str): The name of the Custom Resource (used for the Helm release names)
        namespace (str): The namespace of the Custom Resource (used as namespace of the Helm releases)
        patch (kopf.Patch): Patch applied to the Custom Resource after the handler (used to set the status)
        logger (logging.Logger): Logger of the Custom Resource
        **kwargs: Additional keyword arguments
    """
    await reconcile_helm_releases(
        memo,
        RELEASE_DEFINITIONS,
        spec,
        status,
        meta,
        name,
        namespace,
        patch,
        logger,
        LOG_PREFIX,
        configure_helm_values=configure_helm_values,
        plural=PLURAL,
    )


@kopf.on.delete(GROUP, VERSION, PLURAL)
async def delete_connection(memo, name, namespace, logger, **kwargs) -> None:
    """Handles the deletion of a Custom Resource 'mqttconnections' by uninstalling its Helm releases.

    Args:
        memo (kopf.Memo): A shared memory object for storing data across handlers
        name (str): The name of the Custom Resource (used for the Helm release names)
        namespace (str): The namespace of the Custom Resource (used as namespace of the Helm releases)
        logger (logging.Logger): Logger of the Custom Resource
        **kwargs: Additional keyword arguments
    """
    await uninstall_helm_releases(memo, RELEASE_DEFINITIONS, name, namespace, logger, LOG_PREFIX, plural=PLURAL)


def configure_helm_values(spec: Mapping, helm_values: dict) -> dict:
    """Sets the bridged topics of all requests in the ROS configuration of the source and the target MQTT client.

    A client without bridged topics is not deployed (its Helm values are emptied). A client whose topics change is
    restarted (checksum of its ROS configuration in its pod template).

    Args:
        spec (Mapping): The spec of the Custom Resource
        helm_values (dict): Helm values by 'spec_key' (modified in place)
    Returns:
        dict: Additional status fields (ROS topics bridged by the source and by the target client)
    """
    requests = spec.get("requests") or {}
    requests_ordered = [requests[request_key] or {} for request_key in sorted(requests)]
    ros2mqtt = merge_topic_pairs((request.get("ros2mqtt") for request in requests_ordered), key="rosTopic")
    mqtt2ros = merge_topic_pairs((request.get("mqtt2ros") for request in requests_ordered), key="mqttTopic")

    for spec_key, topic_pairs, bridge_config in (
        (SPEC_KEY_SOURCE_CLIENT, ros2mqtt, build_bridge_config_ros2mqtt(ros2mqtt)),
        (SPEC_KEY_TARGET_CLIENT, mqtt2ros, build_bridge_config_mqtt2ros(mqtt2ros)),
    ):
        if not topic_pairs:
            helm_values[spec_key] = {}
            continue
        update_ros_parameters(helm_values.get(spec_key), {"bridge": bridge_config})
        set_ros_parameters_checksum(helm_values[spec_key])

    return {
        "topicsRos2Mqtt": [pair["rosTopic"] for pair in ros2mqtt],
        "topicsMqtt2Ros": [pair["rosTopic"] for pair in mqtt2ros],
    }


def merge_topic_pairs(topic_pair_lists: Iterable[Optional[Iterable[Mapping]]], key: str) -> list[dict]:
    """Merges lists of topic pairs ({'rosTopic', 'mqttTopic'}) without duplicates, keeping the order of their first occurrence

    Topic pairs are identified by the topic the client subscribes to ('key'). If several pairs share this topic, the
    first one is used.

    Args:
        topic_pair_lists (Iterable[Iterable[Mapping]]): Lists of topic pairs (e.g., of all requests)
        key (str): Key identifying a topic pair, i.e., 'rosTopic' (source client) or 'mqttTopic' (target client)
    Returns:
        list[dict]: Merged topic pairs
    """
    merged = {}
    for topic_pairs in topic_pair_lists:
        for topic_pair in topic_pairs or []:
            merged.setdefault(topic_pair[key], {"rosTopic": topic_pair["rosTopic"], "mqttTopic": topic_pair["mqttTopic"]})
    return list(merged.values())


def build_bridge_config_ros2mqtt(topic_pairs: list[Mapping]) -> dict:
    """Builds the bridge configuration of the source client, which bridges ROS topics to the MQTT broker

    The bridge configuration is the ROS parameter 'bridge' of the 'mqtt_client'.

    Args:
        topic_pairs (list[Mapping]): Topic pairs ({'rosTopic', 'mqttTopic'}) to be bridged
    Returns:
        dict: Bridge configuration
    """
    return {
        "ros2mqtt": {
            "ros_topics": [pair["rosTopic"] for pair in topic_pairs],
            **{pair["rosTopic"]: {"mqtt_topic": pair["mqttTopic"]} for pair in topic_pairs},
        }
    }


def build_bridge_config_mqtt2ros(topic_pairs: list[Mapping]) -> dict:
    """Builds the bridge configuration of the target client, which bridges MQTT topics from the MQTT broker to ROS

    The bridge configuration is the ROS parameter 'bridge' of the 'mqtt_client'.

    Args:
        topic_pairs (list[Mapping]): Topic pairs ({'rosTopic', 'mqttTopic'}) to be bridged
    Returns:
        dict: Bridge configuration
    """
    return {
        "mqtt2ros": {
            "mqtt_topics": [pair["mqttTopic"] for pair in topic_pairs],
            **{pair["mqttTopic"]: {"ros_topic": pair["rosTopic"]} for pair in topic_pairs},
        }
    }


if __name__ == "__main__":
    asyncio.run(kopf.run())
