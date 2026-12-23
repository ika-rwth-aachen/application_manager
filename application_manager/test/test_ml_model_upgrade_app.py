# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

"""Tests of the ML Model Upgrade app

The tests cover the configuration of the 'shadow' Point Cloud Object Detection and the deployment of the model to the Triton
servers sharing the model repository.

The Kubernetes API, the MLflow API and the Triton servers are replaced by fakes. The tests need ROS and
application_manager_interfaces and are skipped otherwise.
"""

import builtins
import errno
import logging
from types import SimpleNamespace

import pytest
import yaml

NODE_LABEL_KEY = "profile"
NAMESPACE = "default"
TARGET = "triton-server-node1"  # deployment target: Kubernetes service of its Triton server


def make_pod(name: str, env: dict, terminating: bool = False) -> SimpleNamespace:
    """Pod as returned by 'KubernetesAPI.list_pods', reduced to the fields read by the app"""
    return SimpleNamespace(
        metadata=SimpleNamespace(name=name, deletion_timestamp="2026-12-20T10:00:00Z" if terminating else None),
        spec=SimpleNamespace(
            containers=[SimpleNamespace(env=[SimpleNamespace(name=key, value=value) for key, value in env.items()])]
        ),
    )


def make_configmap(ros_parameters: dict) -> SimpleNamespace:
    """Returns a ConfigMap with a ROS parameter file of the baseline node"""
    params = {"/perception/point_cloud_object_detection": {"ros__parameters": ros_parameters}}
    return SimpleNamespace(data={"params.yml": yaml.safe_dump(params)})


class FakeKubernetesAPI:
    """Fake Kubernetes API with the given pods and ConfigMaps, regardless of the namespace"""

    def __init__(self, pods: list, configmaps: dict) -> None:
        """Constructor

        Args:
            pods (list): Pods returned by list_pods(), e.g. created by make_pod()
            configmaps (dict): ConfigMaps by name, e.g. created by make_configmap()
        """
        self.pods = pods
        self.configmaps = configmaps

    def list_pods(self, namespace: str = "default") -> list:
        """Returns all pods"""
        return self.pods

    def read_namespaced_configmap(self, name: str, namespace: str):
        """Returns the ConfigMap with the given name, None if there is none"""
        return self.configmaps.get(name)


@pytest.fixture
def app():
    """Returns an ML Model Upgrade app of the Point Cloud Object Detection with model 'new-model' in '/model-volume/models'"""
    pytest.importorskip("application_manager_interfaces")
    from application_manager.applications.ml_model_upgrade_app import MLModelUpgradeApp
    from application_manager.services.point_cloud_object_detection_service import PointCloudObjectDetectionService

    app = MLModelUpgradeApp(PointCloudObjectDetectionService())
    app.baseline_its_service_name_prefix = "point-cloud-object-detection"
    app.model_repo_path = "/model-volume/models"
    app.model_name = "new-model"
    return app


@pytest.fixture
def node_identifier():
    """Returns the identifier of the deployment target node by its node label (value 'node1')"""
    pytest.importorskip("application_manager_interfaces")
    from application_manager.kubernetes_api import NodeIdentifier

    return NodeIdentifier(node_name="", node_label_key=NODE_LABEL_KEY, node_label_value="node1")


BASELINE_ROS_PARAMETERS = {
    "prediction.triton_server_url": "triton-server-configmap:8001",
    "prediction.model_repository": "/model-volume/models/old-model",
}


def test_shadow_mode_triton_server_url_from_baseline_pod_env(app, node_identifier):
    """The Triton server URL is read from the env of the running baseline pod of the node, other pods are ignored

    The ROS parameters are those of the baseline with the model of the upgrade.
    """
    app.k8s_api = FakeKubernetesAPI(
        pods=[
            # terminating pod of an outdated ReplicaSet, pod of another node (prefix of 'node1'), other service
            make_pod("point-cloud-object-detection-node1-5d8f-old", {"TRITON_SERVER_URL": "outdated:8001"}, True),
            make_pod("point-cloud-object-detection-node10-7c9d-abcde", {"TRITON_SERVER_URL": "other-node:8001"}),
            make_pod("pcod-shadow-model-upgrade-node1-6b7c-abcde", {"TRITON_SERVER_URL": "shadow:8001"}),
            make_pod("point-cloud-object-detection-node1-6f7c-abcde", {"TRITON_SERVER_URL": f"{TARGET}:8001"}),
        ],
        configmaps={"point-cloud-object-detection-node1-params-yml": make_configmap(BASELINE_ROS_PARAMETERS)},
    )
    config = app._generate_config_shadow_mode_pcod(node_identifier, NAMESPACE, TARGET)
    assert config["triton_server_hostname"] == "triton-server-node1"
    assert config["triton_server_port"] == "8001"
    # ROS parameters of the baseline with the model of the upgrade
    assert config["ros_parameters"] == {
        **BASELINE_ROS_PARAMETERS,
        "prediction.model_repository": "/model-volume/models/new-model",
    }


