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


class ObjectFusionService(BaseApplication):
    """Object Fusion service: fuses the object lists of the stationary sensors at a location with the requesters' inputs

    The service is deployed as Custom Resource 'ObjectFusion' per location on a node, which is shared by its
    requesters. The Object Fusion operator deploys the Object Fusion and a K8s ConfigMap Watcher, which reconfigures
    the running Object Fusion, as separate Helm releases.
    """

    def __init__(
        self,
        k8s_configmap_watcher_service: K8sConfigmapWatcherService,
    ) -> None:
        """Constructor

        Args:
            k8s_configmap_watcher_service (K8sConfigmapWatcherService): Shared K8s ConfigMap Watcher service
                instance, which reconfigures the running Object Fusion
        """
        super().__init__()

        self.app_type = "TYPE_OBJECT_FUSION"
        # no public default chart: the chart is specified in the application registry interface
        self.default_chart = None
        self.short_name = "object-fusion"
        self.k8s_configmap_watcher_service = k8s_configmap_watcher_service

        # ROS parameters of the Object Fusion (see 'load_parameters'), defaults as in the Object Fusion
        self.use_sim_time = False
        self.output_frame = "map"
        self.csv_output = True
        self.yaml_output = True

    def load_parameters(self, application_manager_node: "ApplicationManagerNode") -> None:
        """Declares and loads parameters used for the Object Fusion service

        They apply to all Object Fusions, independent of the application requesting them.

        Args:
            application_manager_node (ApplicationManagerNode): ROS node instance of the Application Manager
        """
        self.use_sim_time = application_manager_node.declare_and_load_parameter(
            "services.object_fusion.use_sim_time",
            rclpy.Parameter.Type.BOOL,
            "Object Fusion: Whether to use simulation time (/clock has to be published on the node of the fusion, "
            "e.g., by a bag player)",
            self.use_sim_time,
        )
        self.output_frame = application_manager_node.declare_and_load_parameter(
            "services.object_fusion.output_frame",
            rclpy.Parameter.Type.STRING,
            "Object Fusion: Frame in which the fused object lists are published (CAMs and CPMs are transformed into it)",
            self.output_frame,
        )
        self.csv_output = application_manager_node.declare_and_load_parameter(
            "services.object_fusion.csv_output",
            rclpy.Parameter.Type.BOOL,
            "Object Fusion: Whether to save the fused trajectories as CSV files",
            self.csv_output,
        )
        self.yaml_output = application_manager_node.declare_and_load_parameter(
            "services.object_fusion.yaml_output",
            rclpy.Parameter.Type.BOOL,
            "Object Fusion: Whether to save the fused trajectories as YAML files",
            self.yaml_output,
        )

    def setup(
        self,
        ros_middleware_implementation: str,
        zenoh_router_port: int,
        application_registry_interface: Optional[ApplicationRegistryInterface] = None,
        image_pull_secret: Optional[str] = None,
    ) -> None:
        """Sets up the Object Fusion service (and the K8s ConfigMap Watcher service it uses)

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
        """Returns the name of the Object Fusion Custom Resource (and of its Kubernetes resources).

        The Object Fusion runs once per location on a node, so the name consists of the node ID and the location ID.
        It is kept short, since the Object Fusion operator derives the Helm release names from it (e.g.,
        '<name>-watcher'), which are limited to 53 characters.

        Args:
            node_id (str): ID of the node running the Object Fusion
            location_id (str): ID of the location the Object Fusion is deployed for
        Returns:
            str: Name of the Object Fusion
        """
        return multiple_replace(f"{self.short_name}-{node_id}-{location_id}", {"_": "-", "/": "-"})

    def get_ros_node_name(self, node_id: str, location_id: str) -> str:
        """Returns the name of the ROS node of the Object Fusion.

        Like the name of the Custom Resource, it only depends on the node and the location, so that it does not change
        with the application requesting the Object Fusion.

        Args:
            node_id (str): ID of the node running the Object Fusion
            location_id (str): ID of the location the Object Fusion is deployed for
        Returns:
            str: Name of the ROS node of the Object Fusion
        """
        return multiple_replace(f"{self.short_name}_{node_id}_{location_id}", {"-": "_", "/": "_"})

    def get_output_topics(self, node_id: str, location_id: str) -> tuple[str, str]:
        """Returns the output topics of the Object Fusion at a location on a node

        Args:
            node_id (str): ID of the node running the Object Fusion
            location_id (str): ID of the location the Object Fusion is deployed for
        Returns:
            tuple[str, str]: Topics of the fused object list and of the fused trajectories
        """
        short_name_ros, node_id_ros, location_id_ros = (
            multiple_replace(i, {"-": "_", "/": "_"}) for i in (self.short_name, node_id, location_id)
        )
        prefix = f"/{short_name_ros}/{node_id_ros}/{location_id_ros}"
        return f"{prefix}/object_list", f"{prefix}/trajectories"

    def generate_spec(
        self,
        k8s_node_label_key: str,
        node_id: str,
        location_id: str,
        requester_ids: list[str],
        deployment_request_id: str,
        shutdown: bool,
        namespace: str,
        topics_ego_data_requesters: Optional[list[str]],
        topics_objectlist_requesters: Optional[list[str]],
        topics_objectlist_location: list[str],
        topics_cam_requesters: Optional[list[str]] = None,
        topics_cpm_requesters: Optional[list[str]] = None,
    ) -> dict:
        """Generates the spec of the Object Fusion Custom Resource

        Args:
            k8s_node_label_key (str): Key of the Kubernetes node label used to identify the node
            node_id (str): ID of the node to run the Object Fusion on (value of the Kubernetes node label)
            location_id (str): ID of the location the Object Fusion is deployed for
            requester_ids (list[str]): IDs of the requesters
            deployment_request_id (str): ID of the DeploymentRequest (part of the request keys)
            shutdown (bool): Whether to withdraw the requests instead of requesting the Object Fusion
            namespace (str): Kubernetes namespace of the Custom Resource
            topics_ego_data_requesters (list[str], optional): EgoData topics of the requesters, part of the request
                of each requester. Omitted from the requests if None.
            topics_objectlist_requesters (list[str], optional): Object list topics of the requesters (e.g., published
                by the Object Detection services processing their point clouds), part of the request of each
                requester. Omitted from the requests if None.
            topics_objectlist_location (list[str]): Object list topics of the stationary sensors at the location
            topics_cam_requesters (list[str], optional): CAM topics of the requesters, mapped to the requesters by
                index (one topic per requester, part of its request only). Omitted from the requests if None.
            topics_cpm_requesters (list[str], optional): CPM topics of the requesters, mapped to the requesters by
                index (one topic per requester, part of its request only). Omitted from the requests if None.
        Returns:
            dict: Spec of the Object Fusion Custom Resource
        """
        if shutdown:
            # Withdraw the requests of the requesters. The Object Fusion operator stops the Object Fusion once no
            # request is left.
            return {"requests": build_requests(requester_ids, deployment_request_id, withdraw=True)}

        # Requests by request key (JSON merge patch: requests of other requesters and DeploymentRequests are kept).
        # The EgoData and object list topics are shared by all requesters of this DeploymentRequest, the CAM and CPM
        # topics belong to one requester each.
        requests = {}
        for index, requester_id in enumerate(requester_ids):
            request = {}
            for key, topics in (
                ("topicsEgoData", topics_ego_data_requesters),
                ("topicsObjectlist", topics_objectlist_requesters),
            ):
                if topics is not None:
                    request[key] = list(topics)
            for key, topics in (
                ("topicsCam", topics_cam_requesters),
                ("topicsCpm", topics_cpm_requesters),
            ):
                if topics is not None:
                    request[key] = list(topics[index : index + 1])
            requests.update(build_requests([requester_id], deployment_request_id, request=request))

        # Generate config for the Object Fusion and the K8s ConfigMap Watcher services. The Object Fusion operator
        # deploys each service as a separate Helm release of its chart.
        name = self.get_name(node_id, location_id)
        ros_node_name = self.get_ros_node_name(node_id, location_id)
        topic_fused_objectlist, topic_fused_trajectories = self.get_output_topics(node_id, location_id)
        node_selector = {k8s_node_label_key: node_id}
        watcher = self.k8s_configmap_watcher_service
        return {
            "location": location_id,
            # Inputs of the stationary sensors at the location, fused as long as at least one request exists
            "locationInputs": {
                "topicsEgoData": [],
                "topicsObjectlist": topics_objectlist_location,
            },
            "requests": requests,
            # Charts of the services by type, which the Object Fusion operator installs
            "charts": {
                self.app_type: build_chart_entry(self.chart_ref, self.chart_version),
                watcher.app_type: build_chart_entry(watcher.chart_ref, watcher.chart_version),
            },
            # The input topics ('additional_inputs.topics_*' in 'openadservice.rosParamFileData') are set by the Object
            # Fusion operator based on the location inputs and the requests
            "objectFusion": build_openadservice_values(
                name=name,
                labels={"tag": self.label_tag},
                rmw_implementation=self.rmw_implementation,
                zenoh_router_node_id=node_id,
                zenoh_router_port=self.zenoh_router_port,
                env={
                    "NAME": ros_node_name,
                    "RAW_OBJECT_LISTS_TOPIC": "/raw_objects_dummy_topic",
                    "FUSED_OBJECT_LIST_TOPIC": topic_fused_objectlist,
                    "FUSED_TRAJECTORIES_TOPIC": topic_fused_trajectories,
                },
                node_selector=node_selector,
                image=self.container_image,
                image_pull_policy=self.image_pull_policy,
                ros_param_file_data=build_ros_config_literal_string(
                    ros_node_name=ros_node_name,
                    ros_namespace="",
                    ros_parameters={
                        **({"use_sim_time": True} if self.use_sim_time else {}),
                        "output_frame": self.output_frame,
                        "csv_output": self.csv_output,
                        "yaml_output": self.yaml_output,
                        "additional_inputs": {
                            "mode": "dynamic",
                            "length": 0,
                        },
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
        topics_ego_data_requesters: Optional[list[str]] = None,
        topics_objectlist_requesters: Optional[list[str]] = None,
        topics_objectlist_location: Optional[list[str]] = None,
        topics_cam_requesters: Optional[list[str]] = None,
        topics_cpm_requesters: Optional[list[str]] = None,
    ) -> tuple[str, CustomResourceDeployment]:
        """Generates the Custom Resource 'objectfusions' of the Object Fusion service at a location on a node

        The Custom Resource is shared by its requesters. It is applied as JSON merge patch, so that the requests of
        other requesters and DeploymentRequests are kept. In case of shutdown, only the requests are withdrawn and the
        Custom Resource is not created if it does not exist.

        Args:
            k8s_node_label_key (str): Key of the Kubernetes node label used to identify the node
            node_id (str): ID of the node to run the Object Fusion on (value of the Kubernetes node label)
            location_id (str): ID of the location the Object Fusion is deployed for
            requester_ids (list[str]): IDs of the requesters
            deployment_request_id (str): ID of the DeploymentRequest (part of the request keys)
            shutdown (bool): Whether to withdraw the requests instead of requesting the Object Fusion
            namespace (str): Kubernetes namespace of the Custom Resource
            topics_ego_data_requesters (list[str], optional): EgoData topics of the requesters (part of the request
                of each requester)
            topics_objectlist_requesters (list[str], optional): Object list topics of the requesters (part of the
                request of each requester)
            topics_objectlist_location (list[str], optional): Object list topics of the stationary sensors at the
                location
            topics_cam_requesters (list[str], optional): CAM topics of the requesters (mapped by index)
            topics_cpm_requesters (list[str], optional): CPM topics of the requesters (mapped by index)
        Returns:
            tuple[str, CustomResourceDeployment]: Fused object list topic published by the service and Custom
                Resource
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
            topics_ego_data_requesters=topics_ego_data_requesters,
            topics_objectlist_requesters=topics_objectlist_requesters,
            topics_objectlist_location=topics_objectlist_location or [],
            topics_cam_requesters=topics_cam_requesters,
            topics_cpm_requesters=topics_cpm_requesters,
        )
        body = {
            "apiVersion": "ika.rwth-aachen.de/v1",
            "kind": "ObjectFusion",
            "metadata": {
                "name": name,
                "labels": {
                    "name": name,
                    "tag": self.label_tag,
                },
            },
            "spec": spec,
        }
        topic_fused_objectlist, _ = self.get_output_topics(node_id, location_id)
        return topic_fused_objectlist, CustomResourceDeployment(
            group="ika.rwth-aachen.de",
            version="v1",
            namespace=namespace,
            plural="objectfusions",
            name=name,
            body=body,
            create_if_missing=not shutdown,
        )
