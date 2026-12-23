#!/usr/bin/env python3

# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

import os
from dataclasses import dataclass
from typing import Optional

import mlflow
from mlflow import MlflowClient
from mlflow.deployments import get_deploy_client
from packaging import version


@dataclass(slots=True)
class ModelInfo:
    """Information about an ML model

    Attributes:
        name (str): Name of the model
        version (str): Version of the model
        checkpoint (str, optional): Checkpoint of the model
        description (str, optional): Description of the model
    """

    name: str
    version: str
    checkpoint: Optional[str] = None
    description: Optional[str] = None


class MLflowAPI:
    """Interface to the MLflow model registry and to the deployment of its models on a Triton server"""

    def __init__(self, uri_model_registry: str, repo_password: str) -> None:
        """Initializes the MLflowAPI object

        Args:
            uri_model_registry (str): URI for the model registry
            repo_password (str): Password for the model repository
        """
        mlflow.set_tracking_uri(uri_model_registry)
        os.environ["MLFLOW_TRACKING_TOKEN"] = repo_password
        self.client = MlflowClient()
        self.deploy_client = None

    def get_latest_semantic_versions(self, model_name: str) -> list[str]:
        """Fetches the latest semantic versions of a model from the MLflow model registry

        Args:
            model_name (str): Name of the model in the registry
        Returns:
            list[str]: Sorted list of latest semantic versions
        """
        latest_versions = self.client.get_registered_model(model_name).latest_versions
        return sorted(latest_versions, key=lambda v: version.parse(v.version))

    def get_model_version_by_semantic_version(self, model_name: str, model_version: str) -> str:
        """Fetches a specific model version object by its semantic version

        Args:
            model_name (str): Name of the model in the registry
            model_version (str): Semantic version of the model
        Returns:
            ModelVersion: The requested model version object
        """
        return self.client.get_model_version_by_alias(model_name, model_version)

    def get_tags_of_model_version(self, model_version: str) -> dict:
        """Fetches the tags of a specific model version

        Args:
            model_name (str): Name of the model in the registry
            model_version (str): Semantic version of the model
        Returns:
            dict: Tags associated with the model version
        """
        return self.client.get_run(model_version.run_id).data.tags

    def create_triton_deploy_client(
        self,
        ml_model_deployment_target: str,
        triton_server_port: int,
    ) -> None:
        """Creates a Triton deployment client

        Args:
            ml_model_deployment_target (str): Deployment target URI
            triton_server_port (int): Port of the Triton server's HTTP API
        """
        os.environ["TRITON_URL"] = f"{ml_model_deployment_target}:{triton_server_port}"
        self.deploy_client = get_deploy_client("triton")

    def create_triton_deployment(self, model_name: str, mlflow_model_version: str) -> None:
        """Creates a Triton deployment for a specific model version

        Args:
            model_name (str): Name of the model in the registry
            mlflow_model_version (str): The model version number
        """
        self.deploy_client.create_deployment(
            name=model_name, model_uri=f"models:/{model_name}/{mlflow_model_version}", flavor="triton"
        )
