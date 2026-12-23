# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

from typing import Optional

from application_manager.application_registry_interface import ApplicationRegistryInterface
from application_manager.applications.application import BaseApplication
from application_manager.deployment_models import HelmRelease
from application_manager.kubernetes_api import NodeIdentifier
from application_manager.utils import build_openadservice_values, build_ros_config_literal_string


class OusterLidarDriverService(BaseApplication):
    """Ouster Lidar Driver service: receives the lidar and IMU data of an Ouster sensor on node ports of a node"""

    def __init__(self) -> None:
        """Constructor"""
        super().__init__()

        self.app_type = "TYPE_OUSTER_LIDAR"
        # no public default chart: the chart is specified in the application registry interface
        self.default_chart = None
        self.short_name = "ouster"

    def setup(
        self,
        ros_middleware_implementation: str,
        zenoh_router_port: int,
        application_registry_interface: Optional[ApplicationRegistryInterface] = None,
        image_pull_secret: Optional[str] = None,
    ) -> None:
        """Sets up the Ouster Lidar Driver service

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
        lidar_port: int,
        imu_port: int,
        ros_node_name: str,
        ros_namespace: Optional[str] = None,
        ros_parameters: Optional[dict] = None,
        k8s_resource_name: Optional[str] = None,
    ) -> dict:
        """Generates the configuration of Helm Values for an Ouster Lidar Driver deployment

        Args:
            k8s_node_identifier (NodeIdentifier): Identifier for the Kubernetes node
            lidar_port (int): Node port on which the lidar data of the sensor is received
            imu_port (int): Node port on which the IMU data of the sensor is received
            ros_node_name (str): Name of the ROS node to be launched
            ros_namespace (Optional[str]): Namespace of the ROS node
            ros_parameters (Optional[dict]): Dictionary of ROS parameters to be passed to the ROS node.
                The lidar and IMU ports are always set by this method.
            k8s_resource_name (Optional[str]): Name of the Kubernetes resource to be created.
        Returns:
            dict: Configuration of Helm Values for the Ouster Lidar Driver application
        """
        if k8s_resource_name is None:
            k8s_resource_name = f"ouster-lidar-{k8s_node_identifier.resolved_value}"

        # The sensor sends its data to the node ports, which are forwarded to the driver unchanged
        ros_parameters = dict(ros_parameters) if ros_parameters else {}
        ros_parameters["lidar_port"] = lidar_port
        ros_parameters["imu_port"] = imu_port

        return build_openadservice_values(
            name=k8s_resource_name,
            labels={"tag": self.label_tag},
            rmw_implementation=self.rmw_implementation,
            zenoh_router_node_id=k8s_node_identifier.resolved_value,
            zenoh_router_port=self.zenoh_router_port,
            # launch arguments 'os_driver_name' and 'ouster_ns'
            env={"NAME": ros_node_name, "NAMESPACE": ros_namespace or None},
            **k8s_node_identifier.get_placement(),
            image=self.container_image,
            image_pull_policy=self.image_pull_policy,
            image_pull_secret=self.image_pull_secret,
            ros_param_file_data=build_ros_config_literal_string(ros_node_name, ros_namespace, ros_parameters),
            # NodePort service '<name>-external'
            ports=[
                {"port": lidar_port, "targetPort": lidar_port, "nodePort": lidar_port, "protocol": "UDP"},
                {"port": imu_port, "targetPort": imu_port, "nodePort": imu_port, "protocol": "UDP"},
            ],
        )

    def generate_helm_release(
        self,
        k8s_node_identifier: NodeIdentifier,
        namespace: str,
        lidar_port: int,
        imu_port: int,
        ros_node_name: Optional[str] = "driver",
        k8s_resource_name: Optional[str] = None,
        release_name: Optional[str] = None,
        application_manager_helm_release_tag: Optional[str] = None,
        ros_namespace: Optional[str] = "drivers",
        ros_parameters: Optional[dict] = None,
    ) -> HelmRelease:
        """Generates the Helm release configuration for the Ouster Lidar Driver service

        Args:
            k8s_node_identifier (NodeIdentifier): Identifier for the Kubernetes node
            namespace (str): Kubernetes namespace to deploy the Helm release to
            lidar_port (int): Node port on which the lidar data of the sensor is received
            imu_port (int): Node port on which the IMU data of the sensor is received
            ros_node_name (Optional[str]): Name of the ROS node to be launched.
            k8s_resource_name (Optional[str]): Name of the Kubernetes resource to be created.
            release_name (Optional[str]): Name for the Helm release
            application_manager_helm_release_tag (Optional[str]): Tag for the Helm release
            ros_namespace (Optional[str]): Namespace of the ROS node.
            ros_parameters (Optional[dict]): Dictionary of ROS parameters to be passed to the ROS node
        Returns:
            HelmRelease: Helm release for the Ouster Lidar Driver service
        """
        if release_name is None:
            release_name = f"ouster-lidar-{k8s_node_identifier.resolved_value}"
        if application_manager_helm_release_tag:
            release_name = f"{application_manager_helm_release_tag}-{release_name}"

        helm_values = self.generate_helm_values(
            k8s_node_identifier=k8s_node_identifier,
            lidar_port=lidar_port,
            imu_port=imu_port,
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
