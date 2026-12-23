# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

"""Deployment and shutdown requests of the Pose Point Cloud DB Recording application

The request 'pose-point-cloud-recording' contains the application on the node 'cloud' recording the poses and lidar point
clouds of the vehicles with the rule 'recording'. Its MQTT Connections bridge the pose and point cloud topics of each
vehicle to 'cloud'. The requests fit the parameter file 'params.pose_point_cloud_db_recording.yml' of the Application
Manager. The shutdown request only contains the ID of the deployment request.

Example: ros2 run application_manager_examples deploy_pose_point_cloud_db_recording --vehicle vehicle_00
"""

import argparse

from application_manager_examples.deployment_request_client import run
from application_manager_examples.messages import build_mqtt_connection, build_topic
from application_manager_interfaces.action import DeploymentRequest
from application_manager_interfaces.msg import Application

REQUEST_ID = "pose-point-cloud-recording"
NODE_ID = "cloud"
DEFAULT_VEHICLES = ["vehicle_00", "vehicle_01"]


def build_request(vehicle_ids: list[str], shutdown: bool) -> DeploymentRequest.Goal:
    """Builds the deployment request (or its shutdown) of the Pose Point Cloud DB Recording application

    Args:
        vehicle_ids (list[str]): IDs of the vehicles whose poses and point clouds are recorded
        shutdown (bool): Whether to build the shutdown request (only the ID of the deployment request)
    Returns:
        DeploymentRequest.Goal: Deployment request
    """
    deployment_request = DeploymentRequest.Goal()
    deployment_request.id = REQUEST_ID
    deployment_request.shutdown = shutdown
    if shutdown:
        return deployment_request

    pose_topics = [build_topic(f"/vehicles/{v}/pose", v, "geometry_msgs__PoseStamped") for v in vehicle_ids]
    pointcloud_topics = [
        build_topic(f"/vehicles/{v}/lidar_center/pointcloud", v, "sensor_msgs__PointCloud2") for v in vehicle_ids
    ]

    app = Application()
    app.header.id = "pose_point_cloud_db_recording"
    app.header.node_id = NODE_ID
    app.type = Application.TYPE_POSE_POINT_CLOUD_DB_RECORDING
    app.pose_point_cloud_db_recording_app.topics = pose_topics + pointcloud_topics
    app.pose_point_cloud_db_recording_app.rules = ["recording"]
    deployment_request.apps.append(app)

    deployment_request.connections = [
        build_mqtt_connection(f"{v}/{NODE_ID}", v, NODE_ID, [pose.topic_name, pointcloud.topic_name])
        for v, pose, pointcloud in zip(vehicle_ids, pose_topics, pointcloud_topics)
    ]
    return deployment_request


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """Adds the option selecting the vehicles

    Args:
        parser (argparse.ArgumentParser): Parser of the command line options
    """
    parser.add_argument(
        "--vehicle",
        action="append",
        dest="vehicles",
        metavar="VEHICLE",
        help=f"vehicle to record, may be repeated (default: {' '.join(DEFAULT_VEHICLES)})",
    )


def deploy(args=None) -> None:
    """Sends the deployment request of the Pose Point Cloud DB Recording application

    Args:
        args: Command line arguments (including ROS arguments), defaults to sys.argv
    """
    run(
        "Sends the deployment request of the Pose Point Cloud DB Recording application",
        lambda options, _: build_request(options.vehicles or DEFAULT_VEHICLES, shutdown=False),
        add_arguments,
        args=args,
    )


def shutdown(args=None) -> None:
    """Sends the shutdown request of the Pose Point Cloud DB Recording application

    Args:
        args: Command line arguments (including ROS arguments), defaults to sys.argv
    """
    run(
        "Sends the shutdown request of the Pose Point Cloud DB Recording application",
        lambda options, _: build_request([], shutdown=True),
        args=args,
    )
