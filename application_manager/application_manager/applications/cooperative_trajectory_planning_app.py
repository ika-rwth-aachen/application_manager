# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

from typing import Optional, TYPE_CHECKING

import rclpy
from application_manager.application_registry_interface import ApplicationRegistryInterface
from application_manager.applications.application import BaseApplication
from application_manager.deployment_models import CustomResourceDeployment
from application_manager.services.cooperative_trajectory_planner_service import CooperativeTrajectoryPlannerService
from application_manager.services.point_cloud_object_detection_service import PointCloudObjectDetectionService
from application_manager_interfaces.msg import Application

if TYPE_CHECKING:
    from application_manager.application_manager import ApplicationManagerNode


class CooperativeTrajectoryPlanningApp(BaseApplication):
    """Cooperative Trajectory Planning application: plans the trajectories of the requesters at a location

    The trajectories are planned based on the EgoData and routes of the requesters, considering the objects detected in
    the point clouds of the stationary sensors at the location.
    """

    def __init__(
        self,
        point_cloud_object_detection_service: PointCloudObjectDetectionService,
        cooperative_trajectory_planner_service: CooperativeTrajectoryPlannerService,
    ) -> None:
        """Constructor

        Args:
            point_cloud_object_detection_service (PointCloudObjectDetectionService): Shared Point Cloud Object
                Detection service instance
            cooperative_trajectory_planner_service (CooperativeTrajectoryPlannerService): Shared Cooperative
                Trajectory Planner service instance
        """
        super().__init__()

        self.app_type = "TYPE_COOPERATIVE_TRAJECTORY_PLANNING"

        # ITS services the application is composed of
        self.point_cloud_object_detection_service = point_cloud_object_detection_service
        self.cooperative_trajectory_planner_service = cooperative_trajectory_planner_service

    def load_parameters(self, application_manager_node: "ApplicationManagerNode", k8s_node_label_key: str = "") -> None:
        """Declares and loads parameters used for the application

        Args:
            application_manager_node (ApplicationManagerNode): ROS node instance of the Application Manager
            k8s_node_label_key (str): Default of the node label key of the application (global parameter
                'k8s_node_label_key' of the Application Manager). If empty, the default is 'node_id'.
        """
        self.k8s_node_label_key = application_manager_node.declare_and_load_parameter(
            "applications.cooperative_trajectory_planning.k8s_node_label_key",
            rclpy.Parameter.Type.STRING,
            "Key of the Kubernetes node label used to identify nodes in the cluster.",
            k8s_node_label_key or "node_id",
        )

    def setup(
        self,
        ctp_app: Application,
        ros_middleware_implementation: str,
        zenoh_router_port: int,
        application_registry_interface: Optional[ApplicationRegistryInterface] = None,
        image_pull_secret: Optional[str] = None,
    ) -> None:
        """Initializes the Cooperative Trajectory Planning application

        Args:
            ctp_app (Application): Application from application_manager_interfaces
            ros_middleware_implementation (str): RMW implementation to be used for the ROS 2 nodes of the application
            zenoh_router_port (int): Port of the Zenoh routers of the nodes, used with RMW Zenoh.
            application_registry_interface (ApplicationRegistryInterface, optional): Application registry
                interface content. Defaults to an empty registry if None
            image_pull_secret (str, optional): Name of the Kubernetes secret used for pulling container
                images from the application registry. Defaults to None.
        """
        super().setup(application_registry_interface, image_pull_secret)
        self.app = ctp_app
        self.rmw_implementation = ros_middleware_implementation
        self.zenoh_router_port = zenoh_router_port

        for service in (self.point_cloud_object_detection_service, self.cooperative_trajectory_planner_service):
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
        """Generates the Custom Resources of the services of the Cooperative Trajectory Planning application

        They are applied as JSON merge patch, so that the requests of other requesters and DeploymentRequests are
        kept. In case of shutdown, only the requests are withdrawn.

        Args:
            shutdown (bool): Whether to withdraw the requests instead of requesting the application
            deployment_request_id (str): ID of the DeploymentRequest (part of the request keys)
            namespace (str): Namespace where the Cooperative Trajectory Planning is to be deployed to
        Returns:
            list[CustomResourceDeployment]: Custom Resources for the Cooperative Trajectory Planning application
        """
        ctp_app = self.app.cooperative_trajectory_planning_app
        custom_resources: list[CustomResourceDeployment] = []

        # Point Cloud Object Detection services of the stationary sensors at the location (one per client publishing
        # pointclouds), requested by the requesters
        topics_objectlist_location = []
        for pointcloud_topic in ctp_app.location_pointcloud_topics:
            topic_objectlist, custom_resource_od = self.point_cloud_object_detection_service.generate_custom_resource(
                k8s_node_label_key=self.k8s_node_label_key,
                node_id=self.app.header.node_id,
                point_cloud_topic=pointcloud_topic,
                requester_ids=ctp_app.requester_ids,
                deployment_request_id=deployment_request_id,
                shutdown=shutdown,
                namespace=namespace,
            )
            topics_objectlist_location.append(topic_objectlist)
            custom_resources.append(custom_resource_od)

        # Cooperative Trajectory Planner service planning the trajectories of the requesters
        custom_resources.append(
            self.cooperative_trajectory_planner_service.generate_custom_resource(
                k8s_node_label_key=self.k8s_node_label_key,
                node_id=self.app.header.node_id,
                location_id=ctp_app.location_id,
                requester_ids=ctp_app.requester_ids,
                deployment_request_id=deployment_request_id,
                shutdown=shutdown,
                namespace=namespace,
                topics_ego_data=[topic.topic_name for topic in ctp_app.input_ego_data_topics],
                topics_route=[topic.topic_name for topic in ctp_app.input_route_topics],
                topics_trajectory=[topic.topic_name for topic in ctp_app.output_trajectory_topics],
                topics_objectlist_location=topics_objectlist_location,
            )
        )

        return custom_resources
