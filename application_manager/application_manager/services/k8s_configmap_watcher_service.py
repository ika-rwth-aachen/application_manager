# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

from typing import Optional, TYPE_CHECKING

import rclpy
from application_manager.application_registry_interface import ApplicationRegistryInterface
from application_manager.applications.application import BaseApplication
from application_manager.utils import build_openadservice_values, build_ros_config_literal_string

if TYPE_CHECKING:
    from application_manager.application_manager import ApplicationManagerNode


class K8sConfigmapWatcherService(BaseApplication):
    """K8s ConfigMap Watcher service: applies changes of the ROS parameter file in a ConfigMap to a running ROS node

    The watcher is deployed together with the service whose ROS node it reconfigures (e.g., by the Object Fusion
    operator), hence it has no Custom Resource of its own.
    """

    def __init__(self) -> None:
        """Constructor"""
        super().__init__()

        self.app_type = "TYPE_K8S_CONFIGMAP_WATCHER"
        self.default_chart = "oci://ghcr.io/ika-rwth-aachen/k8s_configmap_watcher/helm/k8s-configmap-watcher"
        # Service account allowed to read the watched ConfigMaps
        self.service_account_name = "service-account-configmap-watcher"

    def load_parameters(self, application_manager_node: "ApplicationManagerNode") -> None:
        """Declares and loads parameters used for the K8s ConfigMap Watcher service

        They apply to all watchers, independent of the service they reconfigure.

        Args:
            application_manager_node (ApplicationManagerNode): ROS node instance of the Application Manager
        """
        self.service_account_name = application_manager_node.declare_and_load_parameter(
            "services.k8s_configmap_watcher.service_account_name",
            rclpy.Parameter.Type.STRING,
            "K8s ConfigMap Watcher: Kubernetes service account of the watchers, which must be allowed to read the "
            "watched ConfigMaps",
            self.service_account_name,
        )

    def setup(
        self,
        ros_middleware_implementation: str,
        zenoh_router_port: int,
        application_registry_interface: Optional[ApplicationRegistryInterface] = None,
        image_pull_secret: Optional[str] = None,
    ) -> None:
        """Sets up the K8s ConfigMap Watcher service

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

    def generate_helm_values(
        self,
        k8s_resource_name: str,
        ros_node_name: str,
        node_selector: dict,
        node_id: str,
        namespace: str,
        configmap_name: str,
        target_ros_node: str,
    ) -> dict:
        """Generates the Helm values of a K8s ConfigMap Watcher

        The watcher applies changes of the ROS parameter file in a ConfigMap to a running ROS node. It is deployed
        together with the service whose ROS node it reconfigures (e.g., by the Object Fusion operator), hence it has no
        Custom Resource of its own.

        Args:
            k8s_resource_name (str): Name of the Kubernetes resources of the watcher
            ros_node_name (str): Name of the ROS node of the watcher
            node_selector (dict): Node selector of the Kubernetes node to run the watcher on
            node_id (str): ID of the node running the watcher (value of the Kubernetes node label), used to connect
                the watcher to the Zenoh router of the node if it uses RMW Zenoh
            namespace (str): Kubernetes namespace of the watched ConfigMap
            configmap_name (str): Name of the watched ConfigMap containing the ROS parameter file (key 'params.yml'),
                see 'get_ros_param_configmap_name'
            target_ros_node (str): Name of the ROS node to apply the ROS parameters to
        Returns:
            dict: Helm values of the K8s ConfigMap Watcher
        """
        return build_openadservice_values(
            name=k8s_resource_name,
            labels={"tag": self.label_tag},
            rmw_implementation=self.rmw_implementation,
            zenoh_router_node_id=node_id,
            zenoh_router_port=self.zenoh_router_port,
            env={"NAME": ros_node_name},
            node_selector=node_selector,
            image=self.container_image,
            image_pull_policy=self.image_pull_policy,
            ros_param_file_data=build_ros_config_literal_string(
                ros_node_name=ros_node_name,
                ros_namespace="",
                ros_parameters={
                    "namespace": namespace,
                    "configmap_name": configmap_name,
                    "ros_params_file_name": "params.yml",
                    "target_ros_node": target_ros_node,
                    "period": 0.5,
                },
            ),
            pod_spec_overrides={"serviceAccountName": self.service_account_name},
        )
