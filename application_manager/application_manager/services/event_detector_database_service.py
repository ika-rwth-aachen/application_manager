# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

from typing import Optional, TYPE_CHECKING

import rclpy
from application_manager.application_registry_interface import ApplicationRegistryInterface
from application_manager.applications.application import BaseApplication
from application_manager.deployment_models import HelmRelease
from application_manager.kubernetes_api import NodeIdentifier
from application_manager.utils import build_openadservice_values, build_ros_config_literal_string
from application_manager_interfaces.msg import Topic

if TYPE_CHECKING:
    from application_manager.application_manager import ApplicationManagerNode


class EventDetectorDatabaseService(BaseApplication):
    """Event Detector Database service: records topics into a MongoDB database (Event Detector rule 'RecordAllRule')"""

    def __init__(self) -> None:
        """Constructor"""
        super().__init__()

        self.app_type = "TYPE_EVENT_DETECTOR_DATABASE"
        self.default_chart = "oci://ghcr.io/ika-rwth-aachen/event_detector_db_recording/helm/event-detector-db-recording"

    def load_parameters(self, application_manager_node: "ApplicationManagerNode") -> None:
        """Declares and loads parameters used for the application

        Args:
            application_manager_node (ApplicationManagerNode): ROS node instance of the Application Manager
        """
        self.use_sim_time = application_manager_node.declare_and_load_parameter(
            "services.event_detector_database.use_sim_time",
            rclpy.Parameter.Type.BOOL,
            "ED-DB: Whether to use simulation time, e.g., when playing bagfiles",
            False,
        )
        self.large_data_volume_host_path = application_manager_node.declare_and_load_parameter(
            "services.event_detector_database.large_data_volume_host_path",
            rclpy.Parameter.Type.STRING,
            "ED-DB: Large data volume host path",
            "",
        )
        self.database_host = application_manager_node.declare_and_load_parameter(
            "services.event_detector_database.database.host",
            rclpy.Parameter.Type.STRING,
            "ED-DB: Hostname (or IP address) of the MongoDB instance",
            "db",
        )
        self.database_name = application_manager_node.declare_and_load_parameter(
            "services.event_detector_database.database.name",
            rclpy.Parameter.Type.STRING,
            "ED-DB: Name of the MongoDB database",
            "db",
        )
        self.database_port = application_manager_node.declare_and_load_parameter(
            "services.event_detector_database.database.port",
            rclpy.Parameter.Type.INTEGER,
            "ED-DB: Access port of the MongoDB instance",
            27017,
        )
        self.database_user = application_manager_node.declare_and_load_parameter(
            "services.event_detector_database.database.user",
            rclpy.Parameter.Type.STRING,
            "ED-DB: Username used to authenticate against the MongoDB instance",
            "",
        )
        self.database_pass = application_manager_node.declare_and_load_parameter(
            "services.event_detector_database.database.pass",
            rclpy.Parameter.Type.STRING,
            "ED-DB: Password used to authenticate against the MongoDB instance",
            "",
        )
        self.large_data_root = application_manager_node.declare_and_load_parameter(
            "services.event_detector_database.database.large_data_root",
            rclpy.Parameter.Type.STRING,
            "ED-DB: Directory for large data storage",
            "",
        )
        self.buffer_default_time = application_manager_node.declare_and_load_parameter(
            "services.event_detector_database.buffer.default_time",
            rclpy.Parameter.Type.DOUBLE,
            "ED-DB: Buffer duration, must be >= analysis.default_period [s]",
            60.0,
        )
        self.buffer_default_queue_size = application_manager_node.declare_and_load_parameter(
            "services.event_detector_database.buffer.default_queue_size",
            rclpy.Parameter.Type.INTEGER,
            "ED-DB: Default subscriber queue size",
            20,
        )
        self.buffer_use_msg_stamp = application_manager_node.declare_and_load_parameter(
            "services.event_detector_database.buffer.use_msg_stamp",
            rclpy.Parameter.Type.BOOL,
            "ED-DB: Whether to use the message stamp for sorting, if present",
            True,
        )
        self.analysis_default_period = application_manager_node.declare_and_load_parameter(
            "services.event_detector_database.analysis.default_period",
            rclpy.Parameter.Type.DOUBLE,
            "ED-DB: Analysis bucket period, one document per period [s]",
            60.0,
        )

    def setup(
        self,
        ros_middleware_implementation: str,
        zenoh_router_port: int,
        application_registry_interface: Optional[ApplicationRegistryInterface] = None,
        image_pull_secret: Optional[str] = None,
    ) -> None:
        """Sets up the Event Detector Database service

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

    def _generate_large_data_volumes(self) -> list[dict]:
        """Generates the volume of the large data host path (Helm value 'openadservice.volumes')

        Returns:
            list[dict]: Volume of the host path mounted at the large data root, empty if no host path is configured
        """
        if not self.large_data_volume_host_path:
            return []
        return [{"mountPath": self.large_data_root, "hostPath": self.large_data_volume_host_path}]

    def generate_helm_values_recordall_rule(
        self,
        k8s_node_identifier: NodeIdentifier,
        topics_to_record: list[Topic],
        ros_node_name: str,
        ros_namespace: Optional[str] = None,
        default_source_client_name: str = "client",
    ) -> dict:
        """Generates the configuration of Helm Values for the Event Detector Database service for the rule named "RecordAllRule".

        Args:
            k8s_node_identifier (NodeIdentifier): Identifier for the Kubernetes node
            topics_to_record (list[Topic]): List of topics to be recorded by the Event Detector Database service
            ros_node_name (str): Name of the ROS node to be launched
            ros_namespace (Optional[str]): Namespace of the ROS node
            default_source_client_name (str): Default name of the source client. Defaults to "client".
        Returns:
            dict: Configuration of Helm Values for the Event Detector Database service
        """
        k8s_resources_name = f"event-detector-db-recording-{k8s_node_identifier.resolved_value}"

        # Clients dict
        client_params_dict = {}
        data_types_to_record = []
        for topic in topics_to_record:
            source_client_name = topic.source_node_id or default_source_client_name
            if topic.type not in data_types_to_record:
                data_types_to_record.append(topic.type)
            if source_client_name not in client_params_dict:
                client_params_dict[source_client_name] = {"data_types": [], "data_type_params": {}}
            if topic.type not in client_params_dict[source_client_name]["data_types"]:
                client_params_dict[source_client_name]["data_types"].append(topic.type)
            if topic.type not in client_params_dict[source_client_name]["data_type_params"]:
                client_params_dict[source_client_name]["data_type_params"][topic.type] = {"topics": []}
            client_params_dict[source_client_name]["data_type_params"][topic.type]["topics"].append(topic.topic_name)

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
            "clients": list(client_params_dict.keys()),
            "client_params": client_params_dict,
            "rules": ["event_detector_db_recording_plugin::RecordAllRule"],
            "rule_params": {
                "event_detector_db_recording_plugin::RecordAllRule": {
                    "enabled": True,
                    "parameters": {
                        "database": {
                            "name": self.database_name,
                            "host": self.database_host,
                            "user": self.database_user,
                            "pass": self.database_pass,
                            "port": self.database_port,
                            "large_data_root": self.large_data_root,
                            "dry_run": False,
                        },
                        **{data_type: True for data_type in data_types_to_record},
                    },
                }
            },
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
            volumes=self._generate_large_data_volumes() or None,
        )

    def generate_helm_release_recordall_rule(
        self,
        k8s_node_identifier: NodeIdentifier,
        topics_to_record: list[Topic],
        namespace: str,
        release_name: Optional[str] = None,
        application_manager_helm_release_tag: Optional[str] = None,
        ros_node_name: str = "event_detector_db_recording_plugin",
        ros_namespace: Optional[str] = "analysis",
    ) -> HelmRelease:
        """Generates the Helm release configuration for the Event Detector Database service for the rule named "RecordAllRule".

        Args:
            k8s_node_identifier (NodeIdentifier): Identifier for the Kubernetes node
            topics_to_record (list[Topic]): List of topics to be recorded by the Event Detector Database service
            namespace (str): Kubernetes namespace to deploy the Helm release to
            release_name (Optional[str]): Name for the Helm release
            application_manager_helm_release_tag (Optional[str]): Tag for the Helm release
            ros_node_name (Optional[str]): Name of the ROS node to be launched.
            ros_namespace (Optional[str]): Namespace of the ROS node.
        Returns:
            HelmRelease: Helm release for the Event Detector Database service
        """
        if release_name is None:
            release_name = f"event-detector-db-recording-{k8s_node_identifier.resolved_value}"
        if application_manager_helm_release_tag:
            release_name = f"{application_manager_helm_release_tag}-{release_name}"
        helm_values = self.generate_helm_values_recordall_rule(
            k8s_node_identifier=k8s_node_identifier,
            topics_to_record=topics_to_record,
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
