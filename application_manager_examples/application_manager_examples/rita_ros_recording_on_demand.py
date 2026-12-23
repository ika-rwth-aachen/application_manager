# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

"""Deployment request of the RITA ROS Recording On-Demand application

The request 'rita-ros-recording-on-demand-<location>' contains the application with the sRISUs of the location as nodes to
trigger the ROS 2 bag recording on, the current time as event time stamp, the event type EVENT_TYPE_UNDEFINED, and the
recording event message 'User triggered recording on demand'. The request fits the parameter file
'params.rita_ros_recording_on_demand.yml' of the Application Manager.

Example: ros2 run application_manager_examples trigger_rita_ros_recording_on_demand --location roundabout
"""

import argparse

from application_manager_examples.deployment_request_client import run
from application_manager_interfaces.action import DeploymentRequest
from application_manager_interfaces.msg import Application, RitaROSrecordingOnDemandApp
from builtin_interfaces.msg import Time

# sRISUs of the locations
LOCATIONS = {
    "intersection": ["srisu1", "srisu2", "srisu3", "srisu4"],
    "roundabout": ["srisu5", "srisu6", "srisu7", "srisu8"],
}


def build_request(location_id: str, event_time: Time) -> DeploymentRequest.Goal:
    """Builds the deployment request of the RITA ROS Recording On-Demand application at a location

    Args:
        location_id (str): ID of the location ('intersection' or 'roundabout')
        event_time (Time): Time stamp of the event
    Returns:
        DeploymentRequest.Goal: Deployment request
    """
    deployment_request = DeploymentRequest.Goal()
    deployment_request.id = f"rita-ros-recording-on-demand-{location_id}"

    app = Application()
    app.header.id = deployment_request.id
    app.type = Application.TYPE_RITA_ROS_RECORDING_ON_DEMAND
    recording_app = app.rita_ros_recording_on_demand_app
    recording_app.srisu_profile_ids = list(LOCATIONS[location_id])
    recording_app.event_time_stamp_sec = event_time.sec
    recording_app.event_time_stamp_nanosec = event_time.nanosec
    recording_app.event_type = RitaROSrecordingOnDemandApp.EVENT_TYPE_UNDEFINED
    recording_app.recording_event_message = "User triggered recording on demand"
    deployment_request.apps.append(app)
    return deployment_request


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """Adds the option selecting the location

    Args:
        parser (argparse.ArgumentParser): Parser of the command line options
    """
    parser.add_argument("--location", choices=sorted(LOCATIONS), default="intersection", help="location (default: intersection)")


def trigger(args=None) -> None:
    """Sends the deployment request of the RITA ROS Recording On-Demand application with the current time as event time

    Args:
        args: Command line arguments (including ROS arguments), defaults to sys.argv
    """

    def build(options: argparse.Namespace, node) -> DeploymentRequest.Goal:
        """Builds the request with the current time of the node as event time stamp"""
        event_time = node.get_clock().now().to_msg()
        node.get_logger().info(f"Event time stamp: {event_time.sec}.{event_time.nanosec:09d}")
        return build_request(options.location, event_time)

    run(
        "Triggers the ROS 2 bag recording on the sRISUs of a location (RITA ROS Recording On-Demand application)",
        build,
        add_arguments,
        args=args,
    )
