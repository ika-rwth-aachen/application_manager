#!/usr/bin/env python3

# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

import asyncio
import base64
import json
import sys
import time
import traceback
import urllib.parse
from typing import Any, Optional

import rclpy
from application_manager.application_registry_interface import ApplicationRegistryInterface
from application_manager.applications.collective_perception_app import CollectivePerceptionApp
from application_manager.applications.cooperative_perception_planning_app import CooperativePerceptionPlanningApp
from application_manager.applications.cooperative_trajectory_planning_app import CooperativeTrajectoryPlanningApp
from application_manager.applications.ml_model_upgrade_app import MLModelUpgradeApp
from application_manager.applications.pose_point_cloud_db_recording_app import PosePointCloudDBRecordingApp
from application_manager.applications.rita_perception_on_demand_app import RitaPerceptionOnDemandApp
from application_manager.applications.rita_ros_recording_on_demand_app import RitaROSRecordingOnDemandApp
from application_manager.applications.shadow_mode_detection_eval_app import ShadowModeDetectionEvalApp
from application_manager.connections.mqtt_connection import MQTTConnection
from application_manager.deployment_models import (
    CustomResourceDeployment,
    HelmRelease,
    PodCommandExecutionManifest,
)
from application_manager.evaluation_log import get_goal_id, get_request_keys, get_requester_ids, log_eval
from application_manager.feedback import ApplicationManagerFeedback
from application_manager.helm_api import HelmAPI
from application_manager.kubernetes_api import KubernetesAPI
from application_manager.mlflow_api import MLflowAPI
from application_manager.services.cooperative_trajectory_planner_service import CooperativeTrajectoryPlannerService
from application_manager.services.event_detector_database_service import EventDetectorDatabaseService
from application_manager.services.event_detector_recording_trigger_service import EventDetectorRecordingTriggerService
from application_manager.services.k8s_configmap_watcher_service import K8sConfigmapWatcherService
from application_manager.services.object_fusion_service import ObjectFusionService
from application_manager.services.ouster_lidar_driver_service import OusterLidarDriverService
from application_manager.services.point_cloud_object_detection_service import PointCloudObjectDetectionService
from application_manager_interfaces.action import DeploymentRequest
from application_manager_interfaces.msg import Application, Connection
from rcl_interfaces.msg import ParameterDescriptor
from rclpy.action import ActionServer, CancelResponse, GoalResponse
from rclpy.node import Node
from rclpy.qos import qos_profile_services_default, QoSProfile

# Queue depth of the goal service of the deployment request action
GOAL_SERVICE_QUEUE_DEPTH = 100


def get_registry_password(registry_auths: dict, url: str) -> Optional[str]:
    """Returns the password of the registry on the host of a URL, e.g. the token of the model registry

    Args:
        registry_auths (dict): Credentials by registry ('auths' of a Docker config JSON)
        url (str): URL of the service that needs the password
    Returns:
        Optional[str]: Password ('password', or the part of 'auth' after 'user:') of the first registry on the
            host of the URL, otherwise of the first registry; None if there is none
    """
    host = urllib.parse.urlsplit(url).hostname
    same_host = [
        credentials
        for registry, credentials in registry_auths.items()
        if urllib.parse.urlsplit(f"//{registry.split('://')[-1]}").hostname == host
    ]
    for credentials in same_host + list(registry_auths.values()):
        if credentials.get("password"):
            return credentials["password"]
        if credentials.get("auth"):
            return base64.b64decode(credentials["auth"]).decode().partition(":")[2]
    return None


