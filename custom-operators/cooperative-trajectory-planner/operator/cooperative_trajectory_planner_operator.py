# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

"""Kopf operator for the Custom Resource 'cooperativetrajectoryplanners'.

The spec of a 'cooperativetrajectoryplanners' Custom Resource declares the complete desired state of the
Cooperative Trajectory Planner at a location (e.g., an intersection):
  - 'location': ID of the location
  - 'locationInputs': object list topics of the stationary sensors at the location (e.g., roadside units)
  - 'requests': requests by request key, each with the ID of the requesting vehicle ('requesterId') and the ego input
    (EgoData topic 'topicEgoData' and/or CAM topic 'topicCam'), route, and trajectory topic of the vehicle
  - 'charts': charts of the ITS services by type ('TYPE_COOPERATIVE_TRAJECTORY_PLANNER', 'TYPE_K8S_CONFIGMAP_WATCHER'),
    each with reference ('chart') and version ('chartVersion')
  - 'cooperativeTrajectoryPlanner': Helm values of the Cooperative Trajectory Planner
    (chart 'cooperative-trajectory-planner')
  - 'k8sConfigmapWatcher': Helm values of the K8s ConfigMap Watcher (chart 'k8s-configmap-watcher'), which
    applies changes of the ROS configuration to the running Cooperative Trajectory Planner

Both ITS services are deployed as separate Helm releases. The Cooperative Trajectory Planner plans trajectories for all
requesting vehicles. See 'operator_utils' for the reconciliation of the Helm releases and the status.
"""

import asyncio
from collections.abc import Mapping

import kopf
from operator_utils import (
    get_requester_id,
    HelmReleaseDefinition,
    initialize_operator,
    merge_topics,
    reconcile_helm_releases,
    uninstall_helm_releases,
    update_ros_parameters,
)

GROUP = "ika.rwth-aachen.de"
VERSION = "v1"
PLURAL = "cooperativetrajectoryplanners"
LOG_PREFIX = "[Cooperative Trajectory Planner Operator]"

# Key of the Helm values of the Cooperative Trajectory Planner in the spec
SPEC_KEY_PLANNER = "cooperativeTrajectoryPlanner"
# Helm releases of the Custom Resource, one per ITS service (named after the Custom Resource). The ROS configuration
# of the Cooperative Trajectory Planner changes with the requests, so it is only changed while the planner is ready.
RELEASE_DEFINITIONS = (
    HelmReleaseDefinition(
        spec_key=SPEC_KEY_PLANNER,
        app_type="TYPE_COOPERATIVE_TRAJECTORY_PLANNER",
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
async def reconcile_cooperative_trajectory_planner(memo, spec, status, meta, name, namespace, patch, logger, **kwargs) -> None:
    """Reconciles the Cooperative Trajectory Planner (Helm releases) with a Custom Resource 'cooperativetrajectoryplanners'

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
async def delete_cooperative_trajectory_planner(memo, name, namespace, logger, **kwargs) -> None:
    """Handles the deletion of a Custom Resource 'cooperativetrajectoryplanners' by uninstalling its Helm releases.

    Args:
        memo (kopf.Memo): A shared memory object for storing data across handlers
        name (str): The name of the Custom Resource (used for the Helm release names)
        namespace (str): The namespace of the Custom Resource (used as namespace of the Helm releases)
        logger (logging.Logger): Logger of the Custom Resource
        **kwargs: Additional keyword arguments
    """
    await uninstall_helm_releases(memo, RELEASE_DEFINITIONS, name, namespace, logger, LOG_PREFIX, plural=PLURAL)


def configure_helm_values(spec: Mapping, helm_values: dict) -> dict:
    """Sets the vehicles and the object list topics in the ROS configuration of the Cooperative Trajectory Planner

    The vehicles are those of all requests, the object list topics those of the location.

    Args:
        spec (Mapping): The spec of the Custom Resource
        helm_values (dict): Helm values by 'spec_key' (modified in place)
    Returns:
        dict: Additional status fields (object list topics of the Cooperative Trajectory Planner)
    """
    requests = spec.get("requests") or {}
    # Request of each vehicle (if a vehicle has several requests, the first one by request key is used)
    requests_by_vehicle = {}
    for request_key in sorted(requests):
        request = requests[request_key] or {}
        requests_by_vehicle.setdefault(get_requester_id(request_key, request), request)
    vehicles = sorted(requests_by_vehicle)
    topics_objectlist = merge_topics((spec.get("locationInputs") or {}).get("topicsObjectlist"))
    vehicle_topics = {vehicle: get_vehicle_topics(requests_by_vehicle[vehicle]) for vehicle in vehicles}
    ros_parameters = {
        "object_list_topics": topics_objectlist,
        "vehicles": vehicles,
        "vehicle_topics": vehicle_topics,
    }
    # Leave out an empty list: ROS 2 cannot infer its type and the planner would not start (its default is empty)
    if not topics_objectlist:
        ros_parameters.pop("object_list_topics")
    update_ros_parameters(helm_values.get(SPEC_KEY_PLANNER), ros_parameters)
    return {"topicsObjectlist": topics_objectlist}


def get_vehicle_topics(request: Mapping) -> dict:
    """Returns the topics of a vehicle in the ROS configuration of the Cooperative Trajectory Planner

    The topics are set below 'vehicle_topics.<vehicle>'. The ego input is the EgoData topic ('ego_topic') or the CAM
    topic ('cam_topic'); the planner prefers the CAM topic if both are set. 'cam_topic' is only set for requests with
    a CAM topic, so that the configuration of requests with EgoData is unchanged.

    Args:
        request (Mapping): The request of the vehicle
    Returns:
        dict: Topics of the vehicle
    """
    vehicle_topics = {"ego_topic": request.get("topicEgoData", "")}
    if request.get("topicCam"):
        vehicle_topics["cam_topic"] = request["topicCam"]
    vehicle_topics["route_topic"] = request.get("topicRoute", "")
    vehicle_topics["trajectory_topic"] = request.get("topicTrajectory", "")
    return vehicle_topics


if __name__ == "__main__":
    asyncio.run(kopf.run())