@pytest.mark.parametrize(
    "pods",
    [
        [],
        [make_pod("point-cloud-object-detection-node1-6f7c-abcde", {"NAME": "point_cloud_object_detection"})],
    ],
)
def test_shadow_mode_without_triton_server_url_in_baseline_pod_env_fails(app, node_identifier, pods):
    """The Triton server URL of the baseline ConfigMap is not used: the launch argument overrides it"""
    app.k8s_api = FakeKubernetesAPI(
        pods=pods,
        configmaps={"point-cloud-object-detection-node1-params-yml": make_configmap(BASELINE_ROS_PARAMETERS)},
    )
    with pytest.raises(ValueError, match="TRITON_SERVER_URL"):
        app._generate_config_shadow_mode_pcod(node_identifier, NAMESPACE, TARGET)


def test_shadow_mode_baseline_names_of_node_name(app):
    """Without node label, the node name is normalized as in the names of the chart's resources"""
    from application_manager.kubernetes_api import NodeIdentifier

    app.k8s_api = FakeKubernetesAPI(
        pods=[
            make_pod(
                "point-cloud-object-detection-worker-node-1-6f7c-abcde",
                {"TRITON_SERVER_URL": "triton-server-worker-node-1:8001"},
            )
        ],
        configmaps={"point-cloud-object-detection-worker-node-1-params-yml": make_configmap(BASELINE_ROS_PARAMETERS)},
    )
    config = app._generate_config_shadow_mode_pcod(
        NodeIdentifier(node_name="worker.node_1"), NAMESPACE, "triton-server-worker-node-1"
    )
    assert (config["triton_server_hostname"], config["triton_server_port"]) == ("triton-server-worker-node-1", "8001")


@pytest.mark.parametrize("triton_server_url", ["triton-server-node1:8001", "triton-server-node1.default.svc:8001"])
def test_baseline_triton_server_of_deployment_target(app, triton_server_url):
    """A baseline Triton server URL whose host is the deployment target, also as FQDN, passes the check"""
    app._check_baseline_triton_server(triton_server_url, TARGET)


def test_baseline_triton_server_other_than_deployment_target_fails(app, node_identifier):
    """The model would not be loaded into the Triton server the baseline infers on"""
    app.k8s_api = FakeKubernetesAPI(
        pods=[make_pod("point-cloud-object-detection-node1-6f7c-abcde", {"TRITON_SERVER_URL": "triton-server:8001"})],
        configmaps={"point-cloud-object-detection-node1-params-yml": make_configmap(BASELINE_ROS_PARAMETERS)},
    )
    with pytest.raises(ValueError, match="not on the deployment target 'triton-server-node1'"):
        app._generate_config_shadow_mode_pcod(node_identifier, NAMESPACE, TARGET)


# Deployment of the model to the Triton servers of the deployment targets, which share the model repository
TARGET_2 = "triton-server-node2"
STRATEGY_DYNAMIC_RECONFIGURATION = 0
STRATEGY_SHADOW_MODE = 1


def make_model_version(version: str, gpu_product: str = "") -> SimpleNamespace:
    """Returns an MLflow model version with the tags read by the app; a model without GPU product is a general model"""
    tags = (
        {"optimization_scope": "gpu_specific", "gpu_product": gpu_product} if gpu_product else {"optimization_scope": "general"}
    )
    return SimpleNamespace(version=version, run_id=f"run-{version}", aliases=[f"v{version}.0.0"], tags=tags)


def write_model_files(model_dir, run_id: str) -> None:
    """Model files as written by the mlflow-triton plugin, with the run ID in the 'MLmodel' file"""
    (model_dir / "1").mkdir(parents=True, exist_ok=True)
    (model_dir / "1" / "model.pt").write_text(run_id)
    (model_dir / "MLmodel").write_text(yaml.safe_dump({"run_id": run_id}))


