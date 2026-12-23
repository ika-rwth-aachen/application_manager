#!/usr/bin/env python3

# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

import copy
import hashlib
import re
from typing import Optional

import yaml

# Zenoh session settings of all ITS services: no shared memory
ZENOH_CONFIG_OVERRIDES = {"transport/shared_memory/enabled": False}


def multiple_replace(text: str, replacement_dict: dict) -> str:
    """Replaces multiple strings in a text

    Args:
        text (str): Text where the replacements should be made
        replacement_dict (dict): Dictionary with the replacements
    Returns:
        str: Text with the replacements made
    """
    for old, new in replacement_dict.items():
        text = text.replace(old, new)
    return text


def build_ros_config_literal_string(
    ros_node_name: str,
    ros_namespace: str,
    ros_parameters: dict,
) -> str:
    r"""Builds the literal ROS parameter YAML string (Helm value 'openadservice.rosParamFileData') for a ROS node

    Args:
        ros_node_name (str): Name of the ROS node the parameters apply to
        ros_namespace (str): ROS namespace of the ROS node
        ros_parameters (dict): The node's 'ros__parameters', e.g. using dotted keys like
            'prediction.model_repository'
    Returns:
        str: YAML-formatted ROS parameter file content,
            e.g. '/perception/point_cloud_object_detection:\n  ros__parameters:\n    ...'
    """
    ros_namespace = (ros_namespace or "").strip("/")
    ros_node_name = (ros_node_name or "").lstrip("/") or "**"
    fully_qualified_node_name = f"/{ros_namespace}/{ros_node_name}" if ros_namespace else f"{ros_node_name}"

    ros_config = {fully_qualified_node_name: {"ros__parameters": ros_parameters}}
    return yaml.safe_dump(ros_config, default_flow_style=False, sort_keys=False)


def get_request_key(requester_id: str, deployment_request_id: str) -> str:
    """Returns the key of a request in the spec of a Custom Resource ('spec.requests').

    A request is identified by its requester and its DeploymentRequest, so that a requester can request the same
    shared service via several DeploymentRequests (e.g., via several applications) and withdraw them independently.

    Args:
        requester_id (str): ID of the requester
        deployment_request_id (str): ID of the DeploymentRequest
    Returns:
        str: Key of the request, i.e., '<requester ID>@<DeploymentRequest ID>'
    """
    return f"{requester_id}@{deployment_request_id}"


def build_requests(
    requester_ids: list[str],
    deployment_request_id: str,
    request: Optional[dict] = None,
    withdraw: bool = False,
) -> dict:
    """Builds the requests of a Custom Resource ('spec.requests')

    The requests are applied as JSON merge patch, so that the requests of other requesters and of other
    DeploymentRequests are kept.

    Args:
        requester_ids (list[str]): IDs of the requesters
        deployment_request_id (str): ID of the DeploymentRequest (part of the request keys, see 'get_request_key')
        request (dict, optional): Request of each requester (e.g., its input topics). Defaults to an empty request
        withdraw (bool): Whether to withdraw the requests (JSON merge patch: null removes a request)
    Returns:
        dict: Requests by request key. Each request contains the ID of its requester ('requesterId').
    """
    return {
        get_request_key(requester_id, deployment_request_id): (
            None if withdraw else {"requesterId": requester_id, **copy.deepcopy(request or {})}
        )
        for requester_id in requester_ids
    }


def build_chart_entry(chart_ref: str, chart_version: Optional[str]) -> dict:
    """Builds the entry of a Helm chart in the spec of a Custom Resource ('spec.charts.<type>')

    The operator installs the ITS service of the type with this chart. 'chartVersion' is null without a version: the
    Custom Resource is applied as JSON merge patch, so null removes the version an earlier patch has set (the Custom
    Resource Definitions allow null).

    Args:
        chart_ref (str): Helm chart reference, as resolved with the application registry interface
        chart_version (str, optional): Exact chart version, or None for the latest release
    Returns:
        dict: Entry with the chart reference ('chart') and the chart version ('chartVersion')
    """
    return {"chart": chart_ref, "chartVersion": chart_version}


def rfc1123_name(name: str) -> str:
    """Normalizes a name into an RFC 1123-compliant Kubernetes resource name

    The name is normalized exactly as the OpenADS base chart 'openadservice' does ('openadservice.rfc1123CompliantName'),
    e.g., to predict the names of the resources of a release.

    Args:
        name (str): Name to normalize
    Returns:
        str: Lowercase name with '_', '.', and other invalid characters replaced by '-', without '-' at both ends.
            Names longer than 63 characters are shortened and receive an eight-character hash.
    """
    name = re.sub(r"[^a-z0-9-]+", "-", name.lower().replace("_", "-").replace(".", "-")).strip("-")
    if len(name) > 63:
        name = f"{name[:54].removesuffix('-')}-{hashlib.sha256(name.encode()).hexdigest()[:8]}"
    return name


def get_ros_param_configmap_name(name: str, ros_param_file_name: str = "params.yml") -> str:
    """Returns the name of the ConfigMap with the ROS parameter file ('rosParamFileData') of a release of an ITS service chart

    The ITS service chart is based on the OpenADS base chart 'openadservice'.

    Args:
        name (str): Name of the ITS service (Helm value 'openadservice.name')
        ros_param_file_name (str): File name of the chart's ROS parameter file (basename of
            'openadservice.rosParamFileMountPath'), also the key of the file in the ConfigMap. Defaults to 'params.yml'.
    Returns:
        str: Name of the ConfigMap, e.g., 'object-fusion-a-b-params-yml'
    """
    return rfc1123_name(f"{rfc1123_name(name)}-{ros_param_file_name}")


