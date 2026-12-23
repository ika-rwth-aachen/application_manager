# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

from typing import Optional, TYPE_CHECKING

import rclpy
from application_manager.application_registry_interface import ApplicationRegistryInterface
from application_manager.connections.connection import BaseConnection
from application_manager.deployment_models import CustomResourceDeployment, HelmRelease
from application_manager.utils import (
    build_chart_entry,
    build_openadservice_values,
    build_requests,
    build_ros_config_literal_string,
)
from application_manager_interfaces.msg import Connection

if TYPE_CHECKING:
    from application_manager.application_manager import ApplicationManagerNode


class MQTTConnection(BaseConnection):
    """MQTT Connection: bridges ROS topics from a source node to a target node via an MQTT broker

    The source MQTT client bridges the source topics to the MQTT broker on the broker node, the target MQTT client
    bridges them back to ROS as the target topics. A dedicated Connection is deployed as Helm releases of the MQTT
    clients, a shared Connection as Custom Resource 'MqttConnection', which keeps the requests of all requesters.

    Attributes:
        k8s_node_label_key (str): Key of the Kubernetes node label identifying the source and the target node of the
            Connection (node selector of the MQTT clients)
        already_bridged_topics (list[str]): Topics already bridged by the initial deployment, skipped by the clients
        broker_configs (dict[str, dict]): Host ('host') and port ('port') of the MQTT broker per broker node
        broker_node_id (str): Node of the MQTT broker selected for the Connection the MQTT Connection is set up for
    """

    def __init__(self) -> None:
        """Constructor"""
        super().__init__()

        self.connection_type = "TYPE_MQTT"
        self.default_chart = "oci://ghcr.io/ika-rwth-aachen/mqtt_client/helm/mqtt-client"

        self.k8s_node_label_key = "node_id"
        self.already_bridged_topics: list[str] = []
        self.broker_configs: dict[str, dict] = {}
        self.broker_node_id = ""

    def load_parameters(self, application_manager_node: "ApplicationManagerNode", k8s_node_label_key: str = "") -> None:
        """Declares and loads parameters used for the MQTT Connections

        They apply to all MQTT Connections, independent of the application requesting them.

        Args:
            application_manager_node (ApplicationManagerNode): ROS node instance of the Application Manager
            k8s_node_label_key (str): Default of the node label key of the MQTT clients (global parameter
                'k8s_node_label_key' of the Application Manager). If empty, the default is 'node_id'.
        """
        self.k8s_node_label_key = application_manager_node.declare_and_load_parameter(
            "connections.mqtt.k8s_node_label_key",
            rclpy.Parameter.Type.STRING,
            "Key of the Kubernetes node label identifying the source and the target node of the Connections (node "
            "selector of the MQTT clients)",
            k8s_node_label_key or "node_id",
        )
        self.already_bridged_topics = application_manager_node.declare_and_load_parameter(
            "connections.mqtt.already_bridged_topics",
            rclpy.Parameter.Type.STRING_ARRAY,
            "Topics already bridged by the initial deployment, which the MQTT clients of the Connections skip",
            [],
        )
        broker_nodes = application_manager_node.declare_and_load_parameter(
            "connections.mqtt.broker_nodes",
            rclpy.Parameter.Type.STRING_ARRAY,
            "Kubernetes nodes running an MQTT broker, with host and port in 'connections.mqtt.brokers.<node>'",
            [],
        )
        self.broker_configs = {
            node: {
                "host": application_manager_node.declare_and_load_parameter(
                    f"connections.mqtt.brokers.{node}.host",
                    rclpy.Parameter.Type.STRING,
                    f"IP address or hostname of the MQTT broker on node {node}",
                    is_required=True,
                ),
                "port": application_manager_node.declare_and_load_parameter(
                    f"connections.mqtt.brokers.{node}.port",
                    rclpy.Parameter.Type.INTEGER,
                    f"Port of the MQTT broker on node {node}",
                    is_required=True,
                ),
            }
            for node in broker_nodes
        }

    def setup(
        self,
        connection: Connection,
        ros_middleware_implementation: str,
        zenoh_router_port: int,
        application_registry_interface: Optional[ApplicationRegistryInterface] = None,
    ) -> None:
        """Sets up the MQTT Connection for a Connection and selects its MQTT broker

        Args:
            connection (Connection): Connection from application_manager_interfaces
            ros_middleware_implementation (str): ROS middleware implementation of the MQTT clients
            zenoh_router_port (int): Port of the Zenoh routers of the nodes, used with RMW Zenoh.
            application_registry_interface (ApplicationRegistryInterface, optional): Application registry interface
                content. Defaults to the previously set (or empty) registry if None.
        Raises:
            ValueError: If no MQTT broker is found for the Connection, see 'select_broker_node'
        """
        super().setup(connection, application_registry_interface)
        self.broker_node_id = self.select_broker_node(connection)
        self.rmw_implementation = ros_middleware_implementation
        self.zenoh_router_port = zenoh_router_port

        self.chart_ref, self.chart_version = self.application_registry_interface.get_chart_and_version(
            self.default_chart, self.connection_type
        )
        self.container_image, self.image_pull_policy = self.application_registry_interface.get_container_image_and_pull_policy(
            self.connection_type
        )

    def select_broker_node(self, connection: Connection) -> str:
        """Selects the node of the MQTT broker for a Connection among the broker nodes

        The cases are checked in this order:
            Case 1: Only one MQTT broker is configured
            Case 2: The MQTT broker is specified in the Connection ('broker_node_id')
            Case 3: An MQTT broker is running on the target node
            Case 4: An MQTT broker is running on the source node

        Args:
            connection (Connection): Connection from application_manager_interfaces
        Returns:
            str: Node ID of the MQTT broker
        Raises:
            ValueError: If no case applies, e.g., if no MQTT broker is configured
        """
        broker_nodes = list(self.broker_configs)
        if len(broker_nodes) == 1:
            return broker_nodes[0]
        for node_id in (connection.broker_node_id, connection.target_node_id, connection.source_node_id):
            if node_id in broker_nodes:
                return node_id
        raise ValueError(
            f"No MQTT broker found for Connection '{connection.id}': neither the specified broker node "
            f"'{connection.broker_node_id}' nor the target node '{connection.target_node_id}' nor the source node "
            f"'{connection.source_node_id}' is one of the MQTT broker nodes {broker_nodes} (parameter "
            "'connections.mqtt.broker_nodes')."
        )

    def get_bridged_topics(self) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
        """Returns the topics bridged by the MQTT Connection as explicit pairs of ROS and MQTT topic

        The source client bridges ROS topics to the MQTT broker ('ros2mqtt'), the target client bridges MQTT topics
        back to ROS ('mqtt2ros'). The MQTT topic of the ROS topic '<topic>' is 'mqtt<topic>'. Topics already bridged
        by the initial deployment (parameter 'connections.mqtt.already_bridged_topics') are skipped.

        Returns:
            tuple[list[dict[str, str]], list[dict[str, str]]]: Topic pairs ({'rosTopic': ..., 'mqttTopic': ...}) of
                the source client ('ros2mqtt') and of the target client ('mqtt2ros')
        """
        ros2mqtt = [
            {"rosTopic": topic, "mqttTopic": f"mqtt{topic}"}
            for topic in self.connection.source_topics
            if topic not in self.already_bridged_topics
        ]
        mqtt2ros = [
            {"rosTopic": topic, "mqttTopic": f"mqtt{topic}"}
            for topic in self.connection.target_topics
            if topic not in self.already_bridged_topics
        ]
        return ros2mqtt, mqtt2ros

    @staticmethod
    def build_bridge_config_ros2mqtt(topic_pairs: list[dict[str, str]]) -> dict:
        """Builds the bridge configuration of the source client (ROS parameter 'bridge' of the 'mqtt_client')

        Args:
            topic_pairs (list[dict[str, str]]): Topic pairs ({'rosTopic': ..., 'mqttTopic': ...}) to be bridged
        Returns:
            dict: Bridge configuration bridging the ROS topics to the MQTT broker
        """
        return {
            "ros2mqtt": {
                "ros_topics": [pair["rosTopic"] for pair in topic_pairs],
                **{pair["rosTopic"]: {"mqtt_topic": pair["mqttTopic"]} for pair in topic_pairs},
            }
        }

    @staticmethod
    def build_bridge_config_mqtt2ros(topic_pairs: list[dict[str, str]]) -> dict:
        """Builds the bridge configuration of the target client (ROS parameter 'bridge' of the 'mqtt_client')

        Args:
            topic_pairs (list[dict[str, str]]): Topic pairs ({'rosTopic': ..., 'mqttTopic': ...}) to be bridged
        Returns:
            dict: Bridge configuration bridging the MQTT topics from the MQTT broker to ROS
        """
        return {
            "mqtt2ros": {
                "mqtt_topics": [pair["mqttTopic"] for pair in topic_pairs],
                **{pair["mqttTopic"]: {"ros_topic": pair["rosTopic"]} for pair in topic_pairs},
            }
        }

    def generate_helm_values(self) -> dict[str, dict]:
        """Generates the configuration of MQTT Connection, i.e., the Helm values of the source and the target MQTT client

        The Helm values are those of the chart 'mqtt-client'. The Helm values of a client are empty if there is nothing
        to bridge in its direction.

        Returns:
            dict: Helm values of the source ('sourceClient') and the target MQTT client ('targetClient')
        """
        ros2mqtt, mqtt2ros = self.get_bridged_topics()
        return {
            "sourceClient": (
                self.generate_client_helm_values(
                    "source", self.connection.source_node_id, self.build_bridge_config_ros2mqtt(ros2mqtt)
                )
                if ros2mqtt
                else {}
            ),
            "targetClient": (
                self.generate_client_helm_values(
                    "target", self.connection.target_node_id, self.build_bridge_config_mqtt2ros(mqtt2ros)
                )
                if mqtt2ros
                else {}
            ),
        }

    def generate_client_helm_values(
        self,
        direction: str,
        node_id: str,
        bridge_config: Optional[dict],
    ) -> dict:
        """Generates the Helm values of one MQTT client (chart 'mqtt-client') of the MQTT Connection

        Args:
            direction (str): Direction of the client ('source' or 'target'), used in its names
            node_id (str): Node ID of the node the client is deployed to
            bridge_config (dict, optional): Bridge configuration of the client ('ros2mqtt' or 'mqtt2ros'). If None,
                the ROS parameter 'bridge' is omitted (e.g., to be set by the MQTT Connection operator).
        Returns:
            dict: Helm values of the MQTT client
        """
        ros_node_name = f"mqtt_{self.connection_id}_{direction}".replace("-", "_")
        broker_config = self.broker_configs[self.broker_node_id]
        ros_parameters = {
            "broker": {"host": broker_config["host"], "port": broker_config["port"]},
            "bridge": bridge_config,
            "client": {"id": f"mqtt-{self.connection_id}-{direction}"},
        }
        if bridge_config is None:
            ros_parameters.pop("bridge")
        return build_openadservice_values(
            name=f"mqtt-{self.connection_id}-{direction}",
            labels={"tag": self.label_tag},
            rmw_implementation=self.rmw_implementation,
            # the client connects to the Zenoh router of its node (source or target node)
            zenoh_router_node_id=node_id,
            zenoh_router_port=self.zenoh_router_port,
            env={"NAME": ros_node_name},
            node_selector={self.k8s_node_label_key: node_id},
            image=self.container_image,
            image_pull_policy=self.image_pull_policy,
            ros_param_file_data=build_ros_config_literal_string(
                ros_node_name=ros_node_name,
                ros_namespace="",
                ros_parameters=ros_parameters,
            ),
        )

    def generate_helm_releases(
        self,
        namespace: str,
        application_manager_helm_release_tag: Optional[str] = None,
    ) -> list[HelmRelease]:
        """Generates the Helm releases for the MQTT Connection

        One release of the chart 'mqtt-client' is generated per MQTT client (source and target). A client is only
        deployed if there is something to bridge in its direction.

        Args:
            namespace (str): Kubernetes namespace to deploy the Helm releases to
            application_manager_helm_release_tag (str, optional): Tag for the application manager Helm releases
        Returns:
            list[HelmRelease]: Helm releases for the MQTT Connection (empty if there is nothing to bridge)
        """
        config_mqtt = self.generate_helm_values()

        release_name_prefix = f"mqtt-connection-{self.connection_id}"
        if application_manager_helm_release_tag:
            release_name_prefix = f"{application_manager_helm_release_tag}-{release_name_prefix}"
        return [
            HelmRelease(
                chart_ref=self.chart_ref,
                chart_version=self.chart_version,
                config_dict=config_mqtt[client_key],
                namespace=namespace,
                release_name=f"{release_name_prefix}-{release_suffix}",
            )
            for client_key, release_suffix in (("sourceClient", "source"), ("targetClient", "target"))
            if config_mqtt[client_key]
        ]

    def generate_custom_resource(
        self,
        shutdown: bool,
        deployment_request_id: str,
        namespace: str = "default",
    ) -> CustomResourceDeployment:
        """Generates the Custom Resource of the shared Connection

        The Custom Resource is applied as JSON merge patch, so that the requests of other requesters and
        DeploymentRequests are kept. In case of shutdown, only the requests are withdrawn.

        Args:
            shutdown (bool): Whether to withdraw the requests instead of requesting the Connection
            deployment_request_id (str): ID of the DeploymentRequest (part of the request keys)
            namespace (str, optional): Namespace where the Connection is to be deployed to.
        Returns:
            CustomResourceDeployment: Configuration of Custom Resource for the Connection
        """
        # Each request contains the topic pairs to be bridged for it. The MQTT Connection operator bridges the topics
        # of all requests, so that requests with different topics (e.g., of different applications) do not overwrite
        # each other.
        ros2mqtt, mqtt2ros = self.get_bridged_topics()
        config = {
            "requests": build_requests(
                self.connection.requester_ids,
                deployment_request_id,
                request={"ros2mqtt": ros2mqtt, "mqtt2ros": mqtt2ros},
                withdraw=shutdown,
            )
        }
        if not shutdown:
            # Chart of the MQTT clients and Helm values of the source and target MQTT client without the bridged topics
            # (ROS parameter 'bridge'), which are set by the MQTT Connection operator. The operator deploys each client
            # with bridged topics as a separate Helm release.
            config["charts"] = {self.connection_type: build_chart_entry(self.chart_ref, self.chart_version)}
            config["sourceClient"] = self.generate_client_helm_values("source", self.connection.source_node_id, None)
            config["targetClient"] = self.generate_client_helm_values("target", self.connection.target_node_id, None)

        # Get config for Custom Resource for the Connection
        cr_name = f"mqtt-connection-{self.connection_id}"
        body_custom_resource = {
            "apiVersion": "ika.rwth-aachen.de/v1",
            "kind": "MqttConnection",
            "metadata": {
                "name": cr_name,
                "labels": {
                    "name": cr_name,
                    "tag": self.label_tag,
                },
            },
            "spec": config,
        }
        return CustomResourceDeployment(
            group="ika.rwth-aachen.de",
            version="v1",
            namespace=namespace,
            plural="mqttconnections",
            name=cr_name,
            body=body_custom_resource,
            create_if_missing=not shutdown,
        )