class FakeResponse:
    """Fake HTTP response with a status code"""

    def __init__(self, status_code: int) -> None:
        """Constructor

        Args:
            status_code (int): HTTP status code
        """
        self.status_code = status_code

    def raise_for_status(self) -> None:
        """Raises a RuntimeError if the status code is an error status (400 or higher)"""
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeTritonServers:
    """HTTP API of the Triton servers of the deployment targets, replacing the module 'requests'"""

    def __init__(self, loaded: set) -> None:
        """Constructor

        Args:
            loaded (set): Deployment targets whose Triton server has the model loaded
        """
        self.loaded = set(loaded)
        self.requests = []  # (action, target) of the load and unload requests

    def get(self, url: str) -> FakeResponse:
        """Returns status 200 if the Triton server of the URL's host has the model loaded, otherwise 400"""
        target = url.split("//")[1].split(":")[0]
        return FakeResponse(200 if target in self.loaded else 400)

    def post(self, url: str) -> FakeResponse:
        """Records a load or unload request to the Triton server of the URL's host, which then loads or unloads the model"""
        target, action = url.split("//")[1].split(":")[0], url.rsplit("/", 1)[1]
        self.requests.append((action, target))
        if action == "load":
            self.loaded.add(target)
        else:
            self.loaded.discard(target)
        return FakeResponse(200)


class FakeMLflowAPI:
    """Fake MLflow API with the given model versions that records the deployments of the model to the Triton servers"""

    def __init__(self, versions: list, model_repo, triton: FakeTritonServers) -> None:
        """Constructor

        Args:
            versions (list): Model versions, e.g. created by make_model_version()
            model_repo (pathlib.Path): Model repository the deployments download the model files into
            triton (FakeTritonServers): Triton servers the deployments load the model into
        """
        self.versions = versions
        self.model_repo = model_repo
        self.triton = triton
        self.target = None
        self.deployments = []  # (target, MLflow model version) of the deployments

    def get_latest_semantic_versions(self, model_name: str) -> list:
        """Returns all model versions"""
        return self.versions

    def get_model_version_by_semantic_version(self, model_name: str, model_version: str):
        """Returns the first model version whose version or one of whose aliases is the given version"""
        return next(version for version in self.versions if model_version in (version.version, *version.aliases))

    def get_tags_of_model_version(self, version) -> dict:
        """Returns the tags of a model version"""
        return version.tags

    def create_triton_deploy_client(self, target: str, triton_server_port: int) -> None:
        """Sets the deployment target of the following deployments"""
        self.target = target

    def create_triton_deployment(self, model_name: str, mlflow_model_version: str) -> None:
        """Downloads the model into the model repository and loads it into the target of the deploy client"""
        self.deployments.append((self.target, mlflow_model_version))
        write_model_files(self.model_repo / model_name, f"run-{mlflow_model_version}")
        self.triton.loaded.add(self.target)


@pytest.fixture
def deployment(app, tmp_path, monkeypatch):
    """App deploying model 'new-model' to TARGET and TARGET_2, with GPUs of the same product"""
    from application_manager.applications import ml_model_upgrade_app as module

    def setup(versions: list, loaded: set, gpu_products: dict = None):
        gpu_products = gpu_products or {}
        triton = FakeTritonServers(loaded)
        monkeypatch.setattr(module, "requests", triton)
        app.logger = logging.getLogger("test_ml_model_upgrade_app")
        app.app = SimpleNamespace(
            ml_model_upgrade_app=SimpleNamespace(
                triton_based=True,
                ml_model_deployment_targets=[TARGET, TARGET_2],
                model_version="",
                STRATEGY_DYNAMIC_RECONFIGURATION=STRATEGY_DYNAMIC_RECONFIGURATION,
                STRATEGY_SHADOW_MODE=STRATEGY_SHADOW_MODE,
            )
        )
        app.model_upgrade_strategy = STRATEGY_DYNAMIC_RECONFIGURATION
        app.model_tags = []
        app.triton_server_port = 8000
        app.model_repo_path = str(tmp_path)
        app.model_bookkeeping_path = str(tmp_path / "model_bookkeeping.yaml")
        app.model_bookkeeping = {}
        app.ml_its_service_type = "TYPE_POINT_CLOUD_OBJECT_DETECTION"
        app.k8s_api = SimpleNamespace(
            get_node_gpu_info=lambda target: {"gpu_product": gpu_products.get(target, "Quadro-RTX-6000")}
        )
        app.mlflow_api = FakeMLflowAPI(versions, tmp_path, triton)
        return triton

    return setup


