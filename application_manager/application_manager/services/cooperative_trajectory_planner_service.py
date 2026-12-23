# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

from typing import Optional, TYPE_CHECKING

import rclpy
from application_manager.application_registry_interface import ApplicationRegistryInterface
from application_manager.applications.application import BaseApplication
from application_manager.deployment_models import CustomResourceDeployment
from application_manager.services.k8s_configmap_watcher_service import K8sConfigmapWatcherService
from application_manager.utils import (
    build_chart_entry,
    build_openadservice_values,
    build_requests,
    build_ros_config_literal_string,
    get_ros_param_configmap_name,
    multiple_replace,
)

if TYPE_CHECKING:
    from application_manager.application_manager import ApplicationManagerNode


class CooperativeTrajectoryPlannerService(BaseApplication):
    """Cooperative Trajectory Planner service: plans the trajectories of the requesters at a location

    The service is deployed as Custom Resource 'CooperativeTrajectoryPlanner' per location on a node, which is shared by
    its requesters. The operator deploys the Cooperative Trajectory Planner and a K8s ConfigMap Watcher, which
    reconfigures the running planner, as separate Helm releases.
    """

    def __init__(
        self,
        k8s_configmap_watcher_service: K8sConfigmapWatcherService,
    ) -> None:
        """Constructor

        Args:
            k8s_configmap_watcher_service (K8sConfigmapWatcherService): Shared K8s ConfigMap Watcher service
                instance, which reconfigures the running Cooperative Trajectory Planner
        """
        super().__init__()

        self.app_type = "TYPE_COOPERATIVE_TRAJECTORY_PLANNER"
        # no public default chart: the chart is specified in the application registry interface
        self.default_chart = None
        self.short_name = "coop-traj-planner"
        self.k8s_configmap_watcher_service = k8s_configmap_watcher_service

        # ROS parameters of the Cooperative Trajectory Planner (see 'load_parameters')
        self.use_sim_time = False
        self.planning_frame = ""

    def load_parameters(self, application_manager_node: "ApplicationManagerNode") -> None:
        """Declares and loads parameters used for the Cooperative Trajectory Planner service

        They apply to all Cooperative Trajectory Planners, independent of the application requesting them.

        Args:
            application_manager_node (ApplicationManagerNode): ROS node instance of the Application Manager
        """
        self.use_sim_time = application_manager_node.declare_and_load_parameter(
            "services.cooperative_trajectory_planner.use_sim_time",
            rclpy.Parameter.Type.BOOL,
            "Cooperative Trajectory Planner: Whether to use simulation time (/clock has to be published on the node of "
            "the planner, e.g., by a bag player)",
            self.use_sim_time,
        )
        self.planning_frame = application_manager_node.declare_and_load_parameter(
            "services.cooperative_trajectory_planner.planning_frame",
            rclpy.Parameter.Type.STRING,
            "Cooperative Trajectory Planner: Frame of all ego data and trajectories (the planner parameter "
            "'planning_frame'); empty to keep the default of the planner",
            self.planning_frame,
        ).strip()

    def setup(
        self,
        ros_middleware_implementation: str,
        zenoh_router_port: int,
        application_registry_interface: Optional[ApplicationRegistryInterface] = None,
        image_pull_secret: Optional[str] = None,
    ) -> None:
        """Sets up the Cooperative Trajectory Planner service (and the K8s ConfigMap Watcher service it uses)

        Args:
            ros_middleware_implementation (str): ROS Middleware Implementation to be used by the service
            zenoh_router_port (int): Port of the Zenoh routers of the nodes, used with RMW Zenoh.
            application_registry_interface (ApplicationRegistryInterface, optional): Application registry
                interface content. Defaults to an empty registry if None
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
        self.k8s_configmap_watcher_service.setup(
            ros_middleware_implementation=self.rmw_implementation,
            zenoh_router_port=self.zenoh_router_port,
            application_registry_interface=self.application_registry_interface,
            image_pull_secret=self.image_pull_secret,
        )

    def get_name(self, node_id: str, location_id: str) -> str:
        """Returns the name of the Cooperative Trajectory Planner Custom Resource (and of its Kubernetes resources).

        The Cooperative Trajectory Planner runs once per location on a node, so the name consists of the node ID and
        the location ID. It is kept short, since the operator derives the Helm release names from it (e.g.,
        '<name>-watcher'), which are limited to 53 characters.

        Args:
            node_id (str): ID of the node running the Cooperative Trajectory Planner
            location_id (str): ID of the location the Cooperative Trajectory Planner is deployed for
        Returns:
            str: Name of the Cooperative Trajectory Planner
        """
        return multiple_replace(f"{self.short_name}-{node_id}-{location_id}", {"_": "-", "/": "-"})

    def get_ros_node_name(self, node_id: str, location_id: str) -> str:
        """Returns the name of the ROS node of the Cooperative Trajectory Planner.

        Like the name of the Custom Resource, it only depends on the node and the location, so that it does not change
        with the application requesting the Cooperative Trajectory Planner.

        Args:
            node_id (str): ID of the node running the Cooperative Trajectory Planner
            location_id (str): ID of the location the Cooperative Trajectory Planner is deployed for
        Returns:
            str: Name of the ROS node of the Cooperative Trajectory Planner
        """
        return multiple_replace(f"{self.short_name}_{node_id}_{location_id}", {"-": "_", "/": "_"})

    def generate_spec(
        self,
        k8s_node_label_key: str,
        node_id: str,
        location_id: str,
        requester_ids: list[str],
        deployment_request_id: str,
        shutdown: bool,
        namespace: str,
        topics_ego_data: list[str],
        topics_route: list[str],
        topics_trajectory: list[str],
        topics_objectlist_location: list[str],
        topics_cam: Optional[list[str]] = None,
    ) -> dict:
        """Generates the spec of the Cooperative Trajectory Planner Custom Resource

        Args:
            k8s_node_label_key (str): Key of the Kubernetes node label used to identify the node
            node_id (str): ID of the node to run the Cooperative Trajectory Planner on (value of the Kubernetes node
                label)
            location_id (str): ID of the location the Cooperative Trajectory Planner is deployed for
            requester_ids (list[str]): IDs of the requesters
            deployment_request_id (str): ID of the DeploymentRequest (part of the request keys)
            shutdown (bool): Whether to withdraw the requests instead of requesting the Cooperative Trajectory Planner
            namespace (str): Kubernetes namespace of the Custom Resource
            topics_ego_data (list[str]): EgoData topics of the requesters (mapped to the requesters by index)
            topics_route (list[str]): Route topics of the requesters (mapped to the requesters by index)
            topics_trajectory (list[str]): Output trajectory topics for the requesters (mapped to the requesters by
                index)
            topics_objectlist_location (list[str]): Object list topics of the stationary sensors at the location
            topics_cam (list[str], optional): CAM topics of the requesters (mapped to the requesters by index), an
                alternative to the EgoData topics as ego input of the planner
        Returns:
            dict: Spec of the Cooperative Trajectory Planner Custom Resource
        """
        if shutdown:
            # Withdraw the requests of the requesters. The operator stops the Cooperative Trajectory Planner once no
            # request is left.
            return {"requests": build_requests(requester_ids, deployment_request_id, withdraw=True)}

        # Requests by request key, each with the topics of its requester (JSON merge patch: requests of other
        # requesters and DeploymentRequests are kept). The ego input of a requester is its EgoData topic, its CAM
        # topic, or both (the planner prefers the CAM). As before, requesters without a complete set of topics (ego
        # input, route, trajectory) get no request.
        topics_cam = topics_cam or []
        requests = {}
        for index, requester_id in enumerate(requester_ids):
            has_ego_input = index < len(topics_ego_data) or index < len(topics_cam)
            if not (has_ego_input and index < len(topics_route) and index < len(topics_trajectory)):
                continue
            request = {}
            for key, topics in (
                ("topicEgoData", topics_ego_data),
                ("topicCam", topics_cam),
                ("topicRoute", topics_route),
                ("topicTrajectory", topics_trajectory),
            ):
                if index < len(topics):
                    request[key] = topics[index]
            requests.update(build_requests([requester_id], deployment_request_id, request=request))

        # Generate config for the Cooperative Trajectory Planner and the K8s ConfigMap Watcher services. The operator
        # deploys each service as a separate Helm release of its chart.
        name = self.get_name(node_id, location_id)
        ros_node_name = self.get_ros_node_name(node_id, location_id)
        node_selector = {k8s_node_label_key: node_id}
        watcher = self.k8s_configmap_watcher_service
        return {
            "location": location_id,
            # Inputs of the stationary sensors at the location, used as long as at least one request exists
            "locationInputs": {
                "topicsObjectlist": topics_objectlist_location,
            },
            "requests": requests,
            # Charts of the services by type, which the operator installs
            "charts": {
                self.app_type: build_chart_entry(self.chart_ref, self.chart_version),
                watcher.app_type: build_chart_entry(watcher.chart_ref, watcher.chart_version),
            },
            # The vehicles ('vehicles', 'vehicle_topics') and the object list topics ('object_list_topics') in
            # 'openadservice.rosParamFileData' are set by the operator based on the requests and the location inputs
            "cooperativeTrajectoryPlanner": build_openadservice_values(
                name=name,
                labels={"tag": self.label_tag},
                rmw_implementation=self.rmw_implementation,
                zenoh_router_node_id=node_id,
                zenoh_router_port=self.zenoh_router_port,
                # the launch argument 'use_sim_time' applies to all nodes of the launch file
                env={"NAME": ros_node_name, "USE_SIM_TIME": self.use_sim_time},
                node_selector=node_selector,
                image=self.container_image,
                image_pull_policy=self.image_pull_policy,
                ros_param_file_data=build_ros_config_literal_string(
                    ros_node_name=ros_node_name,
                    ros_namespace="",
                    ros_parameters={
                        **({"use_sim_time": True} if self.use_sim_time else {}),
                        **({"planning_frame": self.planning_frame} if self.planning_frame else {}),
                        "planning_timer_period_s": 0.5,
                        "trajectory_sample_count": 50,
                    },
                ),
            ),
            "k8sConfigmapWatcher": watcher.generate_helm_values(
                k8s_resource_name=f"{name}-watcher",
                ros_node_name=f"{ros_node_name}_watcher",
                node_selector=node_selector,
                node_id=node_id,
                namespace=namespace,
                configmap_name=get_ros_param_configmap_name(name),
                target_ros_node=ros_node_name,
            ),
        }

    def generate_custom_resource(
        self,
        k8s_node_label_key: str,
        node_id: str,
        location_id: str,
        requester_ids: list[str],
        deployment_request_id: str,
        shutdown: bool,
        namespace: str,
        topics_ego_data: Optional[list[str]] = None,
        topics_route: Optional[list[str]] = None,
        topics_trajectory: Optional[list[str]] = None,
        topics_objectlist_location: Optional[list[str]] = None,
        topics_cam: Optional[list[str]] = None,
    ) -> CustomResourceDeployment:
        """Generates the Custom Resource of the Cooperative Trajectory Planner service at a location on a node

        The Custom Resource is shared by its requesters. It is applied as JSON merge patch, so that the requests of
        other requesters and DeploymentRequests are kept. In case of shutdown, only the requests are withdrawn and the
        Custom Resource is not created if it does not exist.

        Args:
            k8s_node_label_key (str): Key of the Kubernetes node label used to identify the node
            node_id (str): ID of the node to run the Cooperative Trajectory Planner on (value of the Kubernetes node
                label)
            location_id (str): ID of the location the Cooperative Trajectory Planner is deployed for
            requester_ids (list[str]): IDs of the requesters
            deployment_request_id (str): ID of the DeploymentRequest (part of the request keys)
            shutdown (bool): Whether to withdraw the requests instead of requesting the Cooperative Trajectory Planner
            namespace (str): Kubernetes namespace of the Custom Resource
            topics_ego_data (list[str], optional): EgoData topics of the requesters (mapped by index)
            topics_route (list[str], optional): Route topics of the requesters (mapped by index)
            topics_trajectory (list[str], optional): Output trajectory topics for the requesters (mapped by index)
            topics_objectlist_location (list[str], optional): Object list topics of the stationary sensors at the
                location
            topics_cam (list[str], optional): CAM topics of the requesters (mapped by index), an alternative to the
                EgoData topics
        Returns:
            CustomResourceDeployment: Custom Resource of the Cooperative Trajectory Planner
        """
        name = self.get_name(node_id, location_id)
        spec = self.generate_spec(
            k8s_node_label_key=k8s_node_label_key,
            node_id=node_id,
            location_id=location_id,
            requester_ids=requester_ids,
            deployment_request_id=deployment_request_id,
            shutdown=shutdown,
            namespace=namespace,
            topics_ego_data=topics_ego_data or [],
            topics_route=topics_route or [],
            topics_trajectory=topics_trajectory or [],
            topics_objectlist_location=topics_objectlist_location or [],
            topics_cam=topics_cam,
        )
        body = {
            "apiVersion": "ika.rwth-aachen.de/v1",
            "kind": "CooperativeTrajectoryPlanner",
            "metadata": {
                "name": name,
                "labels": {
                    "name": name,
                    "tag": self.label_tag,
                },
            },
            "spec": spec,
        }
        return CustomResourceDeployment(
            group="ika.rwth-aachen.de",
            version="v1",
            namespace=namespace,
            plural="cooperativetrajectoryplanners",
            name=name,
            body=body,
            create_if_missing=not shutdown,
        )