class ApplicationManagerNode(Node):
    """ROS node of the Application Manager

    Provides the DeploymentRequest action server: decomposes the applications and Connections of a DeploymentRequest into
    Helm releases, Custom Resources, and commands to be executed in pods, and deploys them on Kubernetes.
    """

    def __init__(self):
        """Application Manager node class inheriting from the Node class"""
        super().__init__("application_manager")

        # ITS services
        self.event_detector_database_service = EventDetectorDatabaseService()
        self.event_detector_recording_trigger_service = EventDetectorRecordingTriggerService()
        self.k8s_configmap_watcher_service = K8sConfigmapWatcherService()
        self.ouster_lidar_driver_service = OusterLidarDriverService()
        self.point_cloud_object_detection_service = PointCloudObjectDetectionService()
        # ITS services using other ITS services
        self.cooperative_trajectory_planner_service = CooperativeTrajectoryPlannerService(
            self.k8s_configmap_watcher_service,
        )
        self.object_fusion_service = ObjectFusionService(
            self.k8s_configmap_watcher_service,
        )

        # applications
        self.collective_perception_app = CollectivePerceptionApp(
            self.point_cloud_object_detection_service,
            self.object_fusion_service,
        )
        self.cooperative_perception_planning_app = CooperativePerceptionPlanningApp(
            self.object_fusion_service,
            self.cooperative_trajectory_planner_service,
        )
        self.cooperative_trajectory_planning_app = CooperativeTrajectoryPlanningApp(
            self.point_cloud_object_detection_service,
            self.cooperative_trajectory_planner_service,
        )
        self.ml_model_upgrade_app = MLModelUpgradeApp(
            self.point_cloud_object_detection_service,
        )
        self.pose_point_cloud_db_recording_app = PosePointCloudDBRecordingApp(self.event_detector_database_service)
        self.rita_perception_app = RitaPerceptionOnDemandApp(
            self.point_cloud_object_detection_service,
            self.ouster_lidar_driver_service,
        )
        self.rita_ros_recording_app = RitaROSRecordingOnDemandApp()
        self.shadow_mode_detection_eval_app = ShadowModeDetectionEvalApp(
            self.event_detector_database_service,
            self.event_detector_recording_trigger_service,
        )

        # connection types
        self.mqtt_connection = MQTTConnection()

        self.load_parameters()
        self.setup()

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

    def load_parameters(self):
        """Declares and loads parameters used in the node."""
        # node label key: default of the node label keys of all applications and connection types
        self.k8s_node_label_key = self.declare_and_load_parameter(
            "k8s_node_label_key",
            rclpy.Parameter.Type.STRING,
            "Key of the Kubernetes node label used to identify nodes in the cluster. If set, it is the default of the "
            "node label keys of all applications and of the Connections. If empty, each of them keeps its own default.",
            "",
        )

        # parameter loading of the ITS services
        self.cooperative_trajectory_planner_service.load_parameters(self)
        self.event_detector_database_service.load_parameters(self)
        self.event_detector_recording_trigger_service.load_parameters(self)
        self.k8s_configmap_watcher_service.load_parameters(self)
        self.object_fusion_service.load_parameters(self)
        self.point_cloud_object_detection_service.load_parameters(self)

        # parameter loading of the applications
        self.collective_perception_app.load_parameters(self, self.k8s_node_label_key)
        self.cooperative_perception_planning_app.load_parameters(self, self.k8s_node_label_key)
        self.cooperative_trajectory_planning_app.load_parameters(self, self.k8s_node_label_key)
        self.ml_model_upgrade_app.load_parameters(self, self.k8s_node_label_key)
        self.pose_point_cloud_db_recording_app.load_parameters(self, self.k8s_node_label_key)
        self.rita_perception_app.load_parameters(self, self.k8s_node_label_key)
        self.rita_ros_recording_app.load_parameters(self)
        self.shadow_mode_detection_eval_app.load_parameters(self, self.k8s_node_label_key)

        # parameter loading of the connection types
        self.mqtt_connection.load_parameters(self, self.k8s_node_label_key)

        # common parameters
        self.cluster_config_file = self.declare_and_load_parameter(
            "cluster_config",
            rclpy.Parameter.Type.STRING,
            "Kubernetes cluster configuration file (absolute or relative to the working directory); if empty, the "
            "environment variable KUBECONFIG, the in-cluster configuration (inside a Kubernetes pod) or ~/.kube/config "
            "is used.",
            "",
        )
        self.deployment_action_name = self.declare_and_load_parameter(
            "deployment_action_name",
            rclpy.Parameter.Type.STRING,
            "Name of the action receiving the deployment requests.",
            is_required=True,
        )
        self.helm_release_tag = self.declare_and_load_parameter(
            "helm_release_tag",
            rclpy.Parameter.Type.STRING,
            "Prefix for Helm releases installed by the Application Manager",
            "",
        )
        self.namespace = self.declare_and_load_parameter(
            "namespace",
            rclpy.Parameter.Type.STRING,
            "Namespace in which the deployment is created.",
            "default",
        )
        ros_middleware_options = {"rmw_cyclonedds_cpp", "rmw_fastrtps_cpp", "rmw_zenoh_cpp"}
        self.ros_middleware_implementation = self.declare_and_load_parameter(
            "ros_middleware_implementation",
            rclpy.Parameter.Type.STRING,
            "ROS Middleware Implementation to be used by deployed applications.",
            "rmw_fastrtps_cpp",
            additional_constraints="Allowed values: rmw_cyclonedds_cpp, rmw_fastrtps_cpp, rmw_zenoh_cpp",
        )
        self.zenoh_router_port = self.declare_and_load_parameter(
            "zenoh_router_port",
            rclpy.Parameter.Type.INTEGER,
            "Port of the Zenoh routers of the nodes. With RMW Zenoh, the deployed ITS services connect to the Zenoh "
            "router of their node at this port.",
            7447,
        )
        if self.ros_middleware_implementation not in ros_middleware_options:
            self.get_logger().fatal(
                f"Parameter 'ros_middleware_implementation' must be one of {sorted(ros_middleware_options)}, "
                f"got '{self.ros_middleware_implementation}'."
            )
            sys.exit(1)

        # application registry parameters
        self.configmap_application_registry_interface = self.declare_and_load_parameter(
            "configmap_application_registry_interface",
            rclpy.Parameter.Type.STRING,
            "Name of ConfigMap containing the application registry interface file.",
            "",
        )
        self.secret_credentials_app_registry = self.declare_and_load_parameter(
            "secret_credentials_app_registry",
            rclpy.Parameter.Type.STRING,
            "Name of the secret (type kubernetes.io/dockerconfigjson) containing the registry credentials: used for "
            "pulling Helm charts from OCI registries, as image pull secret, and for the model registry.",
            is_required=True,
        )
        self.uri_model_registry = self.declare_and_load_parameter(
            "uri_model_registry",
            rclpy.Parameter.Type.STRING,
            "URI of the model registry.",
            "",
        )

    def setup(self):
        """Sets up ROS2 action server, initialize Kubernetes API and Helm API"""
        self.action_server = ActionServer(
            self,
            DeploymentRequest,
            self.deployment_action_name,
            execute_callback=self.action_execute_callback,
            goal_callback=self.action_handle_goal,
            cancel_callback=self.action_handle_cancel,
            handle_accepted_callback=self.action_handle_accepted,
            goal_service_qos_profile=QoSProfile(
                history=qos_profile_services_default.history,
                depth=GOAL_SERVICE_QUEUE_DEPTH,
                reliability=qos_profile_services_default.reliability,
                durability=qos_profile_services_default.durability,
            ),
        )

        # initialize Kubernetes API with the first available cluster configuration
        try:
            self.kubernetes_api = KubernetesAPI(self.get_logger(), self.cluster_config_file)
        except Exception as e:
            self.get_logger().fatal(f"Cannot access the Kubernetes cluster: {e}")
            sys.exit(1)
        self.get_logger().info(f"Accessing the Kubernetes cluster with the {self.kubernetes_api.cluster_config_source}.")

        # load the registry credentials (Docker config JSON) from the Kubernetes secret
        secret = self.kubernetes_api.read_namespaced_secret(
            secret_name=self.secret_credentials_app_registry, namespace=self.namespace
        )
        if secret is None:
            self.get_logger().fatal(f"Secret '{self.secret_credentials_app_registry}' not found in namespace '{self.namespace}'.")
            sys.exit(1)
        try:
            registry_config = base64.b64decode(secret.data[".dockerconfigjson"]).decode()
            registry_auths = json.loads(registry_config)["auths"]
        except (KeyError, TypeError, ValueError) as e:
            self.get_logger().fatal(
                f"Secret '{self.secret_credentials_app_registry}' contains no valid Docker config JSON (type "
                f"kubernetes.io/dockerconfigjson): {type(e).__name__}"
            )
            sys.exit(1)

        # read the application registry interface from ConfigMap if provided
        if self.configmap_application_registry_interface:
            app_registry_interface_configmap = self.kubernetes_api.read_namespaced_configmap(
                configmap_name=self.configmap_application_registry_interface, namespace=self.namespace
            )
            if app_registry_interface_configmap is None:
                self.get_logger().fatal(
                    "Parameter 'configmap_application_registry_interface' was set, but ConfigMap "
                    f"'{self.configmap_application_registry_interface}' was not found in namespace "
                    f"'{self.namespace}'."
                )
                sys.exit(1)
            try:
                self.application_registry_interface = ApplicationRegistryInterface.from_yaml(
                    app_registry_interface_configmap.data["application_registry_interface.yml"]
                )
            except ValueError as e:
                self.get_logger().fatal(
                    f"Invalid application registry interface in ConfigMap "
                    f"'{self.configmap_application_registry_interface}': {e}"
                )
                sys.exit(1)
        else:
            self.application_registry_interface = ApplicationRegistryInterface()

        # initialize Helm API (the registry credentials authenticate the pulls of charts from OCI registries)
        self.helm_api = HelmAPI(
            self.get_logger(),
            registry_config=registry_config,
            kube_config_file=self.kubernetes_api.cluster_config_file,
        )

        # Check once at startup whether the pyhelm3 client can connect to the cluster
        try:
            self.temporary_event_loop(self.helm_api.check_cluster_connection())
        except Exception:
            self.get_logger().fatal("The Helm client cannot connect to the cluster (error logged above).")
            sys.exit(1)

        # Resolve the charts of all entries of the application registry interface: an entry of a type without public
        # default chart must specify the chart
        default_charts = {
            service.app_type: service.default_chart
            for service in (
                self.cooperative_trajectory_planner_service,
                self.event_detector_database_service,
                self.event_detector_recording_trigger_service,
                self.k8s_configmap_watcher_service,
                self.object_fusion_service,
                self.ouster_lidar_driver_service,
                self.point_cloud_object_detection_service,
            )
        }
        default_charts[self.mqtt_connection.connection_type] = self.mqtt_connection.default_chart
        try:
            registry_charts = {
                entry_type: self.application_registry_interface.get_chart_and_version(default_chart, entry_type)
                for entry_type, default_chart in default_charts.items()
                if self.application_registry_interface.has_chart_entry(entry_type)
            }
        except ValueError as e:
            configmap = self.configmap_application_registry_interface
            self.get_logger().fatal(f"Invalid application registry interface in ConfigMap '{configmap}': {e}")
            sys.exit(1)

        # Fetch once at startup the charts that the application registry interface specifies for the ITS services
        # and connections the Application Manager installs itself, so that goals do not wait for the registries. The
        # charts of the other types are fetched on first use.
        charts_to_fetch = [
            registry_charts[entry_type]
            for entry_type in (
                self.event_detector_database_service.app_type,
                self.event_detector_recording_trigger_service.app_type,
                self.ouster_lidar_driver_service.app_type,
                self.point_cloud_object_detection_service.app_type,
                self.mqtt_connection.connection_type,
            )
            if entry_type in registry_charts
        ]
        failed_charts = self.temporary_event_loop(self.helm_api.fetch_charts(charts_to_fetch))
        if failed_charts:
            self.get_logger().fatal(
                f"Failed to fetch the charts {failed_charts} of the application registry interface (errors logged " "above)."
            )
            sys.exit(1)

        # initialize list with Helm releases for each DeploymentRequest
        self.deployment_request_helm_releases = {}

        # initialize MLflow API (only if a model registry URI was provided)
        self.mlflow_api = None
        if self.uri_model_registry:
            self.mlflow_api = MLflowAPI(self.uri_model_registry, get_registry_password(registry_auths, self.uri_model_registry))

        self.get_logger().info("Application Manager is set up and ready to receive DeploymentRequests.")

    def action_handle_goal(self, goal_request: DeploymentRequest.Goal) -> GoalResponse:
        """This callback is invoked when an action goal is requested

        Args:
            goal_request (DeploymentRequest.Goal): Deployment request
        Returns:
            GoalResponse: Accept or reject the goal, determines if the action should be executed or not
        """
        # Structured log line for the evaluation: the Application Manager takes the goal. Goals are processed one
        # after the other, so a goal waits (in the middleware) while the previous goal is executed.
        log_eval(
            self.get_logger(),
            "am_goal_received",
            deployment_request_id=goal_request.id,
            shutdown=goal_request.shutdown,
            requester_ids=get_requester_ids(goal_request),
            app_types=[app.type for app in goal_request.apps],
            connection_ids=[connection.id for connection in goal_request.connections],
        )
        if not goal_request.shutdown:
            self.get_logger().info(f"[Deployment] Received DeploymentRequest '{goal_request.id}'.")
        else:
            self.get_logger().info(f"[Shutdown] Received DeploymentRequest '{goal_request.id}'.")

        # Check if the goal request interface is valid
        try:
            assert isinstance(goal_request, DeploymentRequest.Goal), "Request is not an instance of DeploymentRequest.Goal"
            assert isinstance(goal_request.apps, list), "Apps is not a list"
            assert isinstance(goal_request.connections, list), "Connections is not a list"
            return GoalResponse.ACCEPT

        # If any checks fail, reject the goal
        except AssertionError as e:
            self.get_logger().error(f"DeploymentRequest '{goal_request.id}' rejected due to error: '{e}'.")
            log_eval(
                self.get_logger(),
                "am_goal_rejected",
                deployment_request_id=goal_request.id,
                shutdown=goal_request.shutdown,
                error=str(e),
            )
            return GoalResponse.REJECT

    def action_handle_cancel(self, goal_handle: DeploymentRequest.Goal) -> CancelResponse:
        """This callback is invoked when a running action is requested to cancel by the action client

        Args:
            goal_handle (DeploymentRequest.Goal): Deployment request
        Returns:
            CancelResponse: Accept or reject the cancel request
        """
        self.get_logger().info(f"Received request to cancel DeploymentRequest '{goal_handle.request.id}'.")
        return CancelResponse.ACCEPT

    def action_handle_accepted(self, goal_handle: DeploymentRequest.Goal) -> None:
        """This callback is invoked when an action goal request is accepted

        Args:
            goal_handle (DeploymentRequest.Goal): Deployment request
        """
        self.get_logger().info(f"DeploymentRequest '{goal_handle.request.id}' accepted.")
        log_eval(
            self.get_logger(),
            "am_goal_accepted",
            goal_id=get_goal_id(goal_handle),
            deployment_request_id=goal_handle.request.id,
            shutdown=goal_handle.request.shutdown,
            requester_ids=get_requester_ids(goal_handle.request),
        )
        goal_handle.execute()

    def action_execute_callback(
        self,
        goal_handle: DeploymentRequest.Goal,
    ) -> DeploymentRequest.Result:
        """Processes the action goal and aborts it with the error as result message if processing raises an exception

        A ValueError marks an invalid DeploymentRequest and is logged without traceback, any other exception with
        traceback.

        Args:
            goal_handle (DeploymentRequest.Goal): Deployment request
        Returns:
            DeploymentRequest.Result: Result after goal is finished
        """
        try:
            return self.process_deployment_request(goal_handle)
        except Exception as e:
            result = DeploymentRequest.Result()
            if isinstance(e, ValueError):
                result.message = f"DeploymentRequest '{goal_handle.request.id}' failed: {e}"
                self.get_logger().error(f"{result.message}\n")
            else:
                result.message = f"DeploymentRequest '{goal_handle.request.id}' failed: {type(e).__name__}: {e}"
                self.get_logger().error(f"{result.message}\n{traceback.format_exc()}")
            if goal_handle.is_active:
                goal_handle.abort()
            return result

    def process_deployment_request(
        self,
        goal_handle: DeploymentRequest.Goal,
    ) -> DeploymentRequest.Result:
        """Processing and execution of action goal

        Args:
            goal_handle (DeploymentRequest.Goal): Deployment request
        Returns:
            DeploymentRequest.Result: Result after goal is finished
        """
        deployment_request = goal_handle.request
        # Goal context of the structured log lines for the evaluation
        start_wall_time_ns = time.time_ns()
        goal_id = get_goal_id(goal_handle)
        requester_ids = get_requester_ids(deployment_request)

        helm_releases: list[HelmRelease] = []
        cr_deployments: list[CustomResourceDeployment] = []
        pod_command_execution_manifests: list[PodCommandExecutionManifest] = []

        # Configure the Helm releases and the Custom Resources for the applications
        if deployment_request.apps:
            helm_releases.extend(
                self.configure_helm_releases_applications(apps=deployment_request.apps, namespace=self.namespace)
            )
            cr_deployments.extend(
                self.configure_custom_resource_deployments_applications(
                    apps=deployment_request.apps,
                    namespace=self.namespace,
                    shutdown=deployment_request.shutdown,
                    deployment_request_id=deployment_request.id,
                )
            )
            pod_command_execution_manifests.extend(
                self.configure_pod_command_execution_applications(
                    apps=deployment_request.apps,
                    namespace=self.namespace,
                )
            )

        # Split the Connections into shared and dedicated Connections:
        # - A Connection with requesters is shared. It is deployed as Custom Resource which tracks its requesters, so
        #   that the Connection is kept as long as at least one requester requests it.
        # - A Connection without requesters is dedicated to this DeploymentRequest. It is deployed as Helm releases,
        #   which are uninstalled with the shutdown of this DeploymentRequest.
        shared_connections = [connection for connection in deployment_request.connections if connection.requester_ids]
        dedicated_connections = [connection for connection in deployment_request.connections if not connection.requester_ids]

        # Shared applications are deployed as Custom Resources. Their Connections are expected to be shared as well.
        if cr_deployments and dedicated_connections:
            self.get_logger().warning(
                f"DeploymentRequest '{deployment_request.id}' contains a shared application, but Connections "
                f"without requester IDs: {[connection.id for connection in dedicated_connections]}. These "
                "Connections are deployed as Helm releases and uninstalled with the shutdown of this "
                "DeploymentRequest, even if other requesters still need them."
            )

        # Configure the Helm releases for the dedicated Connections and the Custom Resources for the shared Connections
        if dedicated_connections:
            helm_releases.extend(
                self.configure_helm_releases_connections(connections=dedicated_connections, namespace=self.namespace)
            )
        if shared_connections:
            cr_deployments.extend(
                self.configure_custom_resource_deployments_connections(
                    connections=shared_connections,
                    namespace=self.namespace,
                    shutdown=deployment_request.shutdown,
                    deployment_request_id=deployment_request.id,
                )
            )

        feedback_list: list[ApplicationManagerFeedback] = []
        # Install all Helm releases concurrently
        if helm_releases and not deployment_request.shutdown:
            feedback_list.extend(self.temporary_event_loop(self.helm_api.install_releases_concurrently(helm_releases)))
            self.deployment_request_helm_releases.setdefault(deployment_request.id, []).extend(helm_releases)
        # Deploy all Custom Resources concurrently
        if cr_deployments:
            cr_feedback_list = self.temporary_event_loop(self.kubernetes_api.deploy_custom_resources_concurrently(cr_deployments))
            feedback_list.extend(cr_feedback_list)
            # Structured log line for the evaluation per Custom Resource: requests set or withdrawn, and the
            # generation after the change (the operator logs the generation it reconciles)
            for cr_deployment, feedback in zip(cr_deployments, cr_feedback_list):
                request_keys_set, request_keys_withdrawn = get_request_keys(cr_deployment.body)
                details = dict(feedback.details or {})
                log_eval(
                    self.get_logger(),
                    "am_cr_deployed",
                    goal_id=goal_id,
                    deployment_request_id=deployment_request.id,
                    shutdown=deployment_request.shutdown,
                    kind=details.pop("kind", cr_deployment.body.get("kind")),
                    name=details.pop("name", cr_deployment.name),
                    operation=details.pop("operation", None),
                    generation=details.pop("generation", None),
                    resource_version=details.pop("resource_version", None),
                    request_keys_set=request_keys_set,
                    request_keys_withdrawn=request_keys_withdrawn,
                    succeeded=feedback.operation_succeeded,
                    **details,
                )
        # Execute all commands per pod concurrently
        if pod_command_execution_manifests:
            feedback_list.extend(
                self.temporary_event_loop(self.kubernetes_api.execute_pod_commands_concurrently(pod_command_execution_manifests))
            )

        # if shutdown is requested and if there are Helm releases for the DeploymentRequest, uninstall them
        if deployment_request.shutdown and self.deployment_request_helm_releases.get(deployment_request.id):
            # find all releases for the DeploymentRequest by means of the stored releases and uninstall them
            release_names = [
                release.release_name for release in self.deployment_request_helm_releases.get(deployment_request.id, [])
            ]
            self.temporary_event_loop(self.helm_api.uninstall_listed_releases(release_names, self.namespace))
            self.deployment_request_helm_releases.pop(deployment_request.id, None)

            feedback = ApplicationManagerFeedback(
                message=(
                    f"Uninstallation of all Helm releases for DeploymentRequest '{deployment_request.id}' "
                    "triggered successfully."
                ),
                operation_succeeded=True,
            )
            feedback_list.append(feedback)
            self.get_logger().info(f"{feedback.message}")

        # ROS2 Action Server: Publish feedback messages
        for feedback in feedback_list:
            goal_handle.publish_feedback(DeploymentRequest.Feedback(message=feedback.message))

        # ROS2 Action Server: Set result and finish the action
        result = DeploymentRequest.Result()
        goal_succeeded = all(feedback.operation_succeeded for feedback in feedback_list)
        # Structured log line for the evaluation: all Custom Resources are patched, Helm releases installed, and
        # commands executed
        wall_time_ns = time.time_ns()
        log_eval(
            self.get_logger(),
            "am_goal_finished",
            goal_id=goal_id,
            deployment_request_id=deployment_request.id,
            shutdown=deployment_request.shutdown,
            requester_ids=requester_ids,
            succeeded=goal_succeeded,
            operations=len(feedback_list),
            failed_operations=sum(1 for feedback in feedback_list if not feedback.operation_succeeded),
            custom_resources=len(cr_deployments),
            helm_releases=len(helm_releases),
            pod_command_executions=len(pod_command_execution_manifests),
            start_wall_time_ns=start_wall_time_ns,
            duration_s=round((wall_time_ns - start_wall_time_ns) * 1e-9, 6),
            wall_time_ns=wall_time_ns,
        )
        if goal_succeeded:
            result.message = f"DeploymentRequest '{deployment_request.id}' successfully processed."
            self.get_logger().info(f"{result.message}\n")
            goal_handle.succeed()
        else:
            result.message = f"DeploymentRequest '{deployment_request.id}' failed to process completely."
            self.get_logger().error(f"{result.message}\n")
            goal_handle.abort()
        return result

    def configure_helm_releases_applications(
        self,
        apps: list[Application],
        namespace: str,
    ) -> list[HelmRelease]:
        """Configures Helm releases for applications based on application type

        Args:
            apps (list[Application]): Applications to configure
            namespace (str): Namespace to deploy the application to
        Returns:
            list[HelmRelease]: Helm releases for the applications
        """
        helm_releases: list[HelmRelease] = []
        for app in apps:

            # Application-specific configurations
            if app.type == app.TYPE_POSE_POINT_CLOUD_DB_RECORDING:
                self.pose_point_cloud_db_recording_app.setup(
                    ros_middleware_implementation=self.ros_middleware_implementation,
                    zenoh_router_port=self.zenoh_router_port,
                    application_registry_interface=self.application_registry_interface,
                    image_pull_secret=self.secret_credentials_app_registry,
                )
                helm_releases.append(
                    self.pose_point_cloud_db_recording_app.generate_helm_release_ed_database_recording(
                        am_interfaces_app=app,
                        namespace=namespace,
                        application_manager_helm_release_tag=self.helm_release_tag,
                    )
                )

            elif app.type == app.TYPE_ML_MODEL_UPGRADE:
                if self.mlflow_api is None:
                    raise ValueError(
                        "MLflow API is not initialized — parameter 'uri_model_registry' "
                        "must be set to use the ML Model Upgrade application."
                    )
                if not self.ml_model_upgrade_app.model_repo_path:
                    raise ValueError(
                        "Parameter 'applications.ml_model_upgrade.model_repo_path' "
                        "must be set to use the ML Model Upgrade application."
                    )
                self.ml_model_upgrade_app.setup(
                    ml_model_upgrade_app=app,
                    shadow_mode_detection_eval_app=self.shadow_mode_detection_eval_app,
                    kubernetes_api=self.kubernetes_api,
                    mlflow_api=self.mlflow_api,
                    ros_middleware_implementation=self.ros_middleware_implementation,
                    zenoh_router_port=self.zenoh_router_port,
                    application_registry_interface=self.application_registry_interface,
                    image_pull_secret=self.secret_credentials_app_registry,
                )

                # ML model Upgrade strategy is to be executed
                if not app.ml_model_upgrade_app.uninstall_upgrade_strategy and not app.ml_model_upgrade_app.unload:
                    self.ml_model_upgrade_app.deploy_models()

                    # Generate Helm releases for the ML-based ITS services
                    ml_model_upgrade_helm_releases = self.ml_model_upgrade_app.generate_helm_releases(
                        namespace=namespace,
                        application_manager_helm_release_tag=self.helm_release_tag,
                    )
                    helm_releases.extend(ml_model_upgrade_helm_releases)

                # Uninstall the deployment of the specified upgrade strategy
                elif app.ml_model_upgrade_app.uninstall_upgrade_strategy:
                    releases_to_uninstall = self.ml_model_upgrade_app.uninstall_upgrade_strategy()
                    self.temporary_event_loop(self.helm_api.uninstall_listed_releases(releases_to_uninstall, self.namespace))
                    # Remove uninstalled releases from self.deployment_request_helm_releases
                    uninstalled_release_names = set(releases_to_uninstall)
                    self.deployment_request_helm_releases = {
                        dep_request_name: remaining_releases
                        for dep_request_name, release_list in self.deployment_request_helm_releases.items()
                        if (
                            remaining_releases := [
                                release for release in release_list if release.release_name not in uninstalled_release_names
                            ]
                        )
                    }

                # ML model Unload from Triton server
                elif app.ml_model_upgrade_app.unload:
                    if app.ml_model_upgrade_app.triton_based:
                        self.ml_model_upgrade_app.unload_models()
                    else:
                        raise ValueError("Model unload is only supported for Triton-based ML Model Upgrade applications.")

            elif app.type == app.TYPE_RITA_PERCEPTION_ON_DEMAND:
                self.rita_perception_app.setup(
                    rita_app=app,
                    ros_middleware_implementation=self.ros_middleware_implementation,
                    zenoh_router_port=self.zenoh_router_port,
                    application_registry_interface=self.application_registry_interface,
                    image_pull_secret=self.secret_credentials_app_registry,
                )
                rita_perception_helm_releases = self.rita_perception_app.generate_helm_releases(
                    namespace=namespace,
                    kubernetes_api=self.kubernetes_api,
                    application_manager_helm_release_tag=self.helm_release_tag,
                )
                helm_releases.extend(rita_perception_helm_releases)

            else:
                # Further application types to be implemented
                pass

        return helm_releases

    def configure_custom_resource_deployments_applications(
        self,
        apps: list[Application],
        namespace: str,
        shutdown: bool,
        deployment_request_id: str,
    ) -> list[CustomResourceDeployment]:
        """Configures Custom Resources for applications based on application type

        Args:
            apps (list[Application]): Applications to configure
            namespace (str): Namespace to deploy the application to
            shutdown (bool): Flag indicating whether the application is to be shut down
            deployment_request_id (str): ID of the DeploymentRequest (part of the request keys of the Custom
                Resources)
        Returns:
            list[CustomResourceDeployment]: Custom Resource Deployments for the applications
        """
        cr_deployments: list[CustomResourceDeployment] = []
        for app in apps:

            # Application-specific configurations
            if app.type == app.TYPE_COLLECTIVE_PERCEPTION:
                self.collective_perception_app.setup(
                    cp_app=app,
                    ros_middleware_implementation=self.ros_middleware_implementation,
                    zenoh_router_port=self.zenoh_router_port,
                    application_registry_interface=self.application_registry_interface,
                    image_pull_secret=self.secret_credentials_app_registry,
                )
                cr_deployments.extend(
                    self.collective_perception_app.generate_custom_resources(
                        shutdown=shutdown, deployment_request_id=deployment_request_id, namespace=namespace
                    )
                )

            elif app.type == app.TYPE_COOPERATIVE_PERCEPTION_PLANNING:
                self.cooperative_perception_planning_app.setup(
                    cpp_app=app,
                    ros_middleware_implementation=self.ros_middleware_implementation,
                    zenoh_router_port=self.zenoh_router_port,
                    application_registry_interface=self.application_registry_interface,
                    image_pull_secret=self.secret_credentials_app_registry,
                )
                cr_deployments.extend(
                    self.cooperative_perception_planning_app.generate_custom_resources(
                        shutdown=shutdown, deployment_request_id=deployment_request_id, namespace=namespace
                    )
                )

            elif app.type == app.TYPE_COOPERATIVE_TRAJECTORY_PLANNING:
                self.cooperative_trajectory_planning_app.setup(
                    ctp_app=app,
                    ros_middleware_implementation=self.ros_middleware_implementation,
                    zenoh_router_port=self.zenoh_router_port,
                    application_registry_interface=self.application_registry_interface,
                    image_pull_secret=self.secret_credentials_app_registry,
                )
                cr_deployments.extend(
                    self.cooperative_trajectory_planning_app.generate_custom_resources(
                        shutdown=shutdown, deployment_request_id=deployment_request_id, namespace=namespace
                    )
                )

            else:
                # Further application types to be implemented
                pass

        return cr_deployments

    def configure_pod_command_execution_applications(
        self,
        apps: list[Application],
        namespace: str,
    ) -> list[PodCommandExecutionManifest]:
        """Configures Command Execution in specified Pod for applications based on application type

        Args:
            apps (list[Application]): Applications to configure
            namespace (str): Namespace to deploy the application to
            shutdown (bool): Flag indicating whether the application is to be shut down
        Returns:
            list[PodCommandExecutionManifest]: Pod Command Execution configurations for the applications
        """
        pod_command_execution_manifests: list[PodCommandExecutionManifest] = []
        for app in apps:

            # Application-specific configurations
            if app.type == app.TYPE_RITA_ROS_RECORDING_ON_DEMAND:
                self.rita_ros_recording_app.setup(app)
                pod_command_execution_manifests.extend(
                    self.rita_ros_recording_app.generate_pod_command_execution_manifests(
                        namespace=namespace, kubernetes_api=self.kubernetes_api
                    )
                )

        return pod_command_execution_manifests

    def configure_helm_releases_connections(self, connections: list[Connection], namespace: str) -> list[HelmRelease]:
        """Configures source and target clients for each Connection as Helm releases

        Args:
            connections (list[Connection]): Connections to be configured
            namespace (str): Namespace to deploy the Connection to
        Returns:
            list[HelmRelease]: Helm releases for the Connection
        """
        helm_releases: list[HelmRelease] = []
        for connection in connections:

            # Configure the Connection based on the connection type
            if connection.type == connection.TYPE_MQTT:
                self.mqtt_connection.setup(
                    connection=connection,
                    ros_middleware_implementation=self.ros_middleware_implementation,
                    zenoh_router_port=self.zenoh_router_port,
                    application_registry_interface=self.application_registry_interface,
                )
                helm_releases.extend(
                    self.mqtt_connection.generate_helm_releases(
                        namespace=namespace,
                        application_manager_helm_release_tag=self.helm_release_tag,
                    )
                )

            else:
                # Further connection types to be implemented
                pass

        return helm_releases

    def configure_custom_resource_deployments_connections(
        self,
        connections: list[Connection],
        namespace: str,
        shutdown: bool,
        deployment_request_id: str,
    ) -> list[CustomResourceDeployment]:
        """Configures Custom Resources for Connections based on connection type

        Args:
            connections (list[Connection]): Connections to be configured
            namespace (str): Namespace to deploy the Connections to
            shutdown (bool): Flag to indicate if the Connection is to be shutdown
            deployment_request_id (str): ID of the DeploymentRequest (part of the request keys of the Custom
                Resources)
        Returns:
            list[CustomResourceDeployment]: Custom Resource Deployments for the Connections
        """
        cr_deployments: list[CustomResourceDeployment] = []
        for connection in connections:

            # Configure the Connection based on the connection type
            if connection.type == connection.TYPE_MQTT:
                self.mqtt_connection.setup(
                    connection=connection,
                    ros_middleware_implementation=self.ros_middleware_implementation,
                    zenoh_router_port=self.zenoh_router_port,
                    application_registry_interface=self.application_registry_interface,
                )
                cr_deployments.append(
                    self.mqtt_connection.generate_custom_resource(
                        shutdown=shutdown,
                        deployment_request_id=deployment_request_id,
                        namespace=namespace,
                    )
                )

            else:
                # Further connection types to be implemented
                pass

        return cr_deployments

    def temporary_event_loop(self, coroutine) -> any:
        """Creates temporary event loop to run a function implemented with async/await inside event loop of ROS2

        Args:
            coroutine (Coroutine): Async function call to be executed inside this temporary event loop
        Returns:
            any: Result of the async function
        """
        try:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            result = loop.run_until_complete(coroutine)
        finally:
            loop.close()
            asyncio.set_event_loop(None)
        return result


def main():
    """Runs the Application Manager node"""

    rclpy.init()
    rclpy.spin(ApplicationManagerNode())
    rclpy.shutdown()


if __name__ == "__main__":
    main()
