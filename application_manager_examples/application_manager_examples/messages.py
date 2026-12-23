# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

"""Builders of the topics and Connections of the deployment requests"""

from typing import Optional

from application_manager_interfaces.msg import Connection, Topic


def build_topic(topic_name: str, source_node_id: str, topic_type: str = "") -> Topic:
    """Builds a topic of an application

    Args:
        topic_name (str): Name of the topic
        source_node_id (str): Node publishing the topic
        topic_type (str, optional): Type of the topic, e.g., 'perception_msgs__EgoData'
    Returns:
        Topic: Topic
    """
    topic = Topic()
    topic.topic_name = topic_name
    topic.type = topic_type
    topic.source_node_id = source_node_id
    return topic


def build_mqtt_connection(
    connection_id: str,
    source_node_id: str,
    target_node_id: str,
    topic_names: list[str],
    broker_node_id: str = "",
    requester_ids: Optional[list[str]] = None,
) -> Connection:
    """Builds an MQTT Connection bridging topics from a source node to a target node under the same names

    Args:
        connection_id (str): ID of the Connection
        source_node_id (str): Node publishing the topics
        target_node_id (str): Node the topics are bridged to
        topic_names (list[str]): Bridged topics
        broker_node_id (str, optional): Node running the MQTT broker, empty to let the Application Manager select it
        requester_ids (list[str], optional): Requesters of a shared Connection, None for a dedicated Connection
    Returns:
        Connection: Connection
    """
    connection = Connection()
    connection.id = connection_id
    connection.type = Connection.TYPE_MQTT
    connection.broker_node_id = broker_node_id
    connection.requester_ids = list(requester_ids or [])
    connection.source_node_id = source_node_id
    connection.target_node_id = target_node_id
    connection.source_topics = list(topic_names)
    connection.target_topics = list(topic_names)
    return connection
