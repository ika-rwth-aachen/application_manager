# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

from typing import Optional, TYPE_CHECKING

import rclpy
from application_manager.application_registry_interface import ApplicationRegistryInterface
from application_manager.applications.application import BaseApplication
from application_manager.deployment_models import HelmRelease
from application_manager.kubernetes_api import NodeIdentifier
from application_manager.services.event_detector_database_service import EventDetectorDatabaseService
from application_manager_interfaces.msg import Application

if TYPE_CHECKING:
    from application_manager.application_manager import ApplicationManagerNode


class PosePointCloudDBRecordingApp(BaseApplication):
    """Pose Point Cloud Database Recording application: records poses and point clouds into a database

    The Event Detector Database service is deployed with the rule 'RecordAllRule' on the node of the application
    ('header.node_id') and records the topics of the application, e.g., for collective learning.
    """

    def __init__(
        self,
        event_detector_database_service: EventDetectorDatabaseService,
    ):
        """Constructor

        Args:
            event_detector_database_service (EventDetectorDatabaseService): Shared Event Detector Database
                service instance
        """
        super().__init__()

        self.app_type = "TYPE_POSE_POINT_CLOUD_DB_RECORDING"
        self.event_detector_database_service = event_detector_database_service

    def load_parameters(self, application_manager_node: "ApplicationManagerNode", k8s_node_label_key: str = "") -> None:
        """Declares and loads parameters used for the application

        Args:
            application_manager_node (ApplicationManagerNode): ROS node instance of the Application Manager
            k8s_node_label_key (str): Default of the node label key of the application (global parameter
                'k8s_node_label_key' of the Application Manager). If empty, the default is 'node_id'.
        """
        self.k8s_node_label_key = application_manager_node.declare_and_load_parameter(
            "applications.pose_point_cloud_db_recording.k8s_node_label_key",
            rclpy.Parameter.Type.STRING,
            "Key of the Kubernetes node label used to identify nodes in the cluster.",
            k8s_node_label_key or "node_id",
        )

    def setup(
        self,
        ros_middleware_implementation: str,
        zenoh_router_port: int,
        application_registry_interface: Optional[ApplicationRegistryInterface] = None,
        image_pull_secret: Optional[str] = None,
    ) -> None:
        """Sets up the Pose Point Cloud Database Recording application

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

        self.event_detector_database_service.setup(
            ros_middleware_implementation=self.rmw_implementation,
            zenoh_router_port=self.zenoh_router_port,
            application_registry_interface=self.application_registry_interface,
            image_pull_secret=self.image_pull_secret,
        )

    def generate_helm_release_ed_database_recording(
        self, am_interfaces_app: Application, namespace: str, application_manager_helm_release_tag: Optional[str] = None
    ) -> HelmRelease:
        """Generates the Helm release configuration for the Event Detector Database Recording Plugin

        Args:
            am_interfaces_app (Application): Application Manager interfaces application instance
            namespace (str): Namespace in which the Helm release should be deployed
            application_manager_helm_release_tag (Optional[str]): Tag of the Application Manager Helm release.
                If None, no dependency on the Application Manager Helm release is created.
        Returns:
            HelmRelease: Helm release to be deployed
        """
        k8s_node_indentifier = NodeIdentifier(
            node_name="", node_label_key=self.k8s_node_label_key, node_label_value=am_interfaces_app.header.node_id
        )
        release_name = f"pose-point-cloud-ed-db-recording-{k8s_node_indentifier.resolved_value}"

        return self.event_detector_database_service.generate_helm_release_recordall_rule(
            k8s_node_identifier=k8s_node_indentifier,
            topics_to_record=am_interfaces_app.pose_point_cloud_db_recording_app.topics,
            namespace=namespace,
            release_name=release_name,
            application_manager_helm_release_tag=application_manager_helm_release_tag,
        )
