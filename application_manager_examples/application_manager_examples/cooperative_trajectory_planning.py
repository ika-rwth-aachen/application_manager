# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

"""Deployment and shutdown requests of the Cooperative Trajectory Planning application

The request 'intersection/cooperative-trajectory-planning' of a requester contains the application on the node 'edge' for
the location 'intersection' with the EgoData, route, and trajectory topics of the requester and the lidar point cloud of
the stationary sensor 'station00'. Its MQTT Connections (broker on 'edge') bridge EgoData and route from the requester to
'edge', the trajectory back to the requester, and the point cloud from 'station00' to 'edge'. The requests fit the
parameter file 'params.cooperative_trajectory_planning.yml' of the Application Manager. The shutdown request has the same
content with 'shutdown' set.

Example: ros2 run application_manager_examples deploy_cooperative_trajectory_planning --requester vehicle_01
"""

import argparse

from application_manager_examples.deployment_request_client import run
from application_manager_examples.messages import build_mqtt_connection, build_topic
from application_manager_interfaces.action import DeploymentRequest
from application_manager_interfaces.msg import Application

LOCATION_ID = "intersection"
NODE_ID = "edge"
STATION_ID = "station00"


def build_request(requester_id: str, shutdown: bool) -> DeploymentRequest.Goal:
    """Builds the deployment request (or its shutdown) of the Cooperative Trajectory Planning application of a requester

    Args:
        requester_id (str): ID of the requesting vehicle
        shutdown (bool): Whether to withdraw the request of the requester
    Returns:
        DeploymentRequest.Goal: Deployment request
    """
    ego_data_topic = build_topic(f"/vehicles/{requester_id}/ego_data", requester_id, "perception_msgs__EgoData")
    route_topic = build_topic(f"/{requester_id}/route", requester_id, "route_planning_msgs__Route")
    trajectory_topic = build_topic(f"/{requester_id}/trajectory", NODE_ID, "trajectory_planning_msgs__Trajectory")
    pointcloud_topic = build_topic(f"/stations/{STATION_ID}/drivers/lidar/pointcloud", STATION_ID, "sensor_msgs__PointCloud2")

    deployment_request = DeploymentRequest.Goal()
    deployment_request.id = f"{LOCATION_ID}/cooperative-trajectory-planning"
    deployment_request.shutdown = shutdown

    app = Application()
    app.header.id = f"{NODE_ID}/{LOCATION_ID}/cooperative_trajectory_planning"
    app.header.node_id = NODE_ID
    app.type = Application.TYPE_COOPERATIVE_TRAJECTORY_PLANNING
    planning_app = app.cooperative_trajectory_planning_app
    planning_app.location_id = LOCATION_ID
    planning_app.requester_ids = [requester_id]
    planning_app.input_ego_data_topics = [ego_data_topic]
    planning_app.input_route_topics = [route_topic]
    planning_app.output_trajectory_topics = [trajectory_topic]
    planning_app.location_pointcloud_topics = [pointcloud_topic]
    deployment_request.apps.append(app)

    deployment_request.connections = [
        # EgoData and route from the requester to the edge server
        build_mqtt_connection(
            f"{requester_id}/{NODE_ID}",
            requester_id,
            NODE_ID,
            [ego_data_topic.topic_name, route_topic.topic_name],
            NODE_ID,
            [requester_id],
        ),
        # trajectory from the edge server to the requester
        build_mqtt_connection(
            f"{NODE_ID}/{requester_id}", NODE_ID, requester_id, [trajectory_topic.topic_name], NODE_ID, [requester_id]
        ),
        # point cloud from the stationary sensor at the location to the edge server
        build_mqtt_connection(
            f"{STATION_ID}/{NODE_ID}", STATION_ID, NODE_ID, [pointcloud_topic.topic_name], NODE_ID, [requester_id]
        ),
    ]
    return deployment_request


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """Adds the option selecting the requester

    Args:
        parser (argparse.ArgumentParser): Parser of the command line options
    """
    parser.add_argument("--requester", default="vehicle_00", help="requesting vehicle (default: vehicle_00)")


def deploy(args=None) -> None:
    """Sends the deployment request of the Cooperative Trajectory Planning application

    Args:
        args: Command line arguments (including ROS arguments), defaults to sys.argv
    """
    run(
        "Sends the deployment request of the Cooperative Trajectory Planning application of a requester",
        lambda options, _: build_request(options.requester, shutdown=False),
        add_arguments,
        args=args,
    )


def shutdown(args=None) -> None:
    """Sends the shutdown request of the Cooperative Trajectory Planning application

    Args:
        args: Command line arguments (including ROS arguments), defaults to sys.argv
    """
    run(
        "Sends the shutdown request of the Cooperative Trajectory Planning application of a requester",
        lambda options, _: build_request(options.requester, shutdown=True),
        add_arguments,
        args=args,
    )