def test_deploy_downloads_model_to_shared_model_repository_once(app, deployment, tmp_path):
    """Stale model files are cleared once: the second target loads the files downloaded for the first one"""
    model_dir = tmp_path / "new-model"
    write_model_files(model_dir, "run-1")
    (model_dir / "stale.txt").write_text("stale")
    triton = deployment(versions=[make_model_version("1"), make_model_version("2")], loaded={TARGET, TARGET_2})

    app.deploy_models()

    assert triton.requests == [("unload", TARGET), ("unload", TARGET_2), ("load", TARGET_2)]
    assert app.mlflow_api.deployments == [(TARGET, "2")]
    assert yaml.safe_load((model_dir / "MLmodel").read_text())["run_id"] == "run-2"
    assert not (model_dir / "stale.txt").exists()
    assert triton.loaded == {TARGET, TARGET_2}
    bookkeeping = yaml.safe_load((tmp_path / "model_bookkeeping.yaml").read_text())
    assert bookkeeping["TYPE_POINT_CLOUD_OBJECT_DETECTION"]["new-model"]["ml_model_deployment_targets"] == {
        target: {"run_id": "run-2", "version": "", "status": "active"} for target in (TARGET, TARGET_2)
    }


def test_deploy_loads_model_present_in_model_repository(app, deployment, tmp_path):
    """Model files of the right version in the model repository are not downloaded again, only loaded where missing"""
    write_model_files(tmp_path / "new-model", "run-2")
    triton = deployment(versions=[make_model_version("2")], loaded={TARGET})

    app.deploy_models()

    assert triton.requests == [("load", TARGET_2)]
    assert app.mlflow_api.deployments == []
    assert triton.loaded == {TARGET, TARGET_2}


def test_deploy_aborts_without_unloading_if_model_files_are_unreadable(app, deployment, tmp_path, monkeypatch):
    """An I/O error of the network volume (e.g. 'Remote I/O error' of NFS) does not mean the files are stale"""
    from application_manager.applications import ml_model_upgrade_app as module

    model_dir = tmp_path / "new-model"
    write_model_files(model_dir, "run-2")
    triton = deployment(versions=[make_model_version("2")], loaded={TARGET, TARGET_2})

    def open_with_io_error(file, *args, **kwargs):
        if str(file).endswith("MLmodel"):
            raise OSError(errno.EREMOTEIO, "Remote I/O error", str(file))
        return builtins.open(file, *args, **kwargs)

    monkeypatch.setattr(module, "open", open_with_io_error, raising=False)

    with pytest.raises(RuntimeError, match="Remote I/O error"):
        app.deploy_models()

    assert triton.requests == []
    assert triton.loaded == {TARGET, TARGET_2}
    assert app.mlflow_api.deployments == []
    assert (model_dir / "1" / "model.pt").exists()


def test_deploy_targets_needing_different_model_versions_fails(app, deployment, tmp_path):
    """The shared model repository holds one version of a model: nothing is changed"""
    write_model_files(tmp_path / "new-model", "run-1")
    triton = deployment(
        versions=[make_model_version("1", gpu_product="Quadro-RTX-6000"), make_model_version("2", gpu_product="A100")],
        loaded={TARGET, TARGET_2},
        gpu_products={TARGET_2: "A100"},
    )

    with pytest.raises(ValueError, match="different versions"):
        app.deploy_models()

    assert triton.requests == []
    assert app.mlflow_api.deployments == []


def test_clear_model_dir_reports_error_of_rm(app, tmp_path, monkeypatch):
    """If 'rm -rf' also fails to remove the model directory, the error is raised with the exit status and output of 'rm'"""
    from application_manager.applications import ml_model_upgrade_app as module

    app.logger = logging.getLogger("test_ml_model_upgrade_app")
    model_dir = tmp_path / "new-model"
    write_model_files(model_dir, "run-1")

    def rmtree_with_io_error(path):
        raise OSError(errno.EREMOTEIO, "Remote I/O error", "1")

    monkeypatch.setattr(module, "shutil", SimpleNamespace(rmtree=rmtree_with_io_error))
    monkeypatch.setattr(
        module,
        "subprocess",
        SimpleNamespace(
            run=lambda *args, **kwargs: SimpleNamespace(
                returncode=1, stderr=f"rm: cannot remove '{model_dir}/1': Remote I/O error\n"
            )
        ),
    )

    with pytest.raises(RuntimeError, match=r"exit status 1: rm: cannot remove .*Remote I/O error"):
        app._clear_model_dir(str(model_dir))


def test_clear_model_dir_ignores_missing_directory(app, tmp_path):
    """A missing model directory is ignored"""
    app.logger = logging.getLogger("test_ml_model_upgrade_app")
    app._clear_model_dir(str(tmp_path / "new-model"))