def get_zenoh_router_hostname(node_id: str) -> str:
    """Returns the hostname of the Zenoh router of a node

    The hostname is the Kubernetes service 'zenoh-router-<node ID>', with '_', '/', and '.' in the node ID replaced by
    '-' (as in 'NodeIdentifier.resolved_value').

    Args:
        node_id (str): ID of the node (value of the Kubernetes node label, or 'NodeIdentifier.resolved_value')
    Returns:
        str: Hostname of the Zenoh router of the node
    """
    return f"zenoh-router-{multiple_replace(node_id, {'_': '-', '/': '-', '.': '-'})}"


def escape_helm_template(text: str) -> str:
    """Escapes a text for a Helm value the chart renders as template (via 'tpl'), e.g., 'rosParamFileData'

    This way, '{{' in the text (e.g., in a ROS parameter) is kept literally.

    Args:
        text (str): Text to escape
    Returns:
        str: Text which the chart renders as the given text
    """
    return text.replace("{{", '{{ "{{" }}')


def drop_none(value):
    """Removes the entries with value None from (nested) dicts, e.g., from Helm values

    A null Helm value would delete the chart's default instead of keeping it.

    Args:
        value: Value to clean (dicts and lists are cleaned recursively)
    Returns:
        The value without None entries in dicts
    """
    if isinstance(value, dict):
        return {key: drop_none(item) for key, item in value.items() if item is not None}
    if isinstance(value, list):
        return [drop_none(item) for item in value]
    return value


def build_openadservice_values(
    name: str,
    labels: dict,
    rmw_implementation: str,
    zenoh_router_node_id: str,
    zenoh_router_port: int,
    env: Optional[dict] = None,
    node_selector: Optional[dict] = None,
    node_name: Optional[str] = None,
    image: Optional[str] = None,
    image_pull_policy: Optional[str] = None,
    image_pull_secret: Optional[str] = None,
    ros_param_file_data: Optional[str] = None,
    depends_on: Optional[list[dict]] = None,
    pod_spec_overrides: Optional[dict] = None,
    **values,
) -> dict:
    """Builds the Helm values of an ITS service chart based on the OpenADS base chart 'openadservice'

    The values are below 'openadservice'. The service is started by the chart's launch command, configured via its
    environment variables ('env', e.g., 'NAME', 'NAMESPACE', topics). With RMW Zenoh, the service connects to the Zenoh
    router of its node and waits for it before starting. Zenoh shared memory is disabled (see 'ZENOH_CONFIG_OVERRIDES').

    Args:
        name (str): Name of the ITS service, prefixes the names of its Kubernetes resources (normalized by the chart,
            see 'rfc1123_name')
        labels (dict): Labels of the Kubernetes resources
        rmw_implementation (str): ROS Middleware Implementation used by the ITS service
        zenoh_router_node_id (str): ID of the node whose Zenoh router the ITS service connects to with RMW Zenoh,
            see 'get_zenoh_router_hostname'
        zenoh_router_port (int): Port of the Zenoh routers of the nodes
        env (dict, optional): Environment variables, e.g., the launch arguments of the chart's launch command
        node_selector (dict, optional): Node selector of the pod
        node_name (str, optional): Name of the Kubernetes node to run the pod on, if no node selector is given
        image (str, optional): Container image. Defaults to the chart's image (which matches its launch command).
        image_pull_policy (str, optional): Image pull policy. Defaults to the chart's policy.
        image_pull_secret (str, optional): Name of the secret for pulling the container image
        ros_param_file_data (str, optional): Content of the ROS parameter file, mounted at the chart's parameter file
            path. Defaults to the parameter file of the image.
        depends_on (list[dict], optional): Further hosts to wait for before starting ({'host': ..., 'port': ...})
        pod_spec_overrides (dict, optional): Fields of the pod spec which the chart has no value for (e.g.,
            'hostIPC'), merged into the rendered Deployment
        **values: Further values of 'openadservice', e.g., 'ports', 'volumes', 'gpu'. None values are dropped.
    Returns:
        dict: Helm values ({'openadservice': {...}}) without None values
    """
    depends_on = list(depends_on or [])
    rmw = None
    if rmw_implementation == "rmw_zenoh_cpp":
        zenoh_router_hostname = get_zenoh_router_hostname(zenoh_router_node_id)
        rmw = {
            "zenoh": {
                "router": {"host": zenoh_router_hostname, "port": int(zenoh_router_port)},
                "configOverrides": dict(ZENOH_CONFIG_OVERRIDES),
            }
        }
        depends_on.insert(0, {"host": zenoh_router_hostname, "port": int(zenoh_router_port)})

    pod_spec_overrides = dict(pod_spec_overrides or {})
    if node_name and not node_selector:
        pod_spec_overrides["nodeName"] = node_name

    return {
        "openadservice": drop_none(
            {
                "name": name,
                "labels": labels,
                "image": image,
                "imagePullPolicy": image_pull_policy,
                "imagePullSecrets": [image_pull_secret] if image_pull_secret else None,
                "nodeSelector": node_selector or None,
                # no shared memory of the node (/dev/shm), see 'ZENOH_CONFIG_OVERRIDES'
                "shm": False,
                "env": {"RMW_IMPLEMENTATION": rmw_implementation, **(env or {})},
                "rmw": rmw,
                "dependsOn": depends_on or None,
                "rosParamFileData": escape_helm_template(ros_param_file_data) if ros_param_file_data else None,
                **values,
                "overrides": (
                    {"deployment": {"spec": {"template": {"spec": pod_spec_overrides}}}} if pod_spec_overrides else None
                ),
            }
        )
    }
