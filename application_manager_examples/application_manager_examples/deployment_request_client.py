# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

"""Action client sending one deployment request to the Application Manager, and the main function of all examples"""

import argparse
import sys
from collections.abc import Callable
from typing import Any, Optional

import rclpy
from action_msgs.msg import GoalStatus
from application_manager_interfaces.action import DeploymentRequest
from rcl_interfaces.msg import ParameterDescriptor
from rclpy.action import ActionClient
from rclpy.executors import ExternalShutdownException
from rclpy.node import Node

# Deployment request action of the Application Manager as called by the event detector operator plugin
DEFAULT_ACTION_NAME = "/event_detector_operator_plugin/operator_plugin/deployment_request"

# Deployment request action shared by the event detectors of all locations
ANALYSIS_ACTION_NAME = "/analysis/deployment_request"

# Builds the deployment request from the command line options; the node provides, e.g., the current time
RequestBuilder = Callable[[argparse.Namespace, Node], DeploymentRequest.Goal]


class DeploymentRequestClient(Node):
    """Action client sending one deployment request to the Application Manager and shutting down with its result"""

    def __init__(self, default_action_name: str = DEFAULT_ACTION_NAME) -> None:
        """Constructor

        Args:
            default_action_name (str, optional): Default of the parameter 'action_name'
        """
        super().__init__("deployment_request_client")
        self.action_name = self.declare_and_load_parameter(
            "action_name",
            rclpy.Parameter.Type.STRING,
            "Name of the deployment request action of the Application Manager",
            default_action_name,
        )
        self.action_client = ActionClient(self, DeploymentRequest, self.action_name)
        self.succeeded = False

    def declare_and_load_parameter(
        self,
        name: str,
        param_type: rclpy.Parameter.Type,
        description: str,
        default: Any = None,
        is_required: bool = False,
        read_only: bool = False,
        additional_constraints: str = "",
    ) -> Any:
        """Declares a parameter of the node and loads its value

        Args:
            name (str): Name of the parameter
            param_type (rclpy.Parameter.Type): Type of the parameter
            description (str): Description of the parameter
            default (Any, optional): Default value, None to declare the parameter without default value
            is_required (bool, optional): Whether the node exits if the parameter has no value
            read_only (bool, optional): Whether the parameter can only be set at startup
            additional_constraints (str, optional): Description of additional constraints of the parameter
        Returns:
            Any: Value of the parameter, the default value if it is not set (None without default value)
        """
        descriptor = ParameterDescriptor(
            description=description,
            read_only=read_only,
            additional_constraints=additional_constraints,
        )
        if default is not None:
            rclpy.Parameter(name, param_type, default)  # raises ValueError if the default does not match the type
        if default is None or (isinstance(default, (list, tuple)) and not default):
            # declaration by type only, as rclpy would infer the type BYTE_ARRAY from an empty array
            self.declare_parameter(name, param_type, descriptor=descriptor)
        else:
            self.declare_parameter(name, default, descriptor=descriptor)
        try:
            return self.get_parameter(name).value
        except rclpy.exceptions.ParameterUninitializedException:
            if is_required:
                self.get_logger().fatal(f"Parameter '{name}' is required")
                sys.exit(1)
            return default

    def send_goal(self, deployment_request: DeploymentRequest.Goal, timeout: float) -> bool:
        """Sends the deployment request after the action server is available

        Args:
            deployment_request (DeploymentRequest.Goal): Deployment request
            timeout (float): Time to wait for the action server in seconds
        Returns:
            bool: Whether the request was sent (False if the action server is not available within the timeout)
        """
        self.get_logger().info(f"Waiting for action server '{self.action_name}' ...")
        if not self.action_client.wait_for_server(timeout_sec=timeout):
            self.get_logger().error(f"Action server '{self.action_name}' not available after {timeout:.0f} s")
            return False
        self.get_logger().info(
            f"Sending {'shutdown' if deployment_request.shutdown else 'deployment'} request '{deployment_request.id}'"
        )
        future = self.action_client.send_goal_async(deployment_request, feedback_callback=self.feedback_callback)
        future.add_done_callback(self.goal_response_callback)
        return True

    def goal_response_callback(self, future) -> None:
        """Requests the result if the action server accepts the goal, shuts down otherwise"""
        goal_handle = future.result()
        if not goal_handle.accepted:
            self.get_logger().error("Goal rejected")
            rclpy.shutdown()
            return
        self.get_logger().info("Goal accepted")
        goal_handle.get_result_async().add_done_callback(self.get_result_callback)

    def feedback_callback(self, feedback_msg) -> None:
        """Logs the feedback of the action server"""
        self.get_logger().info(f"Feedback: {feedback_msg.feedback.message}")

    def get_result_callback(self, future) -> None:
        """Logs the result of the action server, stores whether the goal succeeded, and shuts down"""
        result = future.result()
        if result.status == GoalStatus.STATUS_SUCCEEDED:
            self.succeeded = True
            self.get_logger().info(f"Goal succeeded: {result.result.message}")
        else:
            # a failed goal is aborted (STATUS_ABORTED); the result message gives the reason
            self.get_logger().error(f"Goal failed with status {result.status}: {result.result.message}")
        rclpy.shutdown()


def run(
    description: str,
    build_request: RequestBuilder,
    add_arguments: Optional[Callable[[argparse.ArgumentParser], None]] = None,
    default_action_name: str = DEFAULT_ACTION_NAME,
    args: Optional[list[str]] = None,
) -> None:
    """Sends the deployment request built from the command line options and exits with 0 if it succeeded, 1 otherwise

    The request builder may raise a ValueError for an invalid combination of options, which is reported as usage error.

    Args:
        description (str): Description of the executable in its help
        build_request (RequestBuilder): Builds the deployment request from the command line options
        add_arguments (Callable[[argparse.ArgumentParser], None], optional): Adds the options of the executable
        default_action_name (str, optional): Default of the parameter 'action_name'
        args (list[str], optional): Command line arguments (including ROS arguments), defaults to sys.argv
    """
    args = sys.argv if args is None else args
    parser = argparse.ArgumentParser(description=description)
    if add_arguments is not None:
        add_arguments(parser)
    parser.add_argument("--timeout", type=float, default=30.0, help="time to wait for the action server in seconds (default: 30)")
    options = parser.parse_args(rclpy.utilities.remove_ros_args(args)[1:])

    rclpy.init(args=args)
    client = DeploymentRequestClient(default_action_name)
    try:
        deployment_request = build_request(options, client)
        if client.send_goal(deployment_request, options.timeout):
            rclpy.spin(client)
    except ValueError as e:
        parser.error(str(e))
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        if rclpy.ok():
            rclpy.shutdown()
    sys.exit(0 if client.succeeded else 1)
