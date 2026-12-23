# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

"""Kopf operator for the Custom Resource 'objectfusions'.

The spec of an 'objectfusions' Custom Resource declares the complete desired state of the Object Fusion at a
location (e.g., an intersection):
  - 'location': ID of the location
  - 'locationInputs': input topics of the stationary sensors at the location (e.g., roadside units)
  - 'requests': requests by request key, each with the ID of its requester ('requesterId', e.g., an approaching
    vehicle) and its own input topics (EgoData, object lists, CAMs, CPMs: 'topicsEgoData', 'topicsObjectlist',
    'topicsCam', 'topicsCpm')
  - 'charts': charts of the ITS services by type ('TYPE_OBJECT_FUSION', 'TYPE_K8S_CONFIGMAP_WATCHER'), each with
    reference ('chart') and version ('chartVersion')
  - 'objectFusion': Helm values of the Object Fusion (chart 'object-fusion')
  - 'k8sConfigmapWatcher': Helm values of the K8s ConfigMap Watcher (chart 'k8s-configmap-watcher'), which
    applies changes of the ROS configuration to the running Object Fusion

Both ITS services are deployed as separate Helm releases. The Object Fusion fuses the input topics of the location and
of all requests. See 'operator_utils' for the reconciliation of the Helm releases and the status.
"""

import asyncio
from collections.abc import Mapping

import kopf
from operator_utils import (
    HelmReleaseDefinition,
    initialize_operator,
    merge_topics,
    reconcile_helm_releases,
    uninstall_helm_releases,
    update_ros_parameters,
)

GROUP = "ika.rwth-aachen.de"
VERSION = "v1"
PLURAL = "objectfusions"
LOG_PREFIX = "[Object Fusion Operator]"

# Key of the Helm values of the Object Fusion in the spec
SPEC_KEY_OBJECT_FUSION = "objectFusion"
# Helm releases of the Custom Resource, one per ITS service (named after the Custom Resource). The ROS configuration
# of the Object Fusion changes with the requests, so it is only changed while the Object Fusion is ready.
RELEASE_DEFINITIONS = (
    HelmReleaseDefinition(
        spec_key=SPEC_KEY_OBJECT_FUSION,
        app_type="TYPE_OBJECT_FUSION",
        wait_until_ready=True,
    ),
    HelmReleaseDefinition(
        spec_key="k8sConfigmapWatcher",
        app_type="TYPE_K8S_CONFIGMAP_WATCHER",
        release_suffix="-watcher",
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
async def reconcile_object_fusion(memo, spec, status, meta, name, namespace, patch, logger, **kwargs) -> None:
    """Reconciles the Object Fusion (Helm releases) with the spec of a Custom Resource 'objectfusions'.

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
async def delete_object_fusion(memo, name, namespace, logger, **kwargs) -> None:
    """Handles the deletion of a Custom Resource 'objectfusions' by uninstalling its Helm releases.

    Args:
        memo (kopf.Memo): A shared memory object for storing data across handlers
        name (str): The name of the Custom Resource (used for the Helm release names)
        namespace (str): The namespace of the Custom Resource (used as namespace of the Helm releases)
        logger (logging.Logger): Logger of the Custom Resource
        **kwargs: Additional keyword arguments
    """
    await uninstall_helm_releases(memo, RELEASE_DEFINITIONS, name, namespace, logger, LOG_PREFIX, plural=PLURAL)


# Input topics of the Object Fusion: key in the spec ('locationInputs', 'requests') and in the status, and ROS
# parameter of the Object Fusion in the dynamic mode (below 'additional_inputs')
INPUT_TOPICS = (
    ("topicsEgoData", "topics_egodata"),
    ("topicsObjectlist", "topics_objectlist"),
    ("topicsCam", "topics_cam"),
    ("topicsCpm", "topics_cpm"),
)


def configure_helm_values(spec: Mapping, helm_values: dict) -> dict:
    """Sets the input topics of the location and of all requests in the ROS configuration of the Object Fusion.

    Empty lists are left out: ROS 2 cannot infer their type and the Object Fusion would not start.

    Args:
        spec (Mapping): The spec of the Custom Resource
        helm_values (dict): Helm values by 'spec_key' (modified in place)
    Returns:
        dict: Additional status fields (input topics of the Object Fusion)
    """
    topics = {key: merge_input_topics(spec, key) for key, _ in INPUT_TOPICS}
    update_ros_parameters(
        helm_values.get(SPEC_KEY_OBJECT_FUSION),
        {
            "additional_inputs": {parameter: topics[key] for key, parameter in INPUT_TOPICS if topics[key]},
        },
    )
    return topics


def merge_input_topics(spec: Mapping, key: str) -> list[str]:
    """Merges the input topics of the location and of all requests without duplicates.

    The order is deterministic (location first, then requests ordered by request key), so that unchanged
    inputs do not lead to a changed ROS configuration.

    Args:
        spec (Mapping): The spec of the Custom Resource
        key (str): Key of the input topics, e.g., 'topicsEgoData', 'topicsObjectlist', 'topicsCam', or 'topicsCpm'
    Returns:
        list[str]: Merged input topics
    """
    requests = spec.get("requests") or {}
    return merge_topics(
        (spec.get("locationInputs") or {}).get(key),
        *[(requests[requester_id] or {}).get(key) for requester_id in sorted(requests)],
    )


if __name__ == "__main__":
    asyncio.run(kopf.run())
