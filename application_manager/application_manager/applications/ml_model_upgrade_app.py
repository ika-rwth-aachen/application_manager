# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

import os
import shutil
import subprocess
import threading
from typing import Optional, TYPE_CHECKING

import rclpy
import requests
import yaml
from application_manager.application_registry_interface import ApplicationRegistryInterface
from application_manager.applications.application import BaseApplication
from application_manager.applications.shadow_mode_detection_eval_app import ShadowModeDetectionEvalApp
from application_manager.deployment_models import HelmRelease
from application_manager.kubernetes_api import KubernetesAPI, NodeIdentifier
from application_manager.mlflow_api import MLflowAPI, ModelInfo
from application_manager.services.point_cloud_object_detection_service import PointCloudObjectDetectionService
from application_manager.utils import get_ros_param_configmap_name, multiple_replace, rfc1123_name
from application_manager_interfaces.msg import Application

if TYPE_CHECKING:
    from application_manager.application_manager import ApplicationManagerNode

MODEL_REPO_IO_TIMEOUT_SEC = 15  # Timeout for blocking filesystem access to the model repository path


class MLModelUpgradeApp(BaseApplication):
    """ML Model Upgrade application: deploys a model from MLflow to Triton servers and upgrades the ML ITS service to it

    The model version compatible with the GPUs of the deployment targets (Triton servers) is loaded into them from the
    shared model repository. The ML ITS service (currently Point Cloud Object Detection) is then upgraded according to
    the upgrade strategy: "Dynamic Reconfiguration" reconfigures the baseline ITS service to use the new model, "Shadow
    Mode" deploys a 'shadow' ITS service with the new model next to the baseline and compares both via the Shadow Mode
    Detection Evaluation application. The application also unloads models and uninstalls the deployments of the
    upgrade strategy. The deployed models and Helm releases are tracked in the model bookkeeping.
    """

    def __init__(
        self,
        point_cloud_object_detection_service: PointCloudObjectDetectionService,
    ) -> None:
        """Constructor

        Args:
            point_cloud_object_detection_service (PointCloudObjectDetectionService): Shared Point Cloud Object
                Detection service instance
        """
        super().__init__()

        self.app_type = "TYPE_ML_MODEL_UPGRADE"
        self.point_cloud_object_detection_service = point_cloud_object_detection_service
        self._model_repo_initialized = False

    def _run_with_timeout(self, func, timeout: float = MODEL_REPO_IO_TIMEOUT_SEC):
        """Runs a blocking function with a bounded timeout

        The function's thread cannot be killed if it hangs (e.g. on an unresponsive network mount), so on
        timeout it is abandoned as a daemon thread and a TimeoutError is raised for the caller to handle.

        Args:
            func (Callable): Blocking, argument-less function to run
            timeout (float): Timeout in seconds
        Returns:
            Any: The return value of the function
        Raises:
            TimeoutError: If the function does not return within the timeout. Exceptions raised by the function
                are re-raised.
        """
        result = {}
        error = {}

        def target():
            try:
                result["value"] = func()
            except Exception as e:
                error["exception"] = e

        thread = threading.Thread(target=target, daemon=True)
        thread.start()
        thread.join(timeout)
        if thread.is_alive():
            raise TimeoutError(
                f"Timed out after {timeout}s accessing model repository path '{self.model_repo_path}'. "
                "The underlying storage may be unavailable."
            )
        if "exception" in error:
            raise error["exception"]
        return result.get("value")

    def load_parameters(self, application_manager_node: "ApplicationManagerNode", k8s_node_label_key: str = "") -> None:
        """Declares and loads parameters used for the application

        Args:
            application_manager_node (ApplicationManagerNode): ROS node instance of the Application Manager
            k8s_node_label_key (str): Default of the target node label key of the application (global parameter
                'k8s_node_label_key' of the Application Manager). If empty, the default is empty (node names).
        """
        self.logger = application_manager_node.get_logger()

        self.model_repo_path = application_manager_node.declare_and_load_parameter(
            "applications.ml_model_upgrade.model_repo_path",
            rclpy.Parameter.Type.STRING,
            "Local directory where ML models are staged for deployment: used as the Triton model repository "
            "(TRITON_MODEL_REPO) and to store the model bookkeeping file.",
            "",
        )
        self.ml_models_volume_claim_name = application_manager_node.declare_and_load_parameter(
            "applications.ml_model_upgrade.ml_models_volume_claim_name",
            rclpy.Parameter.Type.STRING,
            "Name of the PersistentVolumeClaim providing the ML model repository volume mounted into deployments.",
            "persistent-volume-claim-ml-models",
        )
        self.target_k8s_node_label_key = application_manager_node.declare_and_load_parameter(
            "applications.ml_model_upgrade.target_k8s_node_label_key",
            rclpy.Parameter.Type.STRING,
            "Key of the Kubernetes node label used to look up the deployment profile of a ML model deployment target. "
            "If left empty, the node name is used as the deployment target identifier instead.",
            k8s_node_label_key,
        )
        self.baseline_its_service_name_prefix = application_manager_node.declare_and_load_parameter(
            "applications.ml_model_upgrade.baseline_its_service_name_prefix",
            rclpy.Parameter.Type.STRING,
            "Name prefix of the baseline ITS service deployment on the deployment target's node (its name without "
            "the node suffix), used to find its pod, whose Triton server (env 'TRITON_SERVER_URL') must be the "
            "deployment target, and in Shadow Mode its ConfigMap with the ROS parameters "
            "('<prefix>-<node>-params-yml'), from which the 'shadow' ROS node's configuration is derived.",
            "point-cloud-object-detection",
        )
        self.triton_server_port = application_manager_node.declare_and_load_parameter(
            "applications.ml_model_upgrade.triton_server_port",
            rclpy.Parameter.Type.INTEGER,
            "Port of the Triton Inference Server's HTTP API, used to load/unload models and manage deployments.",
            8000,
        )

        # Parameters for the Dynamic Reconfiguration upgrade strategy
        self.strategy_dynamic_reconfiguration_ros_node_name = application_manager_node.declare_and_load_parameter(
            "applications.ml_model_upgrade.strategy_dynamic_reconfiguration.ros_node_name",
            rclpy.Parameter.Type.STRING,
            "Name of the target ROS node to be dynamically reconfigured.",
            "point_cloud_object_detection",
        )
        self.strategy_dynamic_reconfiguration_ros_namespace = application_manager_node.declare_and_load_parameter(
            "applications.ml_model_upgrade.strategy_dynamic_reconfiguration.ros_namespace",
            rclpy.Parameter.Type.STRING,
            "ROS namespace of the target ROS node to be dynamically reconfigured.",
            "perception",
        )

        # Parameters for the Shadow Mode upgrade strategy
        self.strategy_shadow_mode_ros_node_name = application_manager_node.declare_and_load_parameter(
            "applications.ml_model_upgrade.strategy_shadow_mode.ros_node_name",
            rclpy.Parameter.Type.STRING,
            "Name of the 'shadow' ROS node to be deployed.",
            "point_cloud_object_detection_shadow",
        )
        self.strategy_shadow_mode_ros_namespace = application_manager_node.declare_and_load_parameter(
            "applications.ml_model_upgrade.strategy_shadow_mode.ros_namespace",
            rclpy.Parameter.Type.STRING,
            "ROS namespace for the 'shadow' ROS node to be deployed.",
            "perception",
        )
        self.strategy_shadow_mode_pcod_point_cloud_topic = application_manager_node.declare_and_load_parameter(
            "applications.ml_model_upgrade.strategy_shadow_mode.its_service_point_cloud_object_detection.point_cloud_topic",
            rclpy.Parameter.Type.STRING,
            "Topic the 'shadow' Point Cloud Object Detection node subscribes to for input point clouds.",
            "/drivers/point_cloud_fusion/points",
        )
        self.strategy_shadow_mode_pcod_shadow_object_list_topic = application_manager_node.declare_and_load_parameter(
            "applications.ml_model_upgrade.strategy_shadow_mode.its_service_point_cloud_object_detection.shadow_object_list_topic",  # noqa: E501
            rclpy.Parameter.Type.STRING,
            "Topic the 'shadow' Point Cloud Object Detection node publishes its object list to.",
            "/perception/point_cloud_object_detection_shadow/object_list",
        )
        self.pcod_baseline_object_list_topic = application_manager_node.declare_and_load_parameter(
            "applications.ml_model_upgrade.strategy_shadow_mode.its_service_point_cloud_object_detection.baseline_object_list_topic",  # noqa: E501
            rclpy.Parameter.Type.STRING,
            "Topic the baseline Point Cloud Object Detection node publishes its object list to.",
            "/perception/point_cloud_object_detection/object_list",
        )

    def setup(
        self,
        ml_model_upgrade_app: Application,
        shadow_mode_detection_eval_app: ShadowModeDetectionEvalApp,
        kubernetes_api: KubernetesAPI,
        mlflow_api: MLflowAPI,
        ros_middleware_implementation: str,
        zenoh_router_port: int,
        application_registry_interface: Optional[ApplicationRegistryInterface] = None,
        image_pull_secret: Optional[str] = None,
    ) -> None:
        """Sets up the ML Model Upgrade application

        Args:
            ml_model_upgrade_app (Application): Application from application_manager_interfaces
            shadow_mode_detection_eval_app (ShadowModeDetectionEvalApp): Shadow Mode Detection Evaluation
                application instance
            kubernetes_api (KubernetesAPI): Kubernetes API object
            mlflow_api (MLflowAPI): MLflow API object
            ros_middleware_implementation (str): RMW implementation used in the system
            zenoh_router_port (int): Port of the Zenoh routers of the nodes, used with RMW Zenoh.
            application_registry_interface (ApplicationRegistryInterface, optional): Application registry
                interface content. Defaults to an empty registry if None.
            image_pull_secret (str, optional): Name of the Kubernetes secret used for pulling container
                images from the application registry. Defaults to None.
        """
        super().setup(application_registry_interface, image_pull_secret)
        self.app = ml_model_upgrade_app
        self.shadow_mode_detection_eval_app = shadow_mode_detection_eval_app
        self.k8s_api = kubernetes_api
        self.mlflow_api = mlflow_api
        self.rmw_implementation = ros_middleware_implementation
        self.zenoh_router_port = zenoh_router_port

        if self.app.ml_model_upgrade_app.triton_based:
            os.environ["TRITON_MODEL_REPO"] = self.model_repo_path
        else:
            # Non-Triton based setup can be added here, model will be downloaded to model_repo_path
            raise ValueError("Non-Triton based ML model deployment is not yet implemented.")

        self.model_upgrade_strategy = self.app.ml_model_upgrade_app.upgrade_strategy
        self.model_name = self.app.ml_model_upgrade_app.model_name
        self.model_version = self.app.ml_model_upgrade_app.model_version
        self.model_tags = self.app.ml_model_upgrade_app.model_tags

        if self.app.ml_model_upgrade_app.ml_its_service_type == self.app.ml_model_upgrade_app.TYPE_POINT_CLOUD_OBJECT_DETECTION:
            self.point_cloud_object_detection_service.setup(
                ros_middleware_implementation=self.rmw_implementation,
                zenoh_router_port=self.zenoh_router_port,
                application_registry_interface=self.application_registry_interface,
                image_pull_secret=self.image_pull_secret,
            )
            self.ml_its_service_type = self.point_cloud_object_detection_service.app_type
            self.its_service_baseline_topic = self.pcod_baseline_object_list_topic
            self.its_service_shadow_topic = self.strategy_shadow_mode_pcod_shadow_object_list_topic
        else:
            raise ValueError(
                f"ML ITS service type '{self.app.ml_model_upgrade_app.ml_its_service_type}' is not supported "
                "by the Application Manager."
            )

        self.model_bookkeeping_path = os.path.join(self.model_repo_path, "model_bookkeeping.yaml")

        # Create the model repository path if it does not exist (once per node lifetime)
        if not self._model_repo_initialized:

            def _init_model_repo():
                os.makedirs(self.model_repo_path, exist_ok=True)

            self._run_with_timeout(_init_model_repo)
            self._model_repo_initialized = True

        # Load model bookkeeping content if file exists. Create an empty file if it does not exist.
        def _load_bookkeeping():
            if not os.path.exists(self.model_bookkeeping_path):
                with open(self.model_bookkeeping_path, "w") as f:
                    yaml.dump({}, f)
            with open(self.model_bookkeeping_path, "r") as f:
                self.model_bookkeeping = yaml.safe_load(f) or {}
            if not isinstance(self.model_bookkeeping, dict):
                self.model_bookkeeping = {}

        self._run_with_timeout(_load_bookkeeping)

        # Setup the Shadow Mode Detection Evaluation application if the upgrade strategy is Shadow Mode
        if self.app.ml_model_upgrade_app.upgrade_strategy == self.app.ml_model_upgrade_app.STRATEGY_SHADOW_MODE:
            self.shadow_mode_detection_eval_app.setup(
                kubernetes_api=self.k8s_api,
                ros_middleware_implementation=self.rmw_implementation,
                zenoh_router_port=self.zenoh_router_port,
                application_registry_interface=self.application_registry_interface,
                image_pull_secret=self.image_pull_secret,
            )

    def _check_gpu_compatibility(self, version, model_tags: dict, gpu_info: dict) -> bool:
        """Checks whether a model version matches the required tags and is compatible with the target's GPU

        A model version is rejected right away if it does not carry all tags requested in the deployment
        request. GPU compatibility is then decided by the model's "optimization_scope" tag:
            - "gpu_specific": the model's "gpu_product" tag must match the target GPU's product.
            - "compute_capability_specific": the model's "compute_capability" tag must match the target's.
            - "general": the model carries no GPU restrictions and is always compatible.
            - anything else (including a missing tag): the model is treated as incompatible.
        Args:
            version: MLflow model version object
            model_tags (dict): Tags of the model
            gpu_info (dict): Information of the GPU
        Returns:
            bool: True if the model is compatible with the GPU, False otherwise
        """

        # Check if all required tags match
        if self.model_tags:
            for model_tag in self.model_tags:
                if model_tags.get(model_tag.key) != model_tag.value:
                    return False
            matched_tags = {model_tag.key: model_tag.value for model_tag in self.model_tags}
            self.logger.info(
                f"Found model version '{version.version}' with run ID '{version.run_id}' "
                f"matching tags '{matched_tags}'. GPU compatibility will be checked next."
            )
        else:
            self.logger.info(
                f"Found model version '{version.version}' with run ID '{version.run_id}' "
                "without any required tags. GPU compatibility will be checked next."
            )

        # Check GPU compatibility
        model_gpu_product = model_tags.get("gpu_product")
        model_compute_capability = model_tags.get("compute_capability")
        model_optimization_scope = model_tags.get("optimization_scope")

        # Switch case for GPU compatibility checks
        match model_optimization_scope:
            case "gpu_specific":
                if model_gpu_product == gpu_info.get("gpu_product", ""):
                    self.logger.info(f"Model is compatible: exact GPU product match " f"(gpu_product: '{model_gpu_product}')")
                    self.model_run_id = version.run_id
                    self.mlflow_model_version = version.version
                    return True
                else:
                    self.logger.info(
                        f"Model version '{version.version}' not compatible with GPU " f"(gpu_product: '{model_gpu_product}')"
                    )
                    return False
            case "compute_capability_specific":
                if model_compute_capability == gpu_info.get("compute_capability", ""):
                    self.logger.info(
                        f"Model is compatible: compute capability match " f"(compute_capability: '{model_compute_capability}')"
                    )
                    self.model_run_id = version.run_id
                    self.mlflow_model_version = version.version
                    return True
                else:
                    self.logger.info(
                        f"Model version {version.version} not compatible with GPU "
                        f"(compute_capability: '{model_compute_capability}')"
                    )
                    return False
            case "general":
                self.logger.info("Model is compatible: general model (no GPU restrictions)")
                self.model_run_id = version.run_id
                self.mlflow_model_version = version.version
                return True
            case _:
                self.logger.info(
                    f"Model version {version.version} not compatible with GPU "
                    f"(gpu_product: '{model_gpu_product}', "
                    f"compute_capability: '{model_compute_capability}')"
                )
                return False

    def _resolve_model_for_target(self, ml_model_deployment_target: str) -> dict:
        """Determines the model version to deploy to a deployment target

        The requested version is chosen if given and compatible with the target's GPU, otherwise the newest compatible
        one.

        Args:
            ml_model_deployment_target (str): Deployment target, the Kubernetes service of its Triton server
        Returns:
            dict: Semantic version ('model_version'), run ID ('run_id') and MLflow model version
                ('mlflow_model_version') of the model to deploy
        """
        gpu_info = self.k8s_api.get_node_gpu_info(ml_model_deployment_target)
        self.logger.info(
            f"GPU info for Triton server at " f"'{ml_model_deployment_target}:{self.triton_server_port}': {gpu_info}"
        )

        # Reset model_version before search for next deployment target model
        self.model_version = self.app.ml_model_upgrade_app.model_version

        # If a specific or latest model version is demanded, check for GPU compatibility
        model_found = False
        if self.model_version:
            if self.app.ml_model_upgrade_app.model_version == "latest":
                latest_version = self.mlflow_api.get_latest_semantic_versions(self.model_name)[-1]
                self.model_version = latest_version.aliases[0]
            version = self.mlflow_api.get_model_version_by_semantic_version(self.model_name, self.model_version)
            model_tags = self.mlflow_api.get_tags_of_model_version(version)
            model_found = self._check_gpu_compatibility(version, model_tags, gpu_info)

        # Fallback if the model was not compatible or no version was specified, checks all versions
        # for GPU compatibility from latest to oldest
        if not model_found:
            latest_versions = self.mlflow_api.get_latest_semantic_versions(self.model_name)
            for model in reversed(latest_versions):
                version = self.mlflow_api.get_model_version_by_semantic_version(self.model_name, model.version)
                model_tags = self.mlflow_api.get_tags_of_model_version(version)
                model_found = self._check_gpu_compatibility(version, model_tags, gpu_info)
                if model_found:
                    break

        # Raise Error if no compatible model was found
        if not model_found:
            raise ValueError(
                f"No model found for {self.model_name} matching tags " f"{self.model_tags} and compatible with GPU {gpu_info}"
            )

        return {
            "model_version": self.model_version,
            "run_id": self.model_run_id,
            "mlflow_model_version": self.mlflow_model_version,
        }

    @staticmethod
    def _read_deployed_run_id(model_dir: str) -> Optional[str]:
        """Reads the run ID of the model whose files are in a directory of the model repository

        Args:
            model_dir (str): Directory of the model in the model repository
        Returns:
            Optional[str]: Run ID in the model's 'MLmodel' file. None if the directory or its 'MLmodel' file is
                missing or the file has no run ID, e.g. after an incomplete download.
        Raises:
            RuntimeError: If the file cannot be read for another reason than its absence, e.g. an I/O error of the
                network volume of the model repository. The state of the model files is then unknown: they must
                not be treated as stale, since they may be intact and loaded by Triton servers.
        """
        try:
            with open(os.path.join(model_dir, "MLmodel"), "r") as f:
                mlmodel = yaml.safe_load(f)
        except FileNotFoundError:
            return None
        except yaml.YAMLError:
            return None
        except OSError as e:
            raise RuntimeError(
                f"Could not read the model files in '{model_dir}' ({e}). Their state is unknown, so the model is "
                "neither unloaded nor redeployed."
            ) from e
        return mlmodel.get("run_id") if isinstance(mlmodel, dict) else None

    def _clear_model_dir(self, model_dir: str) -> None:
        """Removes a directory of the model repository, if it exists

        Args:
            model_dir (str): Directory of the model in the model repository
        Raises:
            RuntimeError: If the directory cannot be removed
        """
        # Unlike os.path.isdir(), os.lstat() raises I/O errors instead of reporting the directory as missing
        try:
            os.lstat(model_dir)
        except FileNotFoundError:
            return

        self.logger.info(f"Removing stale model directory '{model_dir}'")
        try:
            shutil.rmtree(model_dir)
        except FileNotFoundError:
            pass
        except OSError as e:
            # rmtree can hit transient I/O errors on the NFS model volume; try rm -rf before giving up.
            self.logger.warning(f"Removing '{model_dir}' failed ({e}), retrying with 'rm -rf'")
            result = subprocess.run(["rm", "-rf", model_dir], capture_output=True, text=True)
            if result.returncode != 0:
                raise RuntimeError(
                    f"Could not remove stale model directory '{model_dir}': 'rm -rf' failed with exit status "
                    f"{result.returncode}: {result.stderr.strip()}"
                ) from e

    def _update_model_bookkeeping(self, ml_model_deployment_target: str, model: dict) -> None:
        """Records the model deployed to a deployment target, with the status implied by the upgrade strategy

        Args:
            ml_model_deployment_target (str): Deployment target, the Kubernetes service of its Triton server
            model (dict): Model deployed to the target, as returned by _resolve_model_for_target()
        """
        service_bookkeeping = self.model_bookkeeping.setdefault(self.ml_its_service_type, {})
        model_entry = service_bookkeeping.setdefault(f"{self.model_name}", {"ml_model_deployment_targets": {}})
        model_targets = model_entry.setdefault("ml_model_deployment_targets", {})
        model_targets[ml_model_deployment_target] = {"run_id": model["run_id"], "version": model["model_version"]}

        if self.model_upgrade_strategy == self.app.ml_model_upgrade_app.STRATEGY_DYNAMIC_RECONFIGURATION:
            for model_data in service_bookkeeping.values():
                deployment_targets = model_data.get("ml_model_deployment_targets", {})
                target_entry = deployment_targets.get(ml_model_deployment_target)
                if isinstance(target_entry, dict) and target_entry.get("status") == "active":
                    target_entry["status"] = "loaded"
            model_targets[ml_model_deployment_target]["status"] = "active"
        elif self.model_upgrade_strategy == self.app.ml_model_upgrade_app.STRATEGY_SHADOW_MODE:
            model_targets[ml_model_deployment_target]["status"] = "shadow"
        # More upgrade strategies can be implemented here
        else:
            raise ValueError(f"Unknown upgrade strategy: {self.model_upgrade_strategy}")

        with open(self.model_bookkeeping_path, "w") as f:
            yaml.dump(self.model_bookkeeping, f)

    def deploy_models(self) -> None:
        """Deploys the model to each deployment target using the MLflow API

        All deployment targets (Triton servers) share the model repository, and thus the one directory of the
        model in it. Hence, the GPU-compatible model version is first determined for every target (the requested
        version if given and compatible, otherwise the newest compatible one): all targets must get the same
        version. Then, the model directory is checked once and reconciled against the targets' state, which
        yields three cases:
            1. Model files missing from the model repository or belonging to another version: unload the model
               from the targets that have it loaded, clear the directory, download the model once and load it
               into every target.
            2. Model files present with the correct version but not loaded by a target: load them into it.
            3. Model files present with the correct version and already loaded by a target: nothing to do.
        If the model files cannot be read, e.g. due to an I/O error of the network volume, the deployment is
        aborted before any model is unloaded or removed, since the files may be intact.
        Finally, the model bookkeeping is updated with the status implied by the upgrade strategy.
        """
        if not self.app.ml_model_upgrade_app.triton_based:
            # Non-Triton enabled deployment for ML Models to be implemented here
            raise ValueError("Non-Triton based ML model deployment is not yet implemented.")

        ml_model_deployment_targets = list(self.app.ml_model_upgrade_app.ml_model_deployment_targets)
        if not ml_model_deployment_targets:
            return

        # Determine the model version of every target before changing anything
        target_models = {target: self._resolve_model_for_target(target) for target in ml_model_deployment_targets}
        run_ids = {target: model["run_id"] for target, model in target_models.items()}
        if len(set(run_ids.values())) > 1:
            raise ValueError(
                f"The deployment targets need different versions of model '{self.model_name}' (run IDs per "
                f"target: {run_ids}), but share its directory in the model repository '{self.model_repo_path}', "
                "which can only hold one version of it."
            )
        run_id = run_ids[ml_model_deployment_targets[0]]

        # Check once whether the files of this model version are in the shared model repository: verified via the
        # "run_id" in the file "MLmodel" against the run_id of the desired model version in the registry
        model_dir = os.path.join(self.model_repo_path, self.model_name)
        deployed_run_id = self._run_with_timeout(lambda: self._read_deployed_run_id(model_dir))
        model_on_disk = deployed_run_id == run_id

        # Query the Triton servers whether they have this model loaded
        model_ready_in_triton = {
            target: requests.get(f"http://{target}:{self.triton_server_port}/v2/models/{self.model_name}/ready").status_code
            == 200
            for target in ml_model_deployment_targets
        }

        if not model_on_disk:
            # Model files are missing, or don't match the expected version: (re-)fetch them from MLflow. The Triton
            # servers that have this model loaded (possibly the mismatched version) unload it first.
            self.logger.info(
                f"Model files in '{model_dir}' are missing or belong to another version (run ID "
                f"'{deployed_run_id}'), deploying the version with run ID '{run_id}'"
            )
            for target in ml_model_deployment_targets:
                if model_ready_in_triton[target]:
                    self.logger.info(
                        f"Unloading model '{self.model_name}' from Triton server at "
                        f"'{target}:{self.triton_server_port}' before redeploying"
                    )
                    response = requests.post(
                        f"http://{target}:{self.triton_server_port}/v2/repository/models/{self.model_name}/unload"
                    )
                    response.raise_for_status()
                    model_ready_in_triton[target] = False

            # Clear the directory containing the model with the mismatched version before downloading the new one
            self._run_with_timeout(lambda: self._clear_model_dir(model_dir))

        for target in ml_model_deployment_targets:
            model = target_models[target]
            if not model_on_disk:
                # Download the model into the shared model repository, only once: the deployment loads it into
                # this target, the remaining targets load the downloaded files
                self.logger.info(
                    f"Deploying model '{self.model_name}' with run ID '{run_id}' to Triton server at "
                    f"'{target}:{self.triton_server_port}'"
                )
                self.mlflow_api.create_triton_deploy_client(target, self.triton_server_port)
                self.mlflow_api.create_triton_deployment(self.model_name, model["mlflow_model_version"])
                model_on_disk = True
            elif not model_ready_in_triton[target]:
                # Model files already present on disk with the correct version. Load them on Triton server.
                self.logger.info(
                    f"Model '{self.model_name}' with run ID '{run_id}' already present in model repository, "
                    f"loading into Triton server at '{target}:{self.triton_server_port}'"
                )
                response = requests.post(f"http://{target}:{self.triton_server_port}/v2/repository/models/{self.model_name}/load")
                response.raise_for_status()
            else:
                # Model already present on disk with the correct version and already loaded in Triton
                self.logger.info(
                    f"Model '{self.model_name}' with run ID '{run_id}' already loaded in Triton server at "
                    f"'{target}:{self.triton_server_port}'"
                )

            self._update_model_bookkeeping(target, model)

    def unload_models(self) -> None:
        """Unloads the model from the Triton Server on specified deployment targets

        Targets already marked as 'unloaded' in model bookkeeping are skipped, and targets marked as
        'active' or 'shadow' are left untouched since the model is still in use there. For the remaining
        targets, the model is unloaded directly via the Triton server's HTTP repository API.
        """
        service_bookkeeping = self.model_bookkeeping.get(self.ml_its_service_type, {})
        model_entry = service_bookkeeping.get(self.model_name, {})
        model_targets = model_entry.get("ml_model_deployment_targets", {})

        for ml_model_deployment_target in self.app.ml_model_upgrade_app.ml_model_deployment_targets:
            target_entry = model_targets.get(ml_model_deployment_target)
            target_status = target_entry.get("status") if isinstance(target_entry, dict) else target_entry

            if target_status == "unloaded":
                self.logger.info(
                    f"Model '{self.model_name}' already unloaded on Triton server at "
                    f"'{ml_model_deployment_target}:{self.triton_server_port}'"
                )
                continue
            if target_status in ["active", "shadow"]:
                self.logger.warning(f"Model '{self.model_name}' is actively used by an app. Unloading is not possible.")
                continue
            # Query Triton server whether it has this model loaded
            response = requests.get(
                f"http://{ml_model_deployment_target}:{self.triton_server_port}/v2/models/{self.model_name}/ready"
            )
            if response.status_code != 200:
                # Model is not loaded on Triton server
                self.logger.info(
                    f"Model '{self.model_name}' already not loaded on Triton server at "
                    f"'{ml_model_deployment_target}:{self.triton_server_port}'"
                )
            else:
                # Unload the model from Triton server
                response = requests.post(
                    f"http://{ml_model_deployment_target}:{self.triton_server_port}/v2/repository/models/{self.model_name}/unload"
                )
                response.raise_for_status()
                self.logger.info(
                    f"Unloaded model '{self.model_name}' from Triton server at "
                    f"'{ml_model_deployment_target}:{self.triton_server_port}'"
                )

            # Update model bookkeeping
            service_bookkeeping = self.model_bookkeeping.setdefault(self.ml_its_service_type, {})
            model_entry = service_bookkeeping.setdefault(self.model_name, {"ml_model_deployment_targets": {}})
            model_targets = model_entry.setdefault("ml_model_deployment_targets", {})
            existing_target_entry = model_targets.get(ml_model_deployment_target)
            if not isinstance(existing_target_entry, dict):
                existing_target_entry = {}
            existing_target_entry["status"] = "unloaded"
            model_targets[ml_model_deployment_target] = existing_target_entry

            with open(self.model_bookkeeping_path, "w") as f:
                yaml.dump(self.model_bookkeeping, f)

    def uninstall_upgrade_strategy(self) -> list[str]:
        """Returns a list of Helm releases to uninstall based on the upgrade strategy and updates model bookkeeping

        Returns:
            list[str]: List of Helm releases to uninstall
        """
        releases_to_uninstall = []
        if self.model_upgrade_strategy == self.app.ml_model_upgrade_app.STRATEGY_SHADOW_MODE:
            service_bookkeeping = self.model_bookkeeping.get(self.ml_its_service_type, {})
            for ml_model_deployment_target in self.app.ml_model_upgrade_app.ml_model_deployment_targets:

                # Find the shadow mode entry, collect its previously installed Helm releases
                # for uninstallation and update the entries status to "loaded"
                for model_data in service_bookkeeping.values():
                    deployment_targets = model_data.get("ml_model_deployment_targets", {})
                    target_entry = deployment_targets.get(ml_model_deployment_target)
                    if isinstance(target_entry, dict) and target_entry.get("status") == "shadow":
                        releases_to_uninstall.extend(target_entry.pop("helm_releases", []))
                        target_entry.pop("helm_release_revisions", None)
                        target_entry["status"] = "loaded"

            # Only uninstall the shared Helm release once no deployment target is left in Shadow Mode
            still_in_shadow_mode = any(
                isinstance(target_entry, dict) and target_entry.get("status") == "shadow"
                for model_data in service_bookkeeping.values()
                for target_entry in model_data.get("ml_model_deployment_targets", {}).values()
            )
            if not still_in_shadow_mode:
                shared_release = self.model_bookkeeping.get("_shared_helm_releases", {}).pop(self.ml_its_service_type, None)
                if shared_release:
                    releases_to_uninstall.append(shared_release)

            # Reset the local revision counter for each uninstalled release
            release_revision_counts = self.model_bookkeeping.get("_helm_release_revision_counts", {})
            for release_name in releases_to_uninstall:
                release_revision_counts.pop(release_name, None)

            self.logger.info(
                "Uninstallation of the Shadow Mode Upgrade strategy. "
                f"Uninstalling the following Helm releases: {releases_to_uninstall}"
            )

            with open(self.model_bookkeeping_path, "w") as f:
                yaml.dump(self.model_bookkeeping, f)
        else:
            # Uninstall strategy for other upgrade strategies can be added here
            raise ValueError(
                f"Uninstallation of the upgrade strategy '{self.model_upgrade_strategy}' "
                "is not supported by the Application Manager."
            )
        return releases_to_uninstall

    def _find_baseline_model_info(
        self,
        k8s_node_identifier: NodeIdentifier,
        namespace: str,
        ml_model_deployment_target: str,
    ) -> ModelInfo:
        """Determines the identity of the model currently running as the baseline for a given deployment target

        The name is read from the live ConfigMap of the baseline ITS service deployment, which reflects the actual
        Kubernetes state and is therefore accurate even across Application Manager restarts. The version is looked
        up in the model bookkeeping on a best-effort basis: the bookkeeping file in the model repository persists
        across restarts (loaded in setup()), but only records the models deployed by the Application Manager.

        Args:
            k8s_node_identifier (NodeIdentifier): The Kubernetes node identifier for the deployment target
            namespace (str): Namespace the baseline ITS service deployment resides in
            ml_model_deployment_target (str): Deployment target, used to look up the baseline's version
                in bookkeeping
        Returns:
            ModelInfo: Info of the currently running baseline model; version is empty if it could not be
                recovered
        """
        k8s_node_id = multiple_replace(k8s_node_identifier.resolved_value, {"_": "-", "/": "-", ".": "-"})
        baseline_ros_parameters = self._find_baseline_ros_parameters(k8s_node_id, namespace)
        baseline_model_name = os.path.basename(baseline_ros_parameters.get("prediction.model_repository", ""))

        service_bookkeeping = self.model_bookkeeping.get(self.ml_its_service_type, {})
        target_entry = (
            service_bookkeeping.get(baseline_model_name, {})
            .get("ml_model_deployment_targets", {})
            .get(ml_model_deployment_target)
        )
        baseline_model_version = target_entry.get("version", "") if isinstance(target_entry, dict) else ""

        return ModelInfo(name=baseline_model_name, version=baseline_model_version)

    def _find_baseline_ros_parameters(self, k8s_node_id: str, namespace: str) -> dict:
        """Reads the ROS parameters of the baseline ITS service deployment for a given deployment target

        Args:
            k8s_node_id (str): Kubernetes-safe identifier of the deployment target, used to derive the
                baseline ConfigMap name
            namespace (str): Namespace the baseline ConfigMap resides in
        Returns:
            dict: The 'ros__parameters' of the baseline deployment
        """
        # ConfigMap with the ROS parameter file of the baseline release of the chart based on 'openadservice'
        configmap_name = get_ros_param_configmap_name(f"{self.baseline_its_service_name_prefix}-{k8s_node_id}")
        configmap = self.k8s_api.read_namespaced_configmap(configmap_name, namespace)
        if configmap is None:
            raise ValueError(f"Baseline ITS service ConfigMap '{configmap_name}' not found in namespace '{namespace}'")

        for content in (configmap.data or {}).values():
            parsed = yaml.safe_load(content)
            if not isinstance(parsed, dict):
                continue
            for node_config in parsed.values():
                if isinstance(node_config, dict) and isinstance(node_config.get("ros__parameters"), dict):
                    return node_config["ros__parameters"]

        raise ValueError(f"ConfigMap '{configmap_name}' does not contain a 'ros__parameters' entry")

    def _find_baseline_triton_server_url(self, k8s_node_id: str, namespace: str) -> str:
        """Reads the Triton server URL from the env of the baseline ITS service pod for a given deployment target

        Args:
            k8s_node_id (str): Kubernetes-safe identifier of the deployment target, used to derive the
                baseline pod name prefix
            namespace (str): Namespace the baseline pod resides in
        Returns:
            str: Value of 'TRITON_SERVER_URL' of the baseline pod
        """
        # pods of the baseline Deployment, named like the release of the chart based on 'openadservice'
        deployment_name = rfc1123_name(f"{self.baseline_its_service_name_prefix}-{k8s_node_id}")
        pod_name_prefix = f"{deployment_name}-"
        for pod in self.k8s_api.list_pods(namespace):
            # skip pods of an outdated ReplicaSet that are being terminated
            if not pod.metadata.name.startswith(pod_name_prefix) or pod.metadata.deletion_timestamp:
                continue
            for container in pod.spec.containers:
                for env_var in container.env or []:
                    if env_var.name == "TRITON_SERVER_URL" and env_var.value:
                        return env_var.value
        raise ValueError(
            f"No baseline ITS service pod '{pod_name_prefix}*' with env 'TRITON_SERVER_URL' found in namespace " f"'{namespace}'"
        )

    def _check_baseline_triton_server(self, triton_server_url: str, ml_model_deployment_target: str) -> None:
        """Checks that the baseline ITS service infers on the Triton server of the deployment target

        The Triton server of the deployment target is the one into which the model is loaded.

        Args:
            triton_server_url (str): Triton server URL of the baseline ITS service ('<host>:<port>')
            ml_model_deployment_target (str): Deployment target, the Kubernetes service name of its Triton server
        Raises:
            ValueError: If the Triton server of the baseline ITS service is not the one of the deployment target
        """
        # first label, as the host may also be the FQDN '<service>.<namespace>.svc...'
        triton_server_service = triton_server_url.split(":", 1)[0].split(".", 1)[0]
        if triton_server_service != ml_model_deployment_target:
            raise ValueError(
                f"The baseline ITS service infers on the Triton server '{triton_server_url}', not on the deployment "
                f"target '{ml_model_deployment_target}' into which the model is loaded"
            )

    def _generate_config_shadow_mode_pcod(
        self,
        k8s_node_identifier: NodeIdentifier,
        namespace: str,
        ml_model_deployment_target: str,
    ) -> dict:
        """Generates the configuration for the Shadow Mode Point Cloud Object Detection deployment

        Args:
            k8s_node_identifier (NodeIdentifier): The Kubernetes node identifier for the deployment target,
                either node name or node label
            namespace (str): Namespace for the deployment
            ml_model_deployment_target (str): Deployment target, the Kubernetes service name of its Triton server
        Returns:
            dict: Dictionary containing the shadow ROS parameters, Triton server hostname, and Triton server port
        """
        # Find the baseline ROS parameters and pod for the deployment target to inherit configuration from
        baseline_ros_parameters = self._find_baseline_ros_parameters(k8s_node_identifier.resolved_value, namespace)
        # Read the Triton server URL from the env of the baseline ITS service pod
        triton_server_url = self._find_baseline_triton_server_url(k8s_node_identifier.resolved_value, namespace)
        self._check_baseline_triton_server(triton_server_url, ml_model_deployment_target)
        triton_server_hostname, triton_server_port = triton_server_url.split(":", 1)
        shadow_ros_parameters = dict(baseline_ros_parameters)
        shadow_ros_parameters["prediction.model_repository"] = f"{self.model_repo_path}/{self.model_name}"
        return {
            "ros_parameters": shadow_ros_parameters,
            "triton_server_hostname": triton_server_hostname,
            "triton_server_port": triton_server_port,
        }

    def _record_target_helm_releases(
        self,
        ml_model_deployment_target: str,
        release_names: list[str],
    ) -> None:
        """Records the Helm releases installed for a deployment target in the model bookkeeping and persists it

        Also stamps a local, approximate per-release revision count onto the target entry (see comment below).

        Args:
            ml_model_deployment_target (str): Deployment target the releases were installed for
            release_names (list[str]): Names of the Helm releases installed for the deployment target
        """
        service_bookkeeping = self.model_bookkeeping.setdefault(self.ml_its_service_type, {})
        model_entry = service_bookkeeping.setdefault(self.model_name, {"ml_model_deployment_targets": {}})
        model_targets = model_entry.setdefault("ml_model_deployment_targets", {})
        target_entry = model_targets.get(ml_model_deployment_target)
        if not isinstance(target_entry, dict):
            target_entry = {}
            model_targets[ml_model_deployment_target] = target_entry
        target_entry["helm_releases"] = release_names

        # Track how many times each Helm release name has been applied, as a local approximation of Helm's
        # own revision count
        release_revision_counts = self.model_bookkeeping.setdefault("_helm_release_revision_counts", {})
        target_entry["helm_release_revisions"] = {}
        for release_name in release_names:
            release_revision_counts[release_name] = release_revision_counts.get(release_name, 0) + 1
            target_entry["helm_release_revisions"][release_name] = release_revision_counts[release_name]

        with open(self.model_bookkeeping_path, "w") as f:
            yaml.dump(self.model_bookkeeping, f)

    def generate_helm_releases(
        self, namespace: Optional[str] = "default", application_manager_helm_release_tag: Optional[str] = None
    ) -> list[HelmRelease]:
        """Generates the Helm releases for the ML Model Upgrade application

        Args:
            namespace (str, optional): Kubernetes namespace to deploy the Helm release to. Defaults to "default".
            application_manager_helm_release_tag (str, optional): Tag for the Helm release. Defaults to None.
        Returns:
            list[HelmRelease]: Helm releases
        """
        helm_releases: list[HelmRelease] = []
        k8s_nodes_identifiers: list[NodeIdentifier] = []
        for ml_model_deployment_target in self.app.ml_model_upgrade_app.ml_model_deployment_targets:

            # Get the Kubernetes node name and, if configured, node label identifier for the deployment target
            k8s_node_name = self.k8s_api.get_node_name_by_pod_prefix(ml_model_deployment_target)
            k8s_node_label = None
            if self.target_k8s_node_label_key:
                k8s_node_label = self.k8s_api.get_node_label(k8s_node_name, self.target_k8s_node_label_key)
            k8s_node_identifier = NodeIdentifier(
                node_name=k8s_node_name, node_label_key=self.target_k8s_node_label_key, node_label_value=k8s_node_label
            )
            k8s_nodes_identifiers.append(k8s_node_identifier)

            if (
                self.app.ml_model_upgrade_app.ml_its_service_type
                == self.app.ml_model_upgrade_app.TYPE_POINT_CLOUD_OBJECT_DETECTION
            ):
                # Strategy "Dynamic Reconfiguration"
                if (
                    self.app.ml_model_upgrade_app.upgrade_strategy
                    == self.app.ml_model_upgrade_app.STRATEGY_DYNAMIC_RECONFIGURATION
                ):
                    # Check whether the baseline's Triton server matches the deployment target the model is loaded into
                    self._check_baseline_triton_server(
                        self._find_baseline_triton_server_url(k8s_node_identifier.resolved_value, namespace),
                        ml_model_deployment_target,
                    )
                    release_name = (
                        f"{self.point_cloud_object_detection_service.short_name}"
                        f"-dynamic-model-upgrade-{k8s_node_identifier.resolved_value}"
                    )
                    k8s_resource_name = (
                        f"{self.point_cloud_object_detection_service.short_name}"
                        f"-params-dynamic-model-upgrade-{k8s_node_identifier.resolved_value}"
                    )
                    dynamic_reconfig_helm_release = (
                        self.point_cloud_object_detection_service.generate_helm_release_model_reconfig(
                            k8s_node_identifier=k8s_node_identifier,
                            namespace=namespace,
                            ros_node_name=self.strategy_dynamic_reconfiguration_ros_node_name,
                            k8s_resource_name=k8s_resource_name,
                            release_name=release_name,
                            application_manager_helm_release_tag=application_manager_helm_release_tag,
                            ros_namespace=self.strategy_dynamic_reconfiguration_ros_namespace,
                            ros_parameters={
                                "prediction.model_repository": f"{self.model_repo_path}/{self.model_name}",
                            },
                        )
                    )
                    helm_releases.append(dynamic_reconfig_helm_release)
                    self.logger.info(
                        f"ROS parameters of the model upgrade for '{ml_model_deployment_target}' in ConfigMap "
                        f"'{get_ros_param_configmap_name(k8s_resource_name)}' (key 'params.yml')"
                    )
                    self._record_target_helm_releases(ml_model_deployment_target, [dynamic_reconfig_helm_release.release_name])

                # Strategy "Shadow Mode"
                elif self.app.ml_model_upgrade_app.upgrade_strategy == self.app.ml_model_upgrade_app.STRATEGY_SHADOW_MODE:
                    release_name = (
                        f"{self.point_cloud_object_detection_service.short_name}"
                        f"-shadow-model-upgrade-{k8s_node_identifier.resolved_value}"
                    )
                    k8s_resource_name = (
                        f"{self.point_cloud_object_detection_service.short_name}"
                        f"-shadow-model-upgrade-{k8s_node_identifier.resolved_value}"
                    )
                    shadow_config = self._generate_config_shadow_mode_pcod(
                        k8s_node_identifier, namespace, ml_model_deployment_target
                    )
                    shadow_its_service_helm_release = self.point_cloud_object_detection_service.generate_helm_release(
                        k8s_node_identifier=k8s_node_identifier,
                        namespace=namespace,
                        point_cloud_topic=self.strategy_shadow_mode_pcod_point_cloud_topic,
                        ml_models_volume_claim_name=self.ml_models_volume_claim_name,
                        ml_models_target_mount_path=os.path.dirname(self.model_repo_path),
                        ros_node_name=self.strategy_shadow_mode_ros_node_name,
                        object_list_topic=self.strategy_shadow_mode_pcod_shadow_object_list_topic,
                        k8s_resource_name=k8s_resource_name,
                        triton_server_hostname=shadow_config["triton_server_hostname"],
                        triton_server_port=shadow_config["triton_server_port"],
                        release_name=release_name,
                        application_manager_helm_release_tag=application_manager_helm_release_tag,
                        ros_namespace=self.strategy_shadow_mode_ros_namespace,
                        ros_parameters=shadow_config["ros_parameters"],
                    )
                    helm_releases.append(shadow_its_service_helm_release)
                else:
                    raise ValueError(f"Unknown upgrade strategy: {self.app.ml_model_upgrade_app.upgrade_strategy}")
            else:
                raise ValueError(
                    f"ML ITS service type '{self.app.ml_model_upgrade_app.ml_its_service_type}' is not "
                    "supported by the Application Manager."
                )

            if self.app.ml_model_upgrade_app.upgrade_strategy == self.app.ml_model_upgrade_app.STRATEGY_SHADOW_MODE:
                shadow_ed_recording_trigger_helm_release = (
                    self.shadow_mode_detection_eval_app.generate_helm_release_ed_recording_trigger(
                        k8s_node_identifier=k8s_node_identifier,
                        namespace=namespace,
                        baseline_topic_name=self.its_service_baseline_topic,
                        candidate_topic_name=self.its_service_shadow_topic,
                        baseline_model=self._find_baseline_model_info(k8s_node_identifier, namespace, ml_model_deployment_target),
                        candidate_model=ModelInfo(name=self.model_name, version=self.model_version),
                        application_manager_helm_release_tag=application_manager_helm_release_tag,
                    )
                )
                helm_releases.append(shadow_ed_recording_trigger_helm_release)
                self._record_target_helm_releases(
                    ml_model_deployment_target,
                    [
                        shadow_its_service_helm_release.release_name,
                        shadow_ed_recording_trigger_helm_release.release_name,
                    ],
                )

        if self.app.ml_model_upgrade_app.upgrade_strategy == self.app.ml_model_upgrade_app.STRATEGY_SHADOW_MODE:
            ed_database_recording_helm_release = self.shadow_mode_detection_eval_app.generate_helm_release_ed_database_recording(
                k8s_nodes_identifiers=k8s_nodes_identifiers,
                namespace=namespace,
                application_manager_helm_release_tag=application_manager_helm_release_tag,
            )
            helm_releases.append(ed_database_recording_helm_release)

            # Add the shared Helm release to bookkeeping
            self.model_bookkeeping.setdefault("_shared_helm_releases", {})[
                self.ml_its_service_type
            ] = ed_database_recording_helm_release.release_name
            with open(self.model_bookkeeping_path, "w") as f:
                yaml.dump(self.model_bookkeeping, f)

        return helm_releases
