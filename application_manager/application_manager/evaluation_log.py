#!/usr/bin/env python3

# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

"""Structured log lines for the evaluation of the application management.

Each line consists of the prefix '[EVAL]' and one JSON object on the same line, e.g.:

    [EVAL] {"event": "am_goal_received", "deployment_request_id": "intersection/cooperative-perception-planning", ...,
            "wall_time_ns": 1796217191254413371}

The key 'event' names the point in the processing chain, 'wall_time_ns' is the time of the event (system clock, ns
since the epoch). The format is the same as the '[EVAL]' lines of the event detector rules, so that one parser reads
the logs of all components: strip the ANSI color codes, take the text after '[EVAL] ' and parse it as JSON.
"""

import json
import time
import uuid
from typing import Any

from application_manager_interfaces.action import DeploymentRequest

EVAL_PREFIX = "[EVAL]"


def format_eval_line(event: str, **fields: Any) -> str:
    """Formats a structured log line for the evaluation

    Args:
        event (str): Name of the event, e.g., 'am_goal_received'
        **fields (Any): Further keys of the JSON object. 'wall_time_ns' defaults to the current system time.
    Returns:
        str: Log line '[EVAL] {"event": ..., ..., "wall_time_ns": ...}'
    """
    record = {"event": event, **fields}
    record.setdefault("wall_time_ns", time.time_ns())
    return f"{EVAL_PREFIX} {json.dumps(record, default=str)}"


def log_eval(logger, event: str, **fields: Any) -> None:
    """Logs a structured log line for the evaluation at level INFO (see 'format_eval_line')

    Args:
        logger: Logger of the ROS node
        event (str): Name of the event
        **fields (Any): Further keys of the JSON object
    """
    logger.info(format_eval_line(event, **fields))


def get_goal_id(goal_handle) -> str:
    """Returns the ID of an action goal as UUID string

    Args:
        goal_handle (rclpy.action.server.ServerGoalHandle): Handle of the action goal
    Returns:
        str: Goal ID, e.g., '0b1f...-...'
    """
    return str(uuid.UUID(bytes=bytes(goal_handle.goal_id.uuid)))


def get_requester_ids(deployment_request: DeploymentRequest.Goal) -> list[str]:
    """Returns the IDs of all requesters of a DeploymentRequest, i.e., of its applications and Connections

    The IDs are returned without duplicates, in the order of their first occurrence.

    Args:
        deployment_request (DeploymentRequest.Goal): Deployment request
    Returns:
        list[str]: Requester IDs
    """
    requester_ids = []
    for app in deployment_request.apps:
        # Application-specific data: one field per application type, only the field of the type is filled
        for field_name in app.get_fields_and_field_types():
            requester_ids.extend(getattr(getattr(app, field_name), "requester_ids", None) or [])
    for connection in deployment_request.connections:
        requester_ids.extend(connection.requester_ids)
    return list(dict.fromkeys(requester_ids))


def get_request_keys(custom_resource_body: dict) -> tuple[list[str], list[str]]:
    """Returns the request keys which a Custom Resource body sets and withdraws

    The body is applied as JSON merge patch on 'spec.requests': null withdraws a request.

    Args:
        custom_resource_body (dict): Body of the Custom Resource
    Returns:
        tuple[list[str], list[str]]: Sorted request keys which are set and which are withdrawn
    """
    requests = (custom_resource_body.get("spec") or {}).get("requests") or {}
    return (
        sorted(key for key, request in requests.items() if request is not None),
        sorted(key for key, request in requests.items() if request is None),
    )
