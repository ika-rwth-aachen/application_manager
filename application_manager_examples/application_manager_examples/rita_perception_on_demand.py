# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

"""Deployment and shutdown requests of the RITA Perception On-Demand application

The request 'rita-intersection-perception-on-demand' contains the application with the sRISUs on which the lidar drivers
and the point cloud object detection are deployed. The requests fit the parameter file
'params.rita_perception_on_demand.yml' of the Application Manager. The shutdown request only contains the ID of the
deployment request.

Example: ros2 run application_manager_examples deploy_rita_perception_on_demand --srisu srisu1 --srisu srisu2
"""

import argparse

from application_manager_examples.deployment_request_client import run
from application_manager_interfaces.action import DeploymentRequest
from application_manager_interfaces.msg import Application

REQUEST_ID = "rita-intersection-perception-on-demand"
DEFAULT_SRISUS = ["srisu1", "srisu4"]


def build_request(srisu_ids: list[str], shutdown: bool) -> DeploymentRequest.Goal:
    """Builds the deployment request (or its shutdown) of the RITA Perception On-Demand application

    Args:
        srisu_ids (list[str]): Profile IDs of the sRISUs
        shutdown (bool): Whether to build the shutdown request (only the ID of the deployment request)
    Returns:
        DeploymentRequest.Goal: Deployment request
    """
    deployment_request = DeploymentRequest.Goal()
    deployment_request.id = REQUEST_ID
    deployment_request.shutdown = shutdown
    if shutdown:
        return deployment_request

    app = Application()
    app.header.id = REQUEST_ID
    app.type = Application.TYPE_RITA_PERCEPTION_ON_DEMAND
    app.rita_perception_on_demand_app.srisu_profile_ids = list(srisu_ids)
    deployment_request.apps.append(app)
    return deployment_request


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """Adds the option selecting the sRISUs

    Args:
        parser (argparse.ArgumentParser): Parser of the command line options
    """
    parser.add_argument(
        "--srisu",
        action="append",
        dest="srisus",
        metavar="SRISU",
        help=f"profile ID of an sRISU, may be repeated (default: {' '.join(DEFAULT_SRISUS)})",
    )


def deploy(args=None) -> None:
    """Sends the deployment request of the RITA Perception On-Demand application

    Args:
        args: Command line arguments (including ROS arguments), defaults to sys.argv
    """
    run(
        "Sends the deployment request of the RITA Perception On-Demand application",
        lambda options, _: build_request(options.srisus or DEFAULT_SRISUS, shutdown=False),
        add_arguments,
        args=args,
    )


def shutdown(args=None) -> None:
    """Sends the shutdown request of the RITA Perception On-Demand application

    Args:
        args: Command line arguments (including ROS arguments), defaults to sys.argv
    """
    run(
        "Sends the shutdown request of the RITA Perception On-Demand application",
        lambda options, _: build_request([], shutdown=True),
        args=args,
    )
