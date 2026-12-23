# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

from typing import Optional, TYPE_CHECKING

import rclpy
from application_manager.application_registry_interface import ApplicationRegistryInterface
from application_manager.applications.application import BaseApplication
from application_manager.deployment_models import CustomResourceDeployment
from application_manager.services.object_fusion_service import ObjectFusionService
from application_manager.services.point_cloud_object_detection_service import PointCloudObjectDetectionService
from application_manager_interfaces.msg import Application

if TYPE_CHECKING:
    from application_manager.application_manager import ApplicationManagerNode


class CollectivePerceptionApp(BaseApplication):
    """Collective Perception application: detects objects in point clouds and fuses them with the requesters' EgoData

    Detects objects in the point clouds of the requesters and of the stationary sensors at a location and fuses the
    object lists with the EgoData of the requesters. Previously referred to as "object detection fusion application".
    """

    def __init__(
        self,
        point_cloud_object_detection_service: PointCloudObjectDetectionService,
        object_fusion_service: ObjectFusionService,
    ) -> None:
        """Constructor

        Args:
            point_cloud_object_detection_service (PointCloudObjectDetectionService): Shared Point Cloud Object
                Detection service instance
            object_fusion_service (ObjectFusionService): Shared Object Fusion service instance
        """
        super().__init__()

        self.app_type = "TYPE_COLLECTIVE_PERCEPTION"

        # ITS services the application is composed of
        self.point_cloud_object_detection_service = point_cloud_object_detection_service
        self.object_fusion_service = object_fusion_service

    def load_parameters(self, application_manager_node: "ApplicationManagerNode", k8s_node_label_key: str = "") -> None:
        """Declares and loads parameters used for the application

        Args:
            application_manager_node (ApplicationManagerNode): ROS node instance of the Application Manager
            k8s_node_label_key (str): Default of the node label key of the application (global parameter
                'k8s_node_label_key' of the Application Manager). If empty, the default is 'node_id'.
        """
        self.k8s_node_label_key = application_manager_node.declare_and_load_parameter(
            "applications.collective_perception.k8s_node_label_key",
            rclpy.Parameter.Type.STRING,
            "Key of the Kubernetes node label used to identify nodes in the cluster.",
            k8s_node_label_key or "node_id",
        )

    def setup(
        self,
        cp_app: Application,
        ros_middleware_implementation: str,
        zenoh_router_port: int,
        application_registry_interface: Optional[ApplicationRegistryInterface] = None,
        image_pull_secret: Optional[str] = None,
    ) -> None:
        """Sets up the Collective Perception application

        Args:
            cp_app (Application): Application from application_manager_interfaces
            ros_middleware_implementation (str): ROS Middleware Implementation to be used by the application
            zenoh_router_port (int): Port of the Zenoh routers of the nodes, used with RMW Zenoh.
            application_registry_interface (ApplicationRegistryInterface, optional): Application registry
                interface content. Defaults to an empty registry if None
            image_pull_secret (str, optional): Name of the Kubernetes secret used for pulling container
                images from the application registry. Defaults to None.
        """
        super().setup(application_registry_interface, image_pull_secret)
        self.app = cp_app
        self.rmw_implementation = ros_middleware_implementation
        self.zenoh_router_port = zenoh_router_port

        for service in (self.point_cloud_object_detection_service, self.object_fusion_service):
            service.setup(
                ros_middleware_implementation=self.rmw_implementation,
                zenoh_router_port=self.zenoh_router_port,
                application_registry_interface=self.application_registry_interface,
                image_pull_secret=self.image_pull_secret,
            )

    def generate_custom_resources(
        self,
        shutdown: bool,
        deployment_request_id: str,
        namespace: str = "default",
    ) -> list[CustomResourceDeployment]:
        """Generates the Custom Resources of the services of the Collective Perception application

        They are applied as JSON merge patch, so that the requests of other requesters and DeploymentRequests are
        kept. In case of shutdown, only the requests are withdrawn.

        Args:
            shutdown (bool): Whether to withdraw the requests instead of requesting the application
            deployment_request_id (str): ID of the DeploymentRequest (part of the request keys)
            namespace (str): Namespace where the Collective Perception application is to be deployed to
        Returns:
            list[CustomResourceDeployment]: Custom Resources for the Collective Perception application
        """
        cp_app = self.app.collective_perception_app
        custom_resources: list[CustomResourceDeployment] = []

        # Point Cloud Object Detection services (one per client publishing pointclouds), both for the requesters
        # and for the stationary sensors at the location
        pcod_service = self.point_cloud_object_detection_service
        topics_objectlist = {"requesters": [], "location": []}
        for inputs, pointcloud_topics in (
            ("requesters", cp_app.pointcloud_topics),
            ("location", cp_app.location_pointcloud_topics),
        ):
            for pointcloud_topic in pointcloud_topics:
                topic_objectlist, custom_resource_od = pcod_service.generate_custom_resource(
                    k8s_node_label_key=self.k8s_node_label_key,
                    node_id=self.app.header.node_id,
                    point_cloud_topic=pointcloud_topic,
                    requester_ids=cp_app.requester_ids,
                    deployment_request_id=deployment_request_id,
                    shutdown=shutdown,
                    namespace=namespace,
                )
                topics_objectlist[inputs].append(topic_objectlist)
                custom_resources.append(custom_resource_od)

        # Object Fusion service fusing the object lists and the EgoData of the requesters
        _, custom_resource_of = self.object_fusion_service.generate_custom_resource(
            k8s_node_label_key=self.k8s_node_label_key,
            node_id=self.app.header.node_id,
            location_id=cp_app.location_id,
            requester_ids=cp_app.requester_ids,
            deployment_request_id=deployment_request_id,
            shutdown=shutdown,
            namespace=namespace,
            topics_ego_data_requesters=[ego_data.topic_name for ego_data in cp_app.ego_data_topics],
            topics_objectlist_requesters=topics_objectlist["requesters"],
            topics_objectlist_location=topics_objectlist["location"],
        )
        custom_resources.append(custom_resource_of)

        return custom_resources
