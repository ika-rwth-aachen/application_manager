# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

from typing import Optional, TYPE_CHECKING

import rclpy
import yaml
from application_manager.application_registry_interface import ApplicationRegistryInterface
from application_manager.applications.application import BaseApplication
from application_manager.deployment_models import HelmRelease
from application_manager.kubernetes_api import NodeIdentifier
from application_manager.services.ouster_lidar_driver_service import OusterLidarDriverService
from application_manager.services.point_cloud_object_detection_service import PointCloudObjectDetectionService
from application_manager_interfaces.msg import Application

if TYPE_CHECKING:
    from application_manager.application_manager import ApplicationManagerNode


class RitaPerceptionOnDemandApp(BaseApplication):
    """RITA Perception On-Demand application: deploys perception ITS services on the requested sRISUs

    On each sRISU (identified by its profile ID), the Ouster Lidar Driver services of the bottom and the top lidar and
    a Point Cloud Object Detection service inferring on the Triton server of the sRISU are deployed. The ROS
    parameters of the services are based on ROS parameter file templates stored in ConfigMaps.
    """

    def __init__(
        self,
        point_cloud_object_detection_service: PointCloudObjectDetectionService,
        ouster_lidar_driver_service: OusterLidarDriverService,
    ) -> None:
        """Constructor

        Args:
            point_cloud_object_detection_service (PointCloudObjectDetectionService): Shared Point Cloud Object
                Detection service instance
            ouster_lidar_driver_service (OusterLidarDriverService): Shared Ouster Lidar Driver service instance
        """
        super().__init__()

        self.app_type = "TYPE_RITA_PERCEPTION_ON_DEMAND"
        self.point_cloud_object_detection_service = point_cloud_object_detection_service
        self.ouster_lidar_driver_service = ouster_lidar_driver_service

    def load_parameters(self, application_manager_node: "ApplicationManagerNode", k8s_node_label_key: str = "") -> None:
        """Declares and loads parameters used for the application

        Args:
            application_manager_node (ApplicationManagerNode): ROS node instance of the Application Manager
            k8s_node_label_key (str): Default of the node label key of the application (global parameter
                'k8s_node_label_key' of the Application Manager). If empty, the default is 'profile'.
        """
        self.k8s_node_label_key = application_manager_node.declare_and_load_parameter(
            "applications.rita_perception_on_demand.k8s_node_label_key",
            rclpy.Parameter.Type.STRING,
            "Key of the Kubernetes node label used to identify the SRISU the services are deployed to",
            k8s_node_label_key or "profile",
        )
        self.srisu_profile_ids_intersection = application_manager_node.declare_and_load_parameter(
            "applications.rita_perception_on_demand.srisu_profile_ids_intersection",
            rclpy.Parameter.Type.STRING_ARRAY,
            "List of SRISU profile IDs assigned to the 'intersection' location",
            ["srisu1", "srisu2", "srisu3", "srisu4"],
        )
        self.srisu_profile_ids_roundabout = application_manager_node.declare_and_load_parameter(
            "applications.rita_perception_on_demand.srisu_profile_ids_roundabout",
            rclpy.Parameter.Type.STRING_ARRAY,
            "List of SRISU profile IDs assigned to the 'roundabout' location",
            ["srisu5", "srisu6", "srisu7", "srisu8"],
        )

        # Point Cloud Object Detection
        self.pcod = {}
        self.pcod["ros_namespace"] = application_manager_node.declare_and_load_parameter(
            "applications.rita_perception_on_demand.pcod.ros_namespace",
            rclpy.Parameter.Type.STRING,
            "ROS namespace for the Point Cloud Object Detection service",
            "perception",
        )
        self.pcod["ros_node_name"] = application_manager_node.declare_and_load_parameter(
            "applications.rita_perception_on_demand.pcod.ros_node_name",
            rclpy.Parameter.Type.STRING,
            "Name of the ROS node of the Point Cloud Object Detection service",
            "point_cloud_object_detection",
        )
        self.pcod["point_cloud_topic"] = application_manager_node.declare_and_load_parameter(
            "applications.rita_perception_on_demand.pcod.point_cloud_topic",
            rclpy.Parameter.Type.STRING,
            "Point cloud topic for the Point Cloud Object Detection service",
            "~/point_cloud",
        )
        self.pcod["object_list_topic"] = application_manager_node.declare_and_load_parameter(
            "applications.rita_perception_on_demand.pcod.object_list_topic",
            rclpy.Parameter.Type.STRING,
            "Object list topic for the Point Cloud Object Detection service",
            "~/object_list",
        )
        self.pcod["ml_models_volume_claim_name"] = application_manager_node.declare_and_load_parameter(
            "applications.rita_perception_on_demand.pcod.ml_models_volume_claim_name",
            rclpy.Parameter.Type.STRING,
            "Name of the PersistentVolumeClaim providing the ML model repository volume mounted into "
            "the Point Cloud Object Detection deployment",
            "persistent-volume-claim-ml-models",
        )
        self.pcod["ml_models_target_mount_path"] = application_manager_node.declare_and_load_parameter(
            "applications.rita_perception_on_demand.pcod.ml_models_target_mount_path",
            rclpy.Parameter.Type.STRING,
            "Target mount path of the ML model repository volume in the Point Cloud Object Detection deployment",
            "/model-volume",
        )
        self.pcod["model_repository"] = application_manager_node.declare_and_load_parameter(
            "applications.rita_perception_on_demand.pcod.model_repository",
            rclpy.Parameter.Type.STRING,
            "Repository of the ML model to be used by the Point Cloud Object Detection service. "
            "If left empty, the model repository configured in the ROS parameter file template is used.",
            "",
        )
        self.pcod["configmap_ros_param_file_template"] = application_manager_node.declare_and_load_parameter(
            "applications.rita_perception_on_demand.pcod.configmap_ros_param_file_template",
            rclpy.Parameter.Type.STRING,
            "Name of the ConfigMap containing the ROS parameter file template for the Point Cloud Object Detection service",
            "pcod-params-template",
        )
        self.pcod["file_name_ros_param_file_template"] = application_manager_node.declare_and_load_parameter(
            "applications.rita_perception_on_demand.pcod.file_name_ros_param_file_template",
            rclpy.Parameter.Type.STRING,
            "File name of the ROS parameter file template for the Point Cloud Object Detection service",
            "params_pbod_risu_combined.yml.tpl",
        )

        # Ouster Lidar drivers, one deployment per mounting position
        self.ouster_lidars = {
            "bottom": self._load_ouster_lidar_parameters(
                application_manager_node,
                mounting_position="bottom",
                default_ros_namespace="/drivers/ouster_lidar_bottom",
                default_configmap_ros_param_file_template="ouster-lidar-bottom-params-template",
                default_node_port_range_start=32501,
            ),
            "top": self._load_ouster_lidar_parameters(
                application_manager_node,
                mounting_position="top",
                default_ros_namespace="/drivers/ouster_lidar_top",
                default_configmap_ros_param_file_template="ouster-lidar-top-params-template",
                default_node_port_range_start=32551,
            ),
        }

    def setup(
        self,
        rita_app: Application,
        ros_middleware_implementation: str,
        zenoh_router_port: int,
        application_registry_interface: Optional[ApplicationRegistryInterface] = None,
        image_pull_secret: Optional[str] = None,
    ) -> None:
        """Sets up the RITA Perception On-Demand application

        Args:
            rita_app (Application): Application from application_manager_interfaces
            ros_middleware_implementation (str): ROS Middleware Implementation to be used by the application
            zenoh_router_port (int): Port of the Zenoh routers of the nodes, used with RMW Zenoh.
            application_registry_interface (ApplicationRegistryInterface, optional): Application registry
                interface content. Defaults to an empty registry if None.
            image_pull_secret (str, optional): Name of the Kubernetes secret used for pulling container
                images from the application registry. Defaults to None.
        """
        super().setup(application_registry_interface, image_pull_secret)
        self.app = rita_app
        self.rmw_implementation = ros_middleware_implementation
        self.zenoh_router_port = zenoh_router_port

        self.point_cloud_object_detection_service.setup(
            ros_middleware_implementation=self.rmw_implementation,
            zenoh_router_port=self.zenoh_router_port,
            application_registry_interface=self.application_registry_interface,
            image_pull_secret=self.image_pull_secret,
        )
        self.ouster_lidar_driver_service.setup(
            ros_middleware_implementation=self.rmw_implementation,
            zenoh_router_port=self.zenoh_router_port,
            application_registry_interface=self.application_registry_interface,
            image_pull_secret=self.image_pull_secret,
        )

    def _load_ouster_lidar_parameters(
        self,
        application_manager_node: "ApplicationManagerNode",
        mounting_position: str,
        default_ros_namespace: str,
        default_configmap_ros_param_file_template: str,
        default_node_port_range_start: int,
    ) -> dict:
        """Declares and loads the parameters of a single Ouster Lidar driver deployment

        Args:
            application_manager_node (ApplicationManagerNode): ROS node instance of the Application Manager
            mounting_position (str): Mounting position of the Ouster Lidar, e.g. "bottom" or "top"
            default_ros_namespace (str): Default ROS namespace of the driver
            default_configmap_ros_param_file_template (str): Default name of the ConfigMap containing the ROS
                parameter file template of the driver
            default_node_port_range_start (int): Default start of the node port range of the driver
        Returns:
            dict: Parameters of the Ouster Lidar driver deployment
        """
        param_prefix = f"applications.rita_perception_on_demand.ouster_{mounting_position}_lidar"
        return {
            "ros_namespace": application_manager_node.declare_and_load_parameter(
                f"{param_prefix}.ros_namespace",
                rclpy.Parameter.Type.STRING,
                f"ROS namespace for the Ouster Lidar {mounting_position} driver service",
                default_ros_namespace,
            ),
            "ros_node_name": application_manager_node.declare_and_load_parameter(
                f"{param_prefix}.ros_node_name",
                rclpy.Parameter.Type.STRING,
                f"Name of the ROS node of the Ouster Lidar {mounting_position} driver service",
                "driver",
            ),
            "configmap_ros_param_file_template": application_manager_node.declare_and_load_parameter(
                f"{param_prefix}.configmap_ros_param_file_template",
                rclpy.Parameter.Type.STRING,
                "Name of the ConfigMap containing the ROS parameter file template for the Ouster "
                f"Lidar {mounting_position} driver service",
                default_configmap_ros_param_file_template,
            ),
            "file_name_ros_param_file_template": application_manager_node.declare_and_load_parameter(
                f"{param_prefix}.file_name_ros_param_file_template",
                rclpy.Parameter.Type.STRING,
                f"File name of the ROS parameter file template for the Ouster Lidar {mounting_position} driver service",
                "driver_params.yaml.tpl",
            ),
            "node_port_range_start": application_manager_node.declare_and_load_parameter(
                f"{param_prefix}.node_port_range_start",
                rclpy.Parameter.Type.INTEGER,
                f"Start of the node port range for the Ouster Lidar {mounting_position} driver service",
                default_node_port_range_start,
            ),
        }

    def _load_ros_parameters_from_configmap(self, kubernetes_api, namespace: str, configmap_name: str, file_name: str) -> dict:
        """Loads the ROS parameters of a service from a ROS parameter file template stored in a ConfigMap

        Args:
            kubernetes_api: Kubernetes API wrapper used to read ConfigMaps.
            namespace (str): Kubernetes namespace containing the ConfigMap.
            configmap_name (str): Name of the ConfigMap containing the ROS parameter file template.
            file_name (str): File name of the ROS parameter file template within the ConfigMap.
        Returns:
            dict: The 'ros__parameters' of the ROS parameter file template
        """
        configmap = kubernetes_api.read_namespaced_configmap(configmap_name=configmap_name, namespace=namespace)
        if configmap is None:
            raise ValueError(f"ROS parameter file template ConfigMap '{configmap_name}' not found in namespace '{namespace}'")

        ros_param_file_template_content = (configmap.data or {}).get(file_name)
        if ros_param_file_template_content is None:
            raise ValueError(f"ConfigMap '{configmap_name}' does not contain the ROS parameter file template '{file_name}'")

        ros_param_file_template = yaml.safe_load(ros_param_file_template_content)
        for node_config in (ros_param_file_template or {}).values():
            if isinstance(node_config, dict) and isinstance(node_config.get("ros__parameters"), dict):
                return node_config["ros__parameters"]

        raise ValueError(
            f"ROS parameter file template '{file_name}' of ConfigMap '{configmap_name}' "
            "does not contain a 'ros__parameters' entry"
        )

    def generate_helm_releases(
        self,
        namespace: Optional[str] = "default",
        kubernetes_api=None,
        application_manager_helm_release_tag: Optional[str] = None,
    ) -> list[HelmRelease]:
        """Generates the Helm release configurations for the ITS services of the RITA Perception On-Demand application

        Args:
            namespace (str, optional): Kubernetes namespace to deploy the Helm release to. Defaults to "default".
            kubernetes_api: Kubernetes API wrapper used to read ConfigMaps.
            application_manager_helm_release_tag (Optional[str]): Tag for the Helm release
        Returns:
            list[HelmRelease]: Helm releases for the Point Cloud Object Detection and Ouster Lidar Driver services
        """
        if kubernetes_api is None:
            raise ValueError("kubernetes_api is required")

        # Load ROS parameter file templates from ConfigMaps: Specific fields of the templates are overwritten
        pcod_ros_parameters_template = self._load_ros_parameters_from_configmap(
            kubernetes_api,
            namespace,
            self.pcod["configmap_ros_param_file_template"],
            self.pcod["file_name_ros_param_file_template"],
        )
        ouster_ros_parameters_templates = {
            mounting_position: self._load_ros_parameters_from_configmap(
                kubernetes_api,
                namespace,
                ouster_lidar["configmap_ros_param_file_template"],
                ouster_lidar["file_name_ros_param_file_template"],
            )
            for mounting_position, ouster_lidar in self.ouster_lidars.items()
        }

        helm_releases: list[HelmRelease] = []
        for profile_index, srisu_profile in enumerate(self.app.rita_perception_on_demand_app.srisu_profile_ids):
            k8s_node_identifier = NodeIdentifier(
                node_name="", node_label_key=self.k8s_node_label_key, node_label_value=srisu_profile
            )
            release_name_prefix = f"rita-perception-on-demand-{k8s_node_identifier.resolved_value}"

            # Point Cloud Object Detection service, inferring on the Triton server of the same SRISU
            triton_server_hostname = f"triton-server-{k8s_node_identifier.resolved_value}"
            triton_server_port = "8001"
            pcod_ros_parameters = dict(pcod_ros_parameters_template)
            if self.pcod["model_repository"]:
                pcod_ros_parameters["prediction.model_repository"] = self.pcod["model_repository"]
            if srisu_profile in self.srisu_profile_ids_intersection:
                pcod_ros_parameters["output.frame"] = "intersection"
            elif srisu_profile in self.srisu_profile_ids_roundabout:
                pcod_ros_parameters["output.frame"] = "roundabout"
            helm_releases.append(
                self.point_cloud_object_detection_service.generate_helm_release(
                    k8s_node_identifier=k8s_node_identifier,
                    namespace=namespace,
                    point_cloud_topic=self.pcod["point_cloud_topic"],
                    ml_models_volume_claim_name=self.pcod["ml_models_volume_claim_name"],
                    ml_models_target_mount_path=self.pcod["ml_models_target_mount_path"],
                    ros_node_name=self.pcod["ros_node_name"],
                    object_list_topic=self.pcod["object_list_topic"],
                    triton_server_hostname=triton_server_hostname,
                    triton_server_port=triton_server_port,
                    release_name=f"{release_name_prefix}-{self.point_cloud_object_detection_service.short_name}",
                    application_manager_helm_release_tag=application_manager_helm_release_tag,
                    ros_namespace=self.pcod["ros_namespace"],
                    ros_parameters=pcod_ros_parameters,
                )
            )

            # Ouster Lidar Driver services, each occupying two consecutive node ports per SRISU
            for mounting_position, ouster_lidar in self.ouster_lidars.items():
                helm_releases.append(
                    self.ouster_lidar_driver_service.generate_helm_release(
                        k8s_node_identifier=k8s_node_identifier,
                        namespace=namespace,
                        lidar_port=ouster_lidar["node_port_range_start"] + 2 * profile_index,
                        imu_port=ouster_lidar["node_port_range_start"] + 2 * profile_index + 1,
                        ros_node_name=ouster_lidar["ros_node_name"],
                        k8s_resource_name=f"ouster-lidar-{mounting_position}-{k8s_node_identifier.resolved_value}",
                        release_name=f"{release_name_prefix}-{self.ouster_lidar_driver_service.short_name}-{mounting_position}",
                        application_manager_helm_release_tag=application_manager_helm_release_tag,
                        ros_namespace=ouster_lidar["ros_namespace"],
                        ros_parameters=ouster_ros_parameters_templates[mounting_position],
                    )
                )

        return helm_releases
