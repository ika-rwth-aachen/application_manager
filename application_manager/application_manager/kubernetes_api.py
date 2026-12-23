#!/usr/bin/env python3

# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

import asyncio
import os
import time
from dataclasses import dataclass
from functools import partial
from typing import Optional

from application_manager.deployment_models import (
    CustomResourceDeployment,
    PodCommandExecutionManifest,
)
from application_manager.feedback import ApplicationManagerFeedback
from application_manager.utils import multiple_replace
from kubernetes import client, config
from kubernetes.client.exceptions import ApiException
from kubernetes.stream import stream
from rclpy.impl.rcutils_logger import RcutilsLogger

# Cluster configuration file used by kubectl if the environment variable KUBECONFIG is not set
DEFAULT_KUBECONFIG = os.path.join("~", ".kube", "config")


def load_cluster_config(cluster_config: str = "") -> tuple[str, Optional[str]]:
    """Loads the first available Kubernetes cluster configuration.

    Order (as in controller-runtime): the given cluster configuration file, the file(s) in the environment variable
    KUBECONFIG, the in-cluster configuration (service account of the pod, inside a Kubernetes pod) and ~/.kube/config.
    An explicitly given configuration which cannot be loaded is an error (no fallback to the next one).

    Args:
        cluster_config (str, optional): Path to a cluster configuration file (absolute or relative to the current
            working directory, '~' is expanded). Defaults to "", i.e., the next available configuration is used.

    Returns:
        tuple[str, Optional[str]]: Description of the loaded cluster configuration (e.g. for logging) and the loaded
            cluster configuration file for Helm (None for KUBECONFIG, which Helm reads itself, and for the in-cluster
            configuration)

    Raises:
        config.ConfigException: If no cluster configuration is found or it cannot be loaded.
    """
    default_kubeconfig = os.path.expanduser(DEFAULT_KUBECONFIG)
    file = None
    if cluster_config:
        file = os.path.abspath(os.path.expanduser(cluster_config))
        source = f"cluster configuration file '{file}' (parameter 'cluster_config')"
        if not os.path.isfile(file):
            raise config.ConfigException(f"Missing {source}")
        load = partial(config.load_kube_config, config_file=file)
    elif os.environ.get("KUBECONFIG"):
        # may contain several files (separated as in PATH), which are merged as by kubectl
        source = f"cluster configuration file '{os.environ['KUBECONFIG']}' (environment variable KUBECONFIG)"
        load = partial(config.load_kube_config, config_file=os.environ["KUBECONFIG"])
    elif "KUBERNETES_SERVICE_HOST" in os.environ and "KUBERNETES_SERVICE_PORT" in os.environ:
        source = "in-cluster configuration (service account of the pod)"
        load = config.load_incluster_config
    elif os.path.isfile(default_kubeconfig):
        file = default_kubeconfig
        source = f"cluster configuration file '{file}'"
        load = partial(config.load_kube_config, config_file=file)
    else:
        raise config.ConfigException(
            "No cluster configuration found: neither parameter 'cluster_config' nor environment variable KUBECONFIG "
            f"set, not running in a Kubernetes pod, and no file '{default_kubeconfig}'"
        )
    try:
        load()
    except Exception as e:
        raise config.ConfigException(f"Failed to load {source}: {e}") from e
    return source, file


@dataclass(slots=True)
class NodeIdentifier:
    """Identifier of a Kubernetes node: its name or a node label

    Attributes:
        node_name (str): Name of the node
        node_label_key (str, optional): Key of the node label identifying the node
        node_label_value (str, optional): Value of the node label identifying the node
    """

    node_name: str
    node_label_key: Optional[str] = None
    node_label_value: Optional[str] = None

    @property
    def resolved_value(self) -> str:
        """The node label if available, otherwise the node name"""
        if self.node_label_value and self.node_label_key:
            return multiple_replace(self.node_label_value, {"_": "-", "/": "-", ".": "-"})
        return self.node_name

    def get_placement(self) -> dict:
        """Returns the placement of a pod on the node

        The placement is a node selector of the node label if available, otherwise the node name.

        Returns:
            dict: {'node_selector': {<key>: <value>}} or {'node_name': <name>} (arguments of
                'build_openadservice_values')
        """
        if self.node_label_key and self.node_label_value:
            return {"node_selector": {self.node_label_key: self.node_label_value}}
        return {"node_name": self.node_name}


