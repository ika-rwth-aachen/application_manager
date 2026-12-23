# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

"""Deployment request of the ML Model Upgrade application

The request 'pcod_ml_model_upgrade' contains the ML Model Upgrade application 'ml_model_upgrade_app' with the values of
the command line options. It deploys, upgrades, or unloads an ML model of the MLflow model registry on the deployment
targets (Triton Inference Servers), or uninstalls the shadow mode. The request fits the parameter file
'params.ml_model_upgrade.yml' of the Application Manager.

Example: ros2 run application_manager_examples deploy_ml_model_upgrade --strategy shadow_mode --model-version 1.1.0
"""

import argparse

from application_manager_examples.deployment_request_client import ANALYSIS_ACTION_NAME, run
from application_manager_interfaces.action import DeploymentRequest
from application_manager_interfaces.msg import Application, MLModelUpgradeApp, ModelTag

REQUEST_ID = "pcod_ml_model_upgrade"

# Types of the ML-based ITS services and upgrade strategies by command line option value
SERVICE_TYPES = {"point_cloud_object_detection": MLModelUpgradeApp.TYPE_POINT_CLOUD_OBJECT_DETECTION}
STRATEGIES = {
    "dynamic_reconfiguration": MLModelUpgradeApp.STRATEGY_DYNAMIC_RECONFIGURATION,
    "shadow_mode": MLModelUpgradeApp.STRATEGY_SHADOW_MODE,
}

DEFAULT_MODEL_NAME = "point-cloud-object-detection-torchtrt-fp16-hw-quadro-rtx-6000-v130-202609240755"
DEFAULT_TARGETS = ["triton-server-srisu1"]


def parse_model_tag(text: str) -> ModelTag:
    """Parses a model tag given as 'key=value'

    Args:
        text (str): Model tag
    Returns:
        ModelTag: Model tag
    Raises:
        argparse.ArgumentTypeError: If the text has no '='
    """
    if "=" not in text:
        raise argparse.ArgumentTypeError(f"invalid model tag '{text}', expected key=value")
    key, value = text.split("=", 1)
    tag = ModelTag()
    tag.key = key.strip()
    tag.value = value.strip()
    return tag


def build_request(options: argparse.Namespace) -> DeploymentRequest.Goal:
    """Builds the deployment request of the ML Model Upgrade application from the command line options

    Args:
        options (argparse.Namespace): Command line options (see 'add_arguments')
    Returns:
        DeploymentRequest.Goal: Deployment request
    Raises:
        ValueError: If the options do not fit together
    """
    strategy = STRATEGIES[options.strategy]
    if options.uninstall_strategy and strategy != MLModelUpgradeApp.STRATEGY_SHADOW_MODE:
        raise ValueError("--uninstall-strategy requires --strategy shadow_mode")
    if options.model_tags and options.model_version != "latest":
        raise ValueError("--model-tag requires --model-version latest")
    if options.unload and options.not_triton_based:
        raise ValueError("--unload requires a Triton-based ITS service")

    deployment_request = DeploymentRequest.Goal()
    deployment_request.id = REQUEST_ID

    app = Application()
    app.header.id = "ml_model_upgrade_app"
    app.type = Application.TYPE_ML_MODEL_UPGRADE
    upgrade_app = app.ml_model_upgrade_app
    upgrade_app.ml_its_service_type = SERVICE_TYPES[options.service_type]
    upgrade_app.upgrade_strategy = strategy
    upgrade_app.uninstall_upgrade_strategy = options.uninstall_strategy
    if not options.uninstall_strategy:
        upgrade_app.model_name = options.model_name
        upgrade_app.model_version = options.model_version
        upgrade_app.model_tags = list(options.model_tags or [])
    upgrade_app.ml_model_deployment_targets = list(options.targets or DEFAULT_TARGETS)
    upgrade_app.triton_based = not options.not_triton_based
    upgrade_app.unload = options.unload
    deployment_request.apps.append(app)
    return deployment_request


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """Adds the options of the ML Model Upgrade application

    Args:
        parser (argparse.ArgumentParser): Parser of the command line options
    """
    parser.add_argument(
        "--service-type",
        choices=sorted(SERVICE_TYPES),
        default="point_cloud_object_detection",
        help="type of the ML-based ITS service (default: point_cloud_object_detection)",
    )
    parser.add_argument(
        "--strategy",
        choices=sorted(STRATEGIES),
        default="dynamic_reconfiguration",
        help="upgrade strategy (default: dynamic_reconfiguration)",
    )
    parser.add_argument(
        "--uninstall-strategy", action="store_true", help="uninstall the shadow mode instead of deploying a model"
    )
    parser.add_argument(
        "--model-name", default=DEFAULT_MODEL_NAME, help=f"model in the MLflow model registry (default: {DEFAULT_MODEL_NAME})"
    )
    parser.add_argument("--model-version", default="1.0.0", help="semantic version of the model or 'latest' (default: 1.0.0)")
    parser.add_argument(
        "--model-tag",
        action="append",
        dest="model_tags",
        type=parse_model_tag,
        metavar="KEY=VALUE",
        help="tag the model version must match, may be repeated (only with --model-version latest)",
    )
    parser.add_argument(
        "--target",
        action="append",
        dest="targets",
        metavar="TARGET",
        help=f"Kubernetes service name of a Triton server, may be repeated (default: {' '.join(DEFAULT_TARGETS)})",
    )
    parser.add_argument("--not-triton-based", action="store_true", help="the ML-based ITS service is not Triton-based")
    parser.add_argument("--unload", action="store_true", help="unload the model instead of deploying or upgrading it")


def deploy(args=None) -> None:
    """Sends the deployment request of the ML Model Upgrade application

    Args:
        args: Command line arguments (including ROS arguments), defaults to sys.argv
    """
    run(
        "Sends the deployment request of the ML Model Upgrade application",
        lambda options, _: build_request(options),
        add_arguments,
        ANALYSIS_ACTION_NAME,
        args,
    )
