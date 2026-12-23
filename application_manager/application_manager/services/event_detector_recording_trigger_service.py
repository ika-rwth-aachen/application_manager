# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

from typing import Optional, TYPE_CHECKING

import rclpy
from application_manager.application_registry_interface import ApplicationRegistryInterface
from application_manager.applications.application import BaseApplication
from application_manager.deployment_models import HelmRelease
from application_manager.kubernetes_api import NodeIdentifier
from application_manager.utils import build_openadservice_values, build_ros_config_literal_string

if TYPE_CHECKING:
    from application_manager.application_manager import ApplicationManagerNode


class EventDetectorRecordingTriggerService(BaseApplication):
    """Event Detector Recording Trigger service: Event Detector whose rules trigger bag recordings on target clients

    The service is agnostic of the concrete rules, these are configured entirely by the caller.
    """

    def __init__(self) -> None:
        """Constructor"""
        super().__init__()

        self.app_type = "TYPE_EVENT_DETECTOR_RECORDING_TRIGGER"
        self.default_chart = (
            "oci://ghcr.io/ika-rwth-aachen/event_detector_recording_trigger/helm/event-detector-recording-trigger"
        )

    def load_parameters(self, application_manager_node: "ApplicationManagerNode") -> None:
        """Declares and loads parameters used for the application

        Args:
            application_manager_node (ApplicationManagerNode): ROS node instance of the Application Manager
        """
        self.use_sim_time = application_manager_node.declare_and_load_parameter(
            "services.event_detector_recording_trigger.use_sim_time",
            rclpy.Parameter.Type.BOOL,
            "ED-RT: Whether to use simulation time, e.g., when playing bagfiles",
            False,
        )
        self.buffer_default_time = application_manager_node.declare_and_load_parameter(
            "services.event_detector_recording_trigger.buffer.default_time",
            rclpy.Parameter.Type.DOUBLE,
            "ED-RT: Buffer duration to keep the latest data for evaluation [s]",
            2.0,
        )
        self.buffer_default_queue_size = application_manager_node.declare_and_load_parameter(
            "services.event_detector_recording_trigger.buffer.default_queue_size",
            rclpy.Parameter.Type.INTEGER,
            "ED-RT: Default subscriber queue size",
            10,
        )
        self.buffer_use_msg_stamp = application_manager_node.declare_and_load_parameter(
            "services.event_detector_recording_trigger.buffer.use_msg_stamp",
            rclpy.Parameter.Type.BOOL,
            "ED-RT: Whether to use the message stamp for sorting, if present",
            True,
        )
        self.analysis_default_period = application_manager_node.declare_and_load_parameter(
            "services.event_detector_recording_trigger.analysis.default_period",
            rclpy.Parameter.Type.DOUBLE,
            "ED-RT: Default evaluation interval of the rules [s]",
            0.1,
        )

    def setup(
        self,
        ros_middleware_implementation: str,
        zenoh_router_port: int,
        application_registry_interface: Optional[ApplicationRegistryInterface] = None,
        image_pull_secret: Optional[str] = None,
    ) -> None:
        """Sets up the Event Detector Recording Trigger service

        Args:
            ros_middleware_implementation (str): ROS Middleware Implementation to be used by the application
            zenoh_router_port (int): Port of the Zenoh routers of the nodes, used with RMW Zenoh.
            application_registry_interface (ApplicationRegistryInterface, optional): Application registry
                interface content. Defaults to an empty registry if None.
            image_pull_secret (str, optional): Name of the Kubernetes secret used for pulling container
                images from the application registry. Defaults to None.
        """
        super().setup(application_registry_interface, image_pull_secret)
        self.rmw_implementation = ros_middleware_implementation
        self.zenoh_router_port = zenoh_router_port

        self.chart_ref, self.chart_version = self.application_registry_interface.get_chart_and_version(
            self.default_chart, self.app_type
        )
        self.container_image, self.image_pull_policy = self.application_registry_interface.get_container_image_and_pull_policy(
            self.app_type
        )

    @staticmethod
    def build_client_params(client_name: str, data_type: str, topics: list[str]) -> dict:
        """Builds the client parameters of the Event Detector for a client subscribing to topics of one data type

        Args:
            client_name (str): Name of the client
            data_type (str): Data type to subscribe, e.g. "perception_msgs__ObjectList"
            topics (list[str]): Topics of the data type to subscribe
        Returns:
            dict: Client parameters by client name, to be passed as 'client_params' (merge dicts for multiple clients)
        """
        return {client_name: {"data_types": [data_type], "data_type_params": {data_type: {"topics": list(topics)}}}}

    @staticmethod
    def build_rule_params(rule_name: str, parameters: dict, enabled: bool = True) -> dict:
        """Builds the rule parameters of the Event Detector for a single rule

        Args:
            rule_name (str): Fully qualified name of the rule, e.g. "event_detector_recording_trigger_plugin::SomeRule"
            parameters (dict): Rule-specific parameters
            enabled (bool): Whether the rule is enabled. Defaults to True.
        Returns:
            dict: Rule parameters by rule name, to be passed as 'rule_params' (merge dicts for multiple rules)
        """
        return {rule_name: {"enabled": enabled, "parameters": parameters}}

    @staticmethod
    def build_bag_recording_rule_params(
        target_client_name: str, start_recording_topic: str, stop_recording_topic: str, target_topics: list[str]
    ) -> dict:
        """Builds the rule parameters consumed by the BagRecordingTriggerRule base class

        All rules triggering a bag recording on a target client inherit from this base class.

        Args:
            target_client_name (str): Name of the target client of the Event Detector with bag recording plugin
            start_recording_topic (str): Topic to trigger the start of a bag recording on the target client
            stop_recording_topic (str): Topic to trigger the stop of a bag recording on the target client
            target_topics (list[str]): Topics to be recorded on the target client
        Returns:
            dict: Rule parameters to be merged into the 'parameters' of a rule
        """
        return {
            "target_clients": [target_client_name],
            "start_topics": {target_client_name: start_recording_topic},
            "stop_topics": {target_client_name: stop_recording_topic},
            "target_topics": {target_client_name: list(target_topics)},
        }

    def generate_helm_values(
        self,
        k8s_node_identifier: NodeIdentifier,
        client_params: dict,
        rule_params: dict,
        ros_node_name: str,
        ros_namespace: Optional[str] = None,
    ) -> dict:
        """Generates the configuration of Helm Values for the Event Detector with Recording Trigger Plugin

        Args:
            k8s_node_identifier (NodeIdentifier): Identifier for the Kubernetes node
            client_params (dict): Client parameters by client name, see build_client_params()
            rule_params (dict): Rule parameters by rule name, see build_rule_params()
            ros_node_name (str): Name of the ROS node to be launched
            ros_namespace (Optional[str]): Namespace of the ROS node
        Returns:
            dict: Configuration of Helm Values for the Event Detector Recording Trigger service
        """
        k8s_resources_name = f"event-detector-recording-trigger-{k8s_node_identifier.resolved_value}"

        # ROS parameter dictionary
        ros_parameters = {
            "use_sim_time": self.use_sim_time,
            "startup_state": 3,
            "buffer": {
                "default_time": self.buffer_default_time,
                "default_queue_size": self.buffer_default_queue_size,
                "use_msg_stamp": self.buffer_use_msg_stamp,
            },
            "analysis": {
                "default_period": self.analysis_default_period,
            },
            "clients": list(client_params.keys()),
            "client_params": client_params,
            "rules": list(rule_params.keys()),
            "rule_params": rule_params,
        }

        return build_openadservice_values(
            name=k8s_resources_name,
            labels={"tag": self.label_tag},
            rmw_implementation=self.rmw_implementation,
            zenoh_router_node_id=k8s_node_identifier.resolved_value,
            zenoh_router_port=self.zenoh_router_port,
            env={
                "NAME": ros_node_name,
                "NAMESPACE": ros_namespace or None,
                "STARTUP_STATE": 3,
            },
            **k8s_node_identifier.get_placement(),
            image=self.container_image,
            image_pull_policy=self.image_pull_policy,
            image_pull_secret=self.image_pull_secret,
            ros_param_file_data=build_ros_config_literal_string(ros_node_name, ros_namespace, ros_parameters),
        )

    def generate_helm_release(
        self,
        k8s_node_identifier: NodeIdentifier,
        namespace: str,
        client_params: dict,
        rule_params: dict,
        release_name: Optional[str] = None,
        application_manager_helm_release_tag: Optional[str] = None,
        ros_node_name: Optional[str] = "event_detector_recording_trigger_plugin",
        ros_namespace: Optional[str] = "analysis",
    ) -> HelmRelease:
        """Generates the Helm release configuration for the Event Detector Recording Trigger service.

        The service is agnostic of the concrete rules, these are configured entirely by the caller.

        Args:
            k8s_node_identifier (NodeIdentifier): Identifier for the Kubernetes node
            namespace (str): Kubernetes namespace to deploy the Helm release to
            client_params (dict): Client parameters by client name, see build_client_params()
            rule_params (dict): Rule parameters by rule name, see build_rule_params()
            release_name (Optional[str]): Name for the Helm release
            application_manager_helm_release_tag (Optional[str]): Tag for the Helm release
            ros_node_name (Optional[str]): Name of the ROS node to be launched.
            ros_namespace (Optional[str]): Namespace of the ROS node.
        Returns:
            HelmRelease: Helm release for the Event Detector Recording Trigger service
        """
        if release_name is None:
            release_name = f"event-detector-recording-trigger-{k8s_node_identifier.resolved_value}"
        if application_manager_helm_release_tag:
            release_name = f"{application_manager_helm_release_tag}-{release_name}"

        helm_values = self.generate_helm_values(
            k8s_node_identifier=k8s_node_identifier,
            client_params=client_params,
            rule_params=rule_params,
            ros_node_name=ros_node_name,
            ros_namespace=ros_namespace,
        )
        return HelmRelease(
            chart_ref=self.chart_ref,
            chart_version=self.chart_version,
            config_dict=helm_values,
            namespace=namespace,
            release_name=release_name,
        )
