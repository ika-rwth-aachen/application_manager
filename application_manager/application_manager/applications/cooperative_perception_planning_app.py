# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

from typing import Optional, TYPE_CHECKING

import rclpy
from application_manager.application_registry_interface import ApplicationRegistryInterface
from application_manager.applications.application import BaseApplication
from application_manager.deployment_models import CustomResourceDeployment
from application_manager.services.cooperative_trajectory_planner_service import CooperativeTrajectoryPlannerService
from application_manager.services.object_fusion_service import ObjectFusionService
from application_manager_interfaces.msg import Application

if TYPE_CHECKING:
    from application_manager.application_manager import ApplicationManagerNode


class CooperativePerceptionPlanningApp(BaseApplication):
    """Cooperative Perception and Planning application: fuses object lists and plans the requesters' trajectories

    Fuses the object lists of the stationary sensors at a location with the CAMs and CPMs of the requesters (Object
    Fusion) and plans the trajectories of the requesters based on their CAMs, their routes, and the fused object list
    (Cooperative Trajectory Planner). One instance runs per location; all its ITS services run on the node of the
    application ('header.node_id', e.g., the edge server of the location).

    The ITS services are shared: the Object Fusion and the Cooperative Trajectory Planner of a location on a node are
    the same Custom Resources as those of the Collective Perception and the Cooperative Trajectory Planning
    application. The requests of all applications are kept side by side, but the location inputs ('locationInputs')
    are set by every request: if applications with different location inputs request the same Custom Resource, the
    last request determines them. Only the routes and trajectories of the requesters need Connections; their CAMs and
    CPMs are expected to reach the node independently of the application (e.g., via an always-on Connection), as the
    requests are based on them.
    """

    def __init__(
        self,
        object_fusion_service: ObjectFusionService,
        cooperative_trajectory_planner_service: CooperativeTrajectoryPlannerService,
    ) -> None:
        """Constructor

        Args:
            object_fusion_service (ObjectFusionService): Shared Object Fusion service instance
            cooperative_trajectory_planner_service (CooperativeTrajectoryPlannerService): Shared Cooperative
                Trajectory Planner service instance
        """
        super().__init__()

        self.app_type = "TYPE_COOPERATIVE_PERCEPTION_PLANNING"

        # ITS services the application is composed of
        self.object_fusion_service = object_fusion_service
        self.cooperative_trajectory_planner_service = cooperative_trajectory_planner_service

    def load_parameters(self, application_manager_node: "ApplicationManagerNode", k8s_node_label_key: str = "") -> None:
        """Declares and loads parameters used for the application

        Args:
            application_manager_node (ApplicationManagerNode): ROS node instance of the Application Manager
            k8s_node_label_key (str): Default of the node label key of the application (global parameter
                'k8s_node_label_key' of the Application Manager). If empty, the default is 'node_id'.
        """
        self.k8s_node_label_key = application_manager_node.declare_and_load_parameter(
            "applications.cooperative_perception_planning.k8s_node_label_key",
            rclpy.Parameter.Type.STRING,
            "Key of the Kubernetes node label used to identify nodes in the cluster.",
            k8s_node_label_key or "node_id",
        )

    def setup(
        self,
        cpp_app: Application,
        ros_middleware_implementation: str,
        zenoh_router_port: int,
        application_registry_interface: Optional[ApplicationRegistryInterface] = None,
        image_pull_secret: Optional[str] = None,
    ) -> None:
        """Sets up the Cooperative Perception and Planning application

        Args:
            cpp_app (Application): Application from application_manager_interfaces
            ros_middleware_implementation (str): RMW implementation to be used for the ROS 2 nodes of the application
            zenoh_router_port (int): Port of the Zenoh routers of the nodes, used with RMW Zenoh.
            application_registry_interface (ApplicationRegistryInterface, optional): Application registry
                interface content. Defaults to an empty registry if None
            image_pull_secret (str, optional): Name of the Kubernetes secret used for pulling container
                images from the application registry. Defaults to None.
        """
        super().setup(application_registry_interface, image_pull_secret)
        self.app = cpp_app
        self.rmw_implementation = ros_middleware_implementation
        self.zenoh_router_port = zenoh_router_port

        for service in (self.object_fusion_service, self.cooperative_trajectory_planner_service):
            service.setup(
                ros_middleware_implementation=self.rmw_implementation,
                zenoh_router_port=self.zenoh_router_port,
                application_registry_interface=self.application_registry_interface,
                image_pull_secret=self.image_pull_secret,
            )

    def validate(self) -> None:
        """Checks the application of a DeploymentRequest which requests the application

        Raises:
            ValueError: If the node, the location, or the requesters are missing, or if the number of CAM, CPM, route,
                or trajectory topics differs from the number of requesters (they are mapped to the requesters by index)
        """
        cpp_app = self.app.cooperative_perception_planning_app
        if not self.app.header.node_id:
            raise ValueError("Cooperative Perception and Planning application without node ('header.node_id')")
        if not cpp_app.location_id:
            raise ValueError("Cooperative Perception and Planning application without location ('location_id')")
        if not cpp_app.requester_ids:
            raise ValueError("Cooperative Perception and Planning application without requesters ('requester_ids')")
        for field_name in (
            "input_cam_topics",
            "input_cpm_topics",
            "input_route_topics",
            "output_trajectory_topics",
        ):
            topics = getattr(cpp_app, field_name)
            if len(topics) != len(cpp_app.requester_ids):
                raise ValueError(
                    f"Cooperative Perception and Planning application at location '{cpp_app.location_id}': "
                    f"{len(topics)} topics in '{field_name}', but {len(cpp_app.requester_ids)} requesters (topics are "
                    "mapped to the requesters by index)"
                )

    def generate_custom_resources(
        self,
        shutdown: bool,
        deployment_request_id: str,
        namespace: str = "default",
    ) -> list[CustomResourceDeployment]:
        """Generates the Custom Resources of the services of the Cooperative Perception and Planning application

        They are applied as JSON merge patch, so that the requests of other requesters and DeploymentRequests are
        kept. In case of shutdown, only the requests are withdrawn.

        Args:
            shutdown (bool): Whether to withdraw the requests instead of requesting the application
            deployment_request_id (str): ID of the DeploymentRequest (part of the request keys)
            namespace (str): Namespace where the Cooperative Perception and Planning application is to be deployed to
        Returns:
            list[CustomResourceDeployment]: Custom Resources for the Cooperative Perception and Planning application
        Raises:
            ValueError: If the application is incomplete (see 'validate'); only checked when requesting the application
        """
        cpp_app = self.app.cooperative_perception_planning_app
        if not shutdown:
            self.validate()
        node_id = self.app.header.node_id
        requester_ids = list(cpp_app.requester_ids)
        custom_resources: list[CustomResourceDeployment] = []

        # Object Fusion service fusing the object lists of the stationary sensors at the location with the CAMs and CPMs
        # of the requesters
        topic_fused_objectlist, custom_resource_of = self.object_fusion_service.generate_custom_resource(
            k8s_node_label_key=self.k8s_node_label_key,
            node_id=node_id,
            location_id=cpp_app.location_id,
            requester_ids=requester_ids,
            deployment_request_id=deployment_request_id,
            shutdown=shutdown,
            namespace=namespace,
            topics_cam_requesters=[topic.topic_name for topic in cpp_app.input_cam_topics],
            topics_cpm_requesters=[topic.topic_name for topic in cpp_app.input_cpm_topics],
            topics_objectlist_location=[topic.topic_name for topic in cpp_app.location_object_list_topics],
        )
        custom_resources.append(custom_resource_of)

        # Cooperative Trajectory Planner service planning the trajectories of the requesters based on their CAMs and
        # routes and on the fused object list
        custom_resources.append(
            self.cooperative_trajectory_planner_service.generate_custom_resource(
                k8s_node_label_key=self.k8s_node_label_key,
                node_id=node_id,
                location_id=cpp_app.location_id,
                requester_ids=requester_ids,
                deployment_request_id=deployment_request_id,
                shutdown=shutdown,
                namespace=namespace,
                topics_cam=[topic.topic_name for topic in cpp_app.input_cam_topics],
                topics_route=[topic.topic_name for topic in cpp_app.input_route_topics],
                topics_trajectory=[topic.topic_name for topic in cpp_app.output_trajectory_topics],
                topics_objectlist_location=[topic_fused_objectlist],
            )
        )

        return custom_resources
