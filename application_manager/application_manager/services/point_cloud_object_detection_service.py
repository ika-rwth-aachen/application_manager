# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

from typing import Optional, TYPE_CHECKING

import rclpy
from application_manager.application_registry_interface import ApplicationRegistryInterface
from application_manager.applications.application import BaseApplication
from application_manager.deployment_models import CustomResourceDeployment, HelmRelease
from application_manager.kubernetes_api import NodeIdentifier
from application_manager.utils import (
    build_chart_entry,
    build_openadservice_values,
    build_requests,
    build_ros_config_literal_string,
    drop_none,
    escape_helm_template,
    multiple_replace,
)
from application_manager_interfaces.msg import Topic

if TYPE_CHECKING:
    from application_manager.application_manager import ApplicationManagerNode


class PointCloudObjectDetectionService(BaseApplication):
    """Point Cloud Object Detection service: detects objects in a point cloud topic and publishes them as object list

    The service is deployed either as Helm release or as Custom Resource 'ObjectDetection' per client on a node, which
    is shared by its requesters.
    """

    def __init__(self) -> None:
        """Constructor"""
        super().__init__()

        self.app_type = "TYPE_POINT_CLOUD_OBJECT_DETECTION"
        self.default_chart = "oci://ghcr.io/openads-project/point_cloud_object_detection/helm/point-cloud-object-detection"
        self.short_name = "pcod"

    def load_parameters(self, application_manager_node: "ApplicationManagerNode") -> None:
        """Declares and loads parameters used for the application

        Args:
            application_manager_node (ApplicationManagerNode): ROS node instance of the Application Manager
        """
        self.use_sim_time = application_manager_node.declare_and_load_parameter(
            "services.point_cloud_object_detection.use_sim_time",
            rclpy.Parameter.Type.BOOL,
            "PCOD: Whether to use simulation time, e.g., when playing bagfiles",
            False,
        )

    def setup(
        self,
        ros_middleware_implementation: str,
        zenoh_router_port: int,
        application_registry_interface: Optional[ApplicationRegistryInterface] = None,
        image_pull_secret: Optional[str] = None,
    ) -> None:
        """Sets up the Point Cloud Object Detection service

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

    def generate_helm_values(
        self,
        k8s_node_identifier: NodeIdentifier,
        point_cloud_topic: str,
        ml_models_volume_claim_name: str,
        ml_models_target_mount_path: str,
        ros_node_name: str,
        object_list_topic: Optional[str] = None,
        ros_namespace: Optional[str] = "",
        ros_parameters: Optional[dict] = None,
        k8s_resource_name: Optional[str] = None,
        triton_server_hostname: Optional[str] = None,
        triton_server_port: Optional[str] = None,
        apply_gpu: bool = True,
        apply_host_ipc: bool = True,
    ) -> dict:
        """Generates the configuration of Helm Values for a Point Cloud Object Detection deployment

        Args:
            k8s_node_identifier (NodeIdentifier): Identifier for the Kubernetes node
            point_cloud_topic (str): Name of the ROS topic to subscribe to for receiving point cloud data
            ml_models_volume_claim_name (str): Name of the Kubernetes Persistent Volume Claim for ML models
            ml_models_target_mount_path (str): Target mount path for the ML models volume in the container
            ros_node_name (str): Name of the ROS node to be launched
            object_list_topic (Optional[str]): Name of the ROS topic to publish the detected object list to
            ros_namespace (Optional[str]): Namespace of the ROS node
            ros_parameters (Optional[dict]): Dictionary of ROS parameters to be passed to the ROS node
            k8s_resource_name (Optional[str]): Name of the Kubernetes resource to be created.
            triton_server_hostname (Optional[str]): Hostname of the Triton Inference Server to be used for ML model
                inference (launch argument 'triton_server_url', which overrides 'prediction.triton_server_url' of the
                ROS parameters). Defaults to the chart's Triton server.
            triton_server_port (Optional[str]): Port of the Triton Inference Server to be used for ML model inference
            apply_gpu (bool): Whether to run the container with GPU support (NVIDIA runtime class)
            apply_host_ipc (bool): Whether to enable host IPC for the application (e.g., for the shared memory of the
                Triton Inference Server)
        Returns:
            dict: Configuration of Helm Values for the Point Cloud Object Detection application
        """
        if k8s_resource_name is None:
            k8s_resource_name = f"point-cloud-object-detection-{k8s_node_identifier.resolved_value}"

        if object_list_topic is None:
            object_list_topic = (
                f"/{ros_namespace}/{ros_node_name}/object_list" if ros_namespace else f"/{ros_node_name}/object_list"
            )

        if self.use_sim_time:
            ros_parameters = {**(ros_parameters or {}), "use_sim_time": self.use_sim_time}

        env = {
            "NAME": ros_node_name,
            "NAMESPACE": ros_namespace or None,
            "POINT_CLOUD_TOPIC": point_cloud_topic,
            "OBJECT_LIST_TOPIC": object_list_topic,
            "USE_SIM_TIME": self.use_sim_time,
        }
        depends_on = []
        if triton_server_hostname and triton_server_port:
            env["TRITON_SERVER_URL"] = f"{triton_server_hostname}:{triton_server_port}"
            depends_on.append({"host": triton_server_hostname, "port": int(triton_server_port)})

        return build_openadservice_values(
            name=k8s_resource_name,
            labels={"tag": self.label_tag},
            rmw_implementation=self.rmw_implementation,
            zenoh_router_node_id=k8s_node_identifier.resolved_value,
            zenoh_router_port=self.zenoh_router_port,
            env=env,
            **k8s_node_identifier.get_placement(),
            image=self.container_image,
            image_pull_policy=self.image_pull_policy,
            image_pull_secret=self.image_pull_secret,
            ros_param_file_data=(
                build_ros_config_literal_string(ros_node_name, ros_namespace, ros_parameters) if ros_parameters else None
            ),
            depends_on=depends_on,
            pod_spec_overrides={"hostIPC": True} if apply_host_ipc else None,
            gpu=apply_gpu,
            volumes=(
                [
                    {
                        "mountPath": ml_models_target_mount_path,
                        "persistentVolumeClaim": ml_models_volume_claim_name,
                        "readOnly": True,
                    }
                ]
                if ml_models_volume_claim_name and ml_models_target_mount_path
                else None
            ),
        )

    def generate_helm_values_model_reconfig(
        self,
        ros_node_name: str,
        ros_namespace: Optional[str] = "",
        ros_parameters: Optional[dict] = None,
        k8s_resource_name: Optional[str] = None,
    ) -> dict:
        """Generates the configuration of Helm Values for a Point Cloud Object Detection deployment

        The deployment is used for dynamic reconfiguration of ML models.

        Args:
            ros_node_name (str): Name of the ROS node to be launched
            ros_namespace (Optional[str]): Namespace of the ROS node
            ros_parameters (Optional[dict]): Dictionary of ROS parameters to be passed to the ROS node
            k8s_resource_name (Optional[str]): Name of the Kubernetes resource to be created.
        Returns:
            dict: Configuration of Helm Values for the Point Cloud Object Detection application
        """
        if self.use_sim_time:
            ros_parameters = {**(ros_parameters or {}), "use_sim_time": self.use_sim_time}

        # Only the ConfigMap with the ROS parameter file ('<name>-params-yml', see 'get_ros_param_configmap_name'),
        # applied to a running Point Cloud Object Detection by a K8s ConfigMap Watcher
        return {
            "openadservice": drop_none(
                {
                    "name": k8s_resource_name,
                    "labels": {"tag": self.label_tag},
                    "enableDeployment": False,
                    "rosParamFileData": (
                        escape_helm_template(build_ros_config_literal_string(ros_node_name, ros_namespace, ros_parameters))
                        if ros_parameters
                        else None
                    ),
                }
            )
        }

    def generate_helm_release(
        self,
        k8s_node_identifier: NodeIdentifier,
        namespace: str,
        point_cloud_topic: str,
        ml_models_volume_claim_name: str,
        ml_models_target_mount_path: str,
        ros_node_name: Optional[str] = "point_cloud_object_detection",
        object_list_topic: Optional[str] = None,
        k8s_resource_name: Optional[str] = None,
        triton_server_hostname: Optional[str] = None,
        triton_server_port: Optional[str] = None,
        release_name: Optional[str] = None,
        application_manager_helm_release_tag: Optional[str] = None,
        ros_namespace: Optional[str] = "perception",
        ros_parameters: Optional[dict] = None,
    ) -> HelmRelease:
        """Generates the Helm release configuration for the Point Cloud Object Detection service

        Args:
            k8s_node_identifier (NodeIdentifier): Identifier for the Kubernetes node
            namespace (str): Kubernetes namespace to deploy the Helm release to
            point_cloud_topic (str): Name of the ROS topic to subscribe to for receiving point cloud data
            ml_models_volume_claim_name (str): Name of the Kubernetes Persistent Volume Claim for ML models
            ml_models_target_mount_path (str): Target mount path for the ML models volume in the container
            ros_node_name (Optional[str]): Name of the ROS node to be launched.
            object_list_topic (Optional[str]): Name of the ROS topic to publish the detected object list to
            k8s_resource_name (Optional[str]): Name of the Kubernetes resource to be created.
            triton_server_hostname (Optional[str]): Hostname of the Triton Inference Server to be used for ML model inference
            triton_server_port (Optional[str]): Port of the Triton Inference Server to be used for ML model inference
            release_name (Optional[str]): Name for the Helm release
            application_manager_helm_release_tag (Optional[str]): Tag for the Helm release
            ros_namespace (Optional[str]): Namespace of the ROS node.
            ros_parameters (Optional[dict]): Dictionary of ROS parameters to be passed to the ROS node
        Returns:
            HelmRelease: Helm release for the Point Cloud Object Detection service
        """
        if release_name is None:
            release_name = f"point-cloud-object-detection-{k8s_node_identifier.resolved_value}"
        if application_manager_helm_release_tag:
            release_name = f"{application_manager_helm_release_tag}-{release_name}"

        helm_values = self.generate_helm_values(
            k8s_node_identifier=k8s_node_identifier,
            point_cloud_topic=point_cloud_topic,
            ml_models_volume_claim_name=ml_models_volume_claim_name,
            ml_models_target_mount_path=ml_models_target_mount_path,
            ros_node_name=ros_node_name,
            object_list_topic=object_list_topic,
            ros_namespace=ros_namespace,
            ros_parameters=ros_parameters,
            k8s_resource_name=k8s_resource_name,
            triton_server_hostname=triton_server_hostname,
            triton_server_port=triton_server_port,
        )
        return HelmRelease(
            chart_ref=self.chart_ref,
            chart_version=self.chart_version,
            config_dict=helm_values,
            namespace=namespace,
            release_name=release_name,
        )

    def generate_helm_release_model_reconfig(
        self,
        k8s_node_identifier: NodeIdentifier,
        namespace: str,
        ros_node_name: Optional[str] = "point_cloud_object_detection",
        k8s_resource_name: Optional[str] = None,
        release_name: Optional[str] = None,
        application_manager_helm_release_tag: Optional[str] = None,
        ros_namespace: Optional[str] = "perception",
        ros_parameters: Optional[dict] = None,
    ) -> HelmRelease:
        """Generates the Helm release configuration for a Point Cloud Object Detection deployment

        The deployment is used for dynamic reconfiguration of ML models.

        Args:
            k8s_node_identifier (NodeIdentifier): Identifier for the Kubernetes node
            namespace (str): Kubernetes namespace to deploy the Helm release to
            ros_node_name (Optional[str]): Name of the ROS node to be launched.
            k8s_resource_name (Optional[str]): Name of the Kubernetes resource to be created.
            release_name (Optional[str]): Name for the Helm release
            application_manager_helm_release_tag (Optional[str]): Tag for the Helm release
            ros_namespace (Optional[str]): Namespace of the ROS node.
            ros_parameters (Optional[dict]): Dictionary of ROS parameters to be passed to the ROS node
        Returns:
            HelmRelease: Helm release for the Point Cloud Object Detection service
        """
        if release_name is None:
            release_name = f"point-cloud-object-detection-{k8s_node_identifier.resolved_value}"
        if application_manager_helm_release_tag:
            release_name = f"{application_manager_helm_release_tag}-{release_name}"

        helm_values = self.generate_helm_values_model_reconfig(
            ros_node_name=ros_node_name,
            ros_namespace=ros_namespace,
            ros_parameters=ros_parameters,
            k8s_resource_name=k8s_resource_name,
        )
        return HelmRelease(
            chart_ref=self.chart_ref,
            chart_version=self.chart_version,
            config_dict=helm_values,
            namespace=namespace,
            release_name=release_name,
        )

    def generate_custom_resource(
        self,
        k8s_node_label_key: str,
        node_id: str,
        point_cloud_topic: Topic,
        requester_ids: list[str],
        deployment_request_id: str,
        shutdown: bool,
        namespace: str,
    ) -> tuple[str, CustomResourceDeployment]:
        """Generates the Custom Resource 'objectdetections' of a Point Cloud Object Detection service on a node

        The service processes the point cloud topic of a client and is shared by its requesters (e.g., via several
        applications). The Custom Resource is applied as JSON merge patch, so that the requests of other requesters
        and DeploymentRequests are kept. In case of shutdown, only the requests are withdrawn and the Custom Resource
        is not created if it does not exist.

        Args:
            k8s_node_label_key (str): Key of the Kubernetes node label used to identify the node
            node_id (str): ID of the node to run the service on (value of the Kubernetes node label)
            point_cloud_topic (Topic): Point cloud topic to be processed and the client publishing it
            requester_ids (list[str]): IDs of the requesters
            deployment_request_id (str): ID of the DeploymentRequest (part of the request keys)
            shutdown (bool): Whether to withdraw the requests instead of requesting the service
            namespace (str): Kubernetes namespace of the Custom Resource
        Returns:
            tuple[str, CustomResourceDeployment]: Object list topic published by the service and Custom Resource
        """
        client_id = point_cloud_topic.source_node_id
        node_id_ros, client_id_ros = (multiple_replace(i, {"-": "_", "/": "_"}) for i in (node_id, client_id))
        object_list_topic = f"/{self.short_name}/{node_id_ros}/{client_id_ros}/object_list"
        k8s_resource_name = multiple_replace(f"{self.short_name}-{node_id}-{client_id}", {"_": "-", "/": "-"})
        ros_node_name = multiple_replace(f"{self.short_name}_{node_id}_{client_id}", {"-": "_", "/": "_"})

        spec = {"requests": build_requests(requester_ids, deployment_request_id, withdraw=shutdown)}
        if not shutdown:
            helm_values = self.generate_helm_values(
                k8s_node_identifier=NodeIdentifier(
                    node_name="",
                    node_label_key=k8s_node_label_key,
                    node_label_value=node_id,
                ),
                point_cloud_topic=point_cloud_topic.topic_name,
                ml_models_volume_claim_name="",
                ml_models_target_mount_path="",
                ros_node_name=ros_node_name,
                object_list_topic=object_list_topic,
                k8s_resource_name=k8s_resource_name,
                apply_gpu=False,
                apply_host_ipc=False,
            )
            # Chart and Helm values of the Point Cloud Object Detection (deployed as a Helm release by the Object
            # Detection operator)
            spec["charts"] = {self.app_type: build_chart_entry(self.chart_ref, self.chart_version)}
            spec["pointCloudObjectDetection"] = helm_values

        body = {
            "apiVersion": "ika.rwth-aachen.de/v1",
            "kind": "ObjectDetection",
            "metadata": {
                "name": k8s_resource_name,
                "labels": {
                    "name": k8s_resource_name,
                    "tag": self.label_tag,
                },
            },
            "spec": spec,
        }
        return object_list_topic, CustomResourceDeployment(
            group="ika.rwth-aachen.de",
            version="v1",
            namespace=namespace,
            plural="objectdetections",
            name=k8s_resource_name,
            body=body,
            create_if_missing=not shutdown,
        )