class KubernetesAPI:
    """Interface to the Kubernetes API for Custom Resources, ConfigMaps, Secrets, pods, and nodes"""

    def __init__(self, logger: RcutilsLogger, cluster_config: str = "") -> None:
        """Initializes the KubernetesAPI object with the first available cluster configuration (see 'load_cluster_config')

        Args:
            logger (RcutilsLogger): Logger instance
            cluster_config (str, optional): Path to a cluster configuration file. Defaults to "", i.e., the environment
                variable KUBECONFIG, the in-cluster configuration or ~/.kube/config is used.

        Raises:
            config.ConfigException: If no cluster configuration is found or it cannot be loaded.
        """
        self.logger = logger
        self.cluster_config_source, self.cluster_config_file = load_cluster_config(cluster_config)
        self.client_core_api = client.CoreV1Api()
        self.custom_object = client.CustomObjectsApi()

    def read_namespaced_configmap(
        self,
        configmap_name: str,
        namespace: Optional[str] = "default",
    ) -> client.V1ConfigMap:
        """Reads a ConfigMap from a namespace

        Args:
            configmap_name (str): Name of the ConfigMap
            namespace (str, optional): Namespace where the ConfigMap resides. Defaults to "default"
        Returns:
            client.V1ConfigMap: ConfigMap object, or None if it does not exist or could not be read. A missing
                ConfigMap is not logged here, since the caller knows whether it is an error.
        """
        try:
            configmap = self.client_core_api.read_namespaced_config_map(configmap_name, namespace)
        except client.exceptions.ApiException as e:
            if e.status != 404:
                self.logger.error(f"Failed to read ConfigMap '{configmap_name}' in namespace '{namespace}': {e}")
            return None
        return configmap

    def read_namespaced_secret(
        self,
        secret_name: str,
        namespace: Optional[str] = "default",
    ) -> client.V1Secret:
        """Reads a secret from a namespace

        Args:
            secret_name (str): Name of the secret
            namespace (str, optional): Namespace where the secret resides. Defaults to "default"
        Returns:
            client.V1Secret: Secret object, or None if it does not exist or could not be read. A missing Secret is
                not logged here, since the caller knows whether it is an error.
        """
        try:
            secret = self.client_core_api.read_namespaced_secret(secret_name, namespace)
        except client.exceptions.ApiException as e:
            if e.status != 404:
                self.logger.error(f"Failed to read Secret '{secret_name}' in namespace '{namespace}': {e}")
            return None
        return secret

    async def deploy_custom_resources_concurrently(
        self,
        cr_deployments: list[CustomResourceDeployment],
    ) -> list[ApplicationManagerFeedback]:
        """Deploys Custom Resources concurrently

        Args:
            cr_deployments (list[CustomResourceDeployment]): Custom resources to be deployed
        Returns:
            list[ApplicationManagerFeedback]: Feedback messages if the deployment was successful or not
        """
        feedback_list: list[ApplicationManagerFeedback] = []
        # Deploy all Custom Resources concurrently
        coroutines_deploy = [self.deploy_custom_resource_with_feedback(cr_deployment) for cr_deployment in cr_deployments]
        feedback_list = await asyncio.gather(*coroutines_deploy)
        return feedback_list

    async def deploy_custom_resource_with_feedback(
        self,
        custom_resource_deployment: CustomResourceDeployment,
    ) -> ApplicationManagerFeedback:
        """Deploys a Custom Resource and returns a feedback message

        Args:
            custom_resource_deployment (CustomResourceDeployment): Custom resource to be deployed
        Returns:
            ApplicationManagerFeedback: Feedback messages if the deployment was successful or not
        """
        # Human-readable label used in all messages, e.g. 'ObjectFusion "object-fusion-xyz"'
        cr_kind = custom_resource_deployment.body.get("kind", "Custom Resource")
        cr_label = f'{cr_kind} "{custom_resource_deployment.name}"'
        feedback = ApplicationManagerFeedback(message=f"No update was made to {cr_label}", operation_succeeded=False)
        # Details for the evaluation: the operation and the generation and resource version of the Custom Resource
        # after it, which relate the change to the reconciliation by the operator (generation in its log lines)
        start_wall_time_ns = time.time_ns()
        operation = "failed"
        response = None
        try:
            response = self.update_custom_resource(
                group=custom_resource_deployment.group,
                version=custom_resource_deployment.version,
                namespace=custom_resource_deployment.namespace,
                plural=custom_resource_deployment.plural,
                name=custom_resource_deployment.name,
                body=custom_resource_deployment.body,
            )
            self.logger.debug(f"Update response for {cr_label}: {response}")
            feedback.message = f"Successfully updated {cr_label}"
            feedback.operation_succeeded = True
            operation = "updated"
        except ApiException as api_e:
            if api_e.status == 404 and not custom_resource_deployment.create_if_missing:
                # Custom Resource does not exist (anymore), e.g., in case of shutdown: nothing to update
                feedback.message = f"{cr_label} does not exist. Nothing to update."
                feedback.operation_succeeded = True
                operation = "not_found"
                self.logger.info(feedback.message)
            elif api_e.status == 404:
                try:  # Custom Resource does not exist yet. Create it
                    response = self.create_custom_resource(
                        group=custom_resource_deployment.group,
                        version=custom_resource_deployment.version,
                        namespace=custom_resource_deployment.namespace,
                        plural=custom_resource_deployment.plural,
                        body=custom_resource_deployment.body,
                    )
                    self.logger.debug(f"Create response for {cr_label}: {response}")
                    feedback.message = f"Successfully created {cr_label}"
                    feedback.operation_succeeded = True
                    operation = "created"
                except Exception as e:
                    feedback.message = f"Deployment of {cr_label} was unsuccessful: {e}"
                    feedback.operation_succeeded = False
                    self.logger.error(feedback.message)
            else:
                feedback.message = f"Failed to update {cr_label}. API error: {api_e}"
                feedback.operation_succeeded = False
                self.logger.error(feedback.message)
        except Exception as e:
            feedback.message = f"Deployment of {cr_label} was unsuccessful: {e}"
            feedback.operation_succeeded = False
            self.logger.error(feedback.message)
        wall_time_ns = time.time_ns()
        metadata = (response.get("metadata") or {}) if isinstance(response, dict) else {}
        feedback.details = {
            "kind": cr_kind,
            "plural": custom_resource_deployment.plural,
            "name": custom_resource_deployment.name,
            "namespace": custom_resource_deployment.namespace,
            "operation": operation,
            "generation": metadata.get("generation"),
            "resource_version": metadata.get("resourceVersion"),
            "start_wall_time_ns": start_wall_time_ns,
            "duration_s": round((wall_time_ns - start_wall_time_ns) * 1e-9, 6),
            "wall_time_ns": wall_time_ns,
        }
        return feedback

    def create_custom_resource(
        self,
        group: str,
        version: str,
        namespace: str,
        plural: str,
        body: dict,
    ) -> object:
        """Creates a custom resource in a namespace

        Args:
            group (str): Group of the custom resource
            version (str): Version of the custom resource
            namespace (str): Namespace where the custom resource resides
            plural (str): Plural name of the custom resource
            body (dict): Body of the custom resource
        Returns:
            object: Created custom resource object
        """
        return self.custom_object.create_namespaced_custom_object(
            group=group, version=version, namespace=namespace, plural=plural, body=body
        )

    def update_custom_resource(
        self,
        group: str,
        version: str,
        namespace: str,
        plural: str,
        name: str,
        body: dict,
    ) -> object:
        """Updates a custom resource in a namespace

        Args:
            group (str): Group of the custom resource
            version (str): Version of the custom resource
            namespace (str): Namespace where the custom resource resides
            plural (str): Plural name of the custom resource
            name (str): Name of the custom resource
            body (dict): Body of the custom resource
        Returns:
            object: Updated custom resource object
        """
        return self.custom_object.patch_namespaced_custom_object(
            group=group, version=version, namespace=namespace, plural=plural, name=name, body=body
        )

    async def execute_pod_commands_concurrently(
        self,
        pod_command_execution_manifests: list[PodCommandExecutionManifest],
    ) -> list[ApplicationManagerFeedback]:
        """Executes commands in specified Pods concurrently

        Args:
            pod_command_execution_manifests (list[PodCommandExecutionManifest]): Commands to be
                executed in the Pods
        Returns:
            list[ApplicationManagerFeedback]: Feedback messages if the command execution was
                successful or not
        """
        feedback_list: list[ApplicationManagerFeedback] = []
        # Execute all commands per pod concurrently
        coroutines_execute = [
            self.execute_commands_in_pod_with_feedback(pod_command_execution_manifest)
            for pod_command_execution_manifest in pod_command_execution_manifests
        ]
        feedback_list = await asyncio.gather(*coroutines_execute)
        return feedback_list

    async def execute_commands_in_pod_with_feedback(
        self,
        pod_command_execution_manifest: PodCommandExecutionManifest,
    ) -> ApplicationManagerFeedback:
        """Executes commands in a specified Pod and returns a feedback message

        Args:
            pod_command_execution_manifest (PodCommandExecutionManifest): Manifest containing command
                execution details
        Returns:
            ApplicationManagerFeedback: Feedback message if the command execution was successful or not
        """
        feedback = ApplicationManagerFeedback(message="No command was executed in the Pod", operation_succeeded=False)
        try:
            response = self.execute_command_in_pod(
                pod_name=pod_command_execution_manifest.pod_name,
                namespace=pod_command_execution_manifest.namespace,
                command=pod_command_execution_manifest.command,
            )
            feedback.message = (
                f'Successfully executed command "{pod_command_execution_manifest.command}" '
                f'in Pod "{pod_command_execution_manifest.pod_name}". Response: {response}'
            )
            feedback.operation_succeeded = True
            self.logger.info(feedback.message)
        except Exception as e:
            feedback.message = (
                f'Failed to execute command "{pod_command_execution_manifest.command}" '
                f'in Pod "{pod_command_execution_manifest.pod_name}". Error: {e}'
            )
            feedback.operation_succeeded = False
            self.logger.error(feedback.message)
        return feedback

    def execute_command_in_pod(
        self,
        pod_name: str,
        namespace: str,
        command: list[str],
    ) -> tuple[int, str, str]:
        """Executes a command in a pod

        Args:
            pod_name (str): Name of the pod
            namespace (str): Namespace where the pod resides
            command (list[str]): Command to be executed in the pod
        Returns:
            tuple[int, str, str]: Tuple containing the return code, standard output and standard
                error of the executed command
        """
        resp = stream(
            self.client_core_api.connect_get_namespaced_pod_exec,
            pod_name,
            namespace,
            command=command,
            stderr=True,
            stdin=False,
            stdout=True,
            tty=False,
        )
        return resp

    def list_pods(self, namespace: Optional[str] = "default") -> list[client.V1Pod]:
        """Lists all pods in a namespace

        Args:
            namespace (str, optional): Namespace to list the pods from. Defaults to "default"
        Returns:
            list[client.V1Pod]: List of pods in the namespace
        """
        pod_list = self.client_core_api.list_namespaced_pod(namespace)
        return pod_list.items

    def get_node_gpu_info(self, target_name: str) -> dict:
        """Gets GPU information of a node

        Args:
            target_name (str): Name of the target
        Returns:
            dict: GPU information of the node
        """
        try:
            node = self.client_core_api.read_node(self.get_node_name_by_pod_prefix(target_name))
            gpu_info = {
                "gpu_product": node.metadata.labels.get("nvidia.com/gpu.product", "Unknown"),
                "gpu_family": node.metadata.labels.get("nvidia.com/gpu.family", "Unknown"),
                "compute_capability": (
                    f"{node.metadata.labels.get('nvidia.com/gpu.compute.major', 'Unknown')}"
                    f".{node.metadata.labels.get('nvidia.com/gpu.compute.minor', 'Unknown')}"
                ),
            }
            return gpu_info
        except client.exceptions.ApiException as e:
            self.logger.error(f"Failed to fetch GPU info of the node of target '{target_name}': {e}")
            return {}

    def get_node_label(self, node_name: str, label_key: str) -> Optional[str]:
        """Gets the value of a label on a node

        Args:
            node_name (str): Name of the node
            label_key (str): Label key to look up
        Returns:
            Optional[str]: Label value, or None if the node or label was not found
        """
        try:
            node = self.client_core_api.read_node(node_name)
            return node.metadata.labels.get(label_key)
        except client.exceptions.ApiException as e:
            self.logger.error(f"Failed to fetch label '{label_key}' of node '{node_name}': {e}")
            return None

    def get_node_name_by_label(self, label_key: str, label_value: str) -> Optional[str]:
        """Gets the name of the node matching a given label key/value pair

        Args:
            label_key (str): Label key to look up
            label_value (str): Label value to match
        Returns:
            Optional[str]: Name of the matching node, or None if no node matches
        """
        try:
            nodes = self.client_core_api.list_node(label_selector=f"{label_key}={label_value}").items
            if not nodes:
                self.logger.warning(f"No node found with label '{label_key}={label_value}'.")
                return None
            return nodes[0].metadata.name
        except client.exceptions.ApiException as e:
            self.logger.error(f"Failed to fetch node with label '{label_key}={label_value}': {e}")
            return None

    def get_node_name_by_pod_prefix(self, pod_name_prefix: str, namespace: Optional[str] = "default") -> Optional[str]:
        """Gets the name of the node running a pod whose name starts with a given prefix

        Args:
            pod_name_prefix (str): Prefix the pod's name must start with
            namespace (str, optional): Namespace to search the pod in. Defaults to "default"
        Returns:
            Optional[str]: Name of the node the pod is running on, or None if no matching pod was found
        """
        for pod in self.list_pods(namespace):
            if pod.metadata.name.startswith(pod_name_prefix):
                return pod.spec.node_name
        return None
