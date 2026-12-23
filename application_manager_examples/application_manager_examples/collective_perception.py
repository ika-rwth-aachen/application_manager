# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

"""Deployment and shutdown requests of the Collective Perception application

The request 'intersection/collective-perception' of a requester contains the application on the node 'edge' for the
location 'intersection' with the EgoData (optionally also the lidar point cloud) of the requester and the lidar point cloud
of the stationary sensor 'station00'. Its MQTT Connections (broker on 'edge') bridge these inputs to 'edge'. The requests
fit the parameter file 'params.collective_perception.yml' of the Application Manager. The shutdown request has the same
content with 'shutdown' set.

Example: ros2 run application_manager_examples deploy_collective_perception --requester vehicle00 --pointcloud
"""

import argparse

from application_manager_examples.deployment_request_client import run
from application_manager_examples.messages import build_mqtt_connection, build_topic
from application_manager_interfaces.action import DeploymentRequest
from application_manager_interfaces.msg import Application

LOCATION_ID = "intersection"
NODE_ID = "edge"
STATION_ID = "station00"


def build_request(requester_id: str, with_pointcloud: bool, shutdown: bool) -> DeploymentRequest.Goal:
    """Builds the deployment request (or its shutdown) of the Collective Perception application of a requester

    Args:
        requester_id (str): ID of the requesting vehicle
        with_pointcloud (bool): Whether the lidar point cloud of the requester is an input besides its EgoData
        shutdown (bool): Whether to withdraw the request of the requester
    Returns:
        DeploymentRequest.Goal: Deployment request
    """
    ego_data_topic = build_topic(f"/vehicles/{requester_id}/ego_data", requester_id)
    pointcloud_topic = build_topic(f"/vehicles/{requester_id}/drivers/lidar/pointcloud", requester_id)
    station_pointcloud_topic = build_topic(f"/stations/{STATION_ID}/drivers/lidar/pointcloud", STATION_ID)

    deployment_request = DeploymentRequest.Goal()
    deployment_request.id = f"{LOCATION_ID}/collective-perception"
    deployment_request.shutdown = shutdown

    app = Application()
    app.header.id = f"{NODE_ID}/{LOCATION_ID}/collective_perception"
    app.header.node_id = NODE_ID
    app.type = Application.TYPE_COLLECTIVE_PERCEPTION
    app.collective_perception_app.location_id = LOCATION_ID
    app.collective_perception_app.requester_ids = [requester_id]
    app.collective_perception_app.ego_data_topics = [ego_data_topic]
    app.collective_perception_app.pointcloud_topics = [pointcloud_topic] if with_pointcloud else []
    app.collective_perception_app.location_pointcloud_topics = [station_pointcloud_topic]
    deployment_request.apps.append(app)

    requester_topics = ([pointcloud_topic.topic_name] if with_pointcloud else []) + [ego_data_topic.topic_name]
    deployment_request.connections = [
        build_mqtt_connection(f"{requester_id}/{NODE_ID}", requester_id, NODE_ID, requester_topics, NODE_ID, [requester_id]),
        build_mqtt_connection(
            f"{STATION_ID}/{NODE_ID}", STATION_ID, NODE_ID, [station_pointcloud_topic.topic_name], NODE_ID, [requester_id]
        ),
    ]
    return deployment_request


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """Adds the options selecting the requester and its inputs

    Args:
        parser (argparse.ArgumentParser): Parser of the command line options
    """
    parser.add_argument("--requester", default="vehicle00", help="requesting vehicle (default: vehicle00)")
    parser.add_argument("--pointcloud", action="store_true", help="also use the lidar point cloud of the requester as input")


def deploy(args=None) -> None:
    """Sends the deployment request of the Collective Perception application

    Args:
        args: Command line arguments (including ROS arguments), defaults to sys.argv
    """
    run(
        "Sends the deployment request of the Collective Perception application of a requester",
        lambda options, _: build_request(options.requester, options.pointcloud, shutdown=False),
        add_arguments,
        args=args,
    )


def shutdown(args=None) -> None:
    """Sends the shutdown request of the Collective Perception application

    Args:
        args: Command line arguments (including ROS arguments), defaults to sys.argv
    """
    run(
        "Sends the shutdown request of the Collective Perception application of a requester",
        lambda options, _: build_request(options.requester, options.pointcloud, shutdown=True),
        add_arguments,
        args=args,
    )
