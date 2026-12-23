# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

"""Deployment and shutdown requests of the Cooperative Perception and Planning application

The requests are built as the event detector rule 'CooperativePerceptionPlanningRule' (event_detector_operator) sends them
with the parameter files ('config/cooperative_perception_planning_{intersection,roundabout}.params.yml')
when a vehicle enters the geofence of a location.
They fit the parameter file 'params.cooperative_perception_planning.yml' of the Application Manager.

The request of a requester (connected vehicle) contains the application on the edge server of the location (CAM, CPM,
route, and trajectory topics of the requester; object lists of the sRISUs of the location) and two Connections with the
requester in their ID: the route from the collective node to the edge server ('<requester>/<edge>') and the trajectory
back ('<edge>/<requester>'). The shutdown request has the same content with 'shutdown' set.

Example: ros2 run application_manager_examples deploy_cooperative_perception_planning --location roundabout --requester vehicle3
"""

import argparse

from application_manager_examples.deployment_request_client import ANALYSIS_ACTION_NAME, run
from application_manager_examples.messages import build_mqtt_connection, build_topic
from application_manager_interfaces.action import DeploymentRequest
from application_manager_interfaces.msg import Application

# Node publishing the data of all connected vehicles (rule parameter 'node_name_collective')
NODE_NAME_COLLECTIVE = "collective"

# Locations as configured in the parameter files of the event detectors (rule parameters 'location_id',
# 'node_name_edge_server', 'location_stations', 'object_list_topics.<station>')
LOCATIONS = {
    "intersection": {
        "edge": "srisu4",
        "stations": ["srisu1", "srisu2", "srisu3", "srisu4"],
    },
    "roundabout": {
        "edge": "srisu8",
        "stations": ["srisu5", "srisu6", "srisu7", "srisu8"],
    },
}


def build_request(location_id: str, requester_ids: list[str], shutdown: bool) -> DeploymentRequest.Goal:
    """Builds the deployment request (or its shutdown) of the Cooperative Perception and Planning application at a location

    The request is built for one or more requesters. With one requester, it equals the one of the event detector rule; with
    several requesters, the application lists them all (topics mapped by index) and each requester gets its two Connections.

    Args:
        location_id (str): ID of the location ('intersection' or 'roundabout')
        requester_ids (list[str]): IDs of the requesting vehicles (e.g., 'vehicle1')
        shutdown (bool): Whether to withdraw the requests of the requesters
    Returns:
        DeploymentRequest.Goal: Deployment request
    """
    location = LOCATIONS[location_id]
    edge = location["edge"]

    deployment_request = DeploymentRequest.Goal()
    deployment_request.id = f"{location_id}/cooperative-perception-planning"
    deployment_request.shutdown = shutdown

    app = Application()
    app.header.id = f"{edge}/{location_id}/cooperative_perception_planning"
    app.header.node_id = edge
    app.type = Application.TYPE_COOPERATIVE_PERCEPTION_PLANNING
    cpp_app = app.cooperative_perception_planning_app
    cpp_app.location_id = location_id
    for requester_id in requester_ids:
        # topics of the requester: published on the collective node, the trajectory on the edge server
        route_topic = build_topic(f"/{requester_id}/route", NODE_NAME_COLLECTIVE, "route_planning_msgs__Route")
        trajectory_topic = build_topic(f"/{requester_id}/trajectory", edge, "trajectory_planning_msgs__Trajectory")
        cpp_app.requester_ids.append(requester_id)
        cpp_app.input_cam_topics.append(build_topic(f"/{requester_id}/cam", NODE_NAME_COLLECTIVE, "etsi_its_cam_msgs__CAM"))
        cpp_app.input_cpm_topics.append(
            build_topic(f"/{requester_id}/cpm", NODE_NAME_COLLECTIVE, "etsi_its_cpm_ts_msgs__CollectivePerceptionMessage")
        )
        cpp_app.input_route_topics.append(route_topic)
        cpp_app.output_trajectory_topics.append(trajectory_topic)

        # Connections of the requester: route up to the edge server, trajectory back to the collective node
        deployment_request.connections.append(
            build_mqtt_connection(
                f"{requester_id}/{edge}", NODE_NAME_COLLECTIVE, edge, [route_topic.topic_name], edge, [requester_id]
            )
        )
        deployment_request.connections.append(
            build_mqtt_connection(
                f"{edge}/{requester_id}", edge, NODE_NAME_COLLECTIVE, [trajectory_topic.topic_name], edge, [requester_id]
            )
        )

    # object lists of the sRISUs of the location
    for station in location["stations"]:
        cpp_app.location_object_list_topics.append(
            build_topic(f"/{station}/perception/point_cloud_object_detection/object_list", station, "perception_msgs__ObjectList")
        )
    deployment_request.apps.append(app)

    return deployment_request


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """Adds the options selecting the location and the requesters

    Args:
        parser (argparse.ArgumentParser): Parser of the command line options
    """
    parser.add_argument("--location", choices=sorted(LOCATIONS), default="intersection", help="location (default: intersection)")
    parser.add_argument(
        "--requester",
        action="append",
        dest="requesters",
        metavar="REQUESTER",
        help="requesting vehicle, may be repeated (default: vehicle1)",
    )


def deploy(args=None) -> None:
    """Sends the deployment request of the Cooperative Perception and Planning application

    Args:
        args: Command line arguments (including ROS arguments), defaults to sys.argv
    """
    run(
        "Sends the deployment request of the Cooperative Perception and Planning application as the event detector rule "
        "'CooperativePerceptionPlanningRule' does",
        lambda options, _: build_request(options.location, options.requesters or ["vehicle1"], shutdown=False),
        add_arguments,
        ANALYSIS_ACTION_NAME,
        args,
    )


def shutdown(args=None) -> None:
    """Sends the shutdown request of the Cooperative Perception and Planning application

    Args:
        args: Command line arguments (including ROS arguments), defaults to sys.argv
    """
    run(
        "Sends the shutdown request of the Cooperative Perception and Planning application as the event detector rule "
        "'CooperativePerceptionPlanningRule' does",
        lambda options, _: build_request(options.location, options.requesters or ["vehicle1"], shutdown=True),
        add_arguments,
        ANALYSIS_ACTION_NAME,
        args,
    )
