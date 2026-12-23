# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

"""Unit tests of the lookup of the Kubernetes cluster configuration (no Kubernetes cluster needed)"""

import os

import pytest

pytest.importorskip("rclpy")
pytest.importorskip("kubernetes")

from application_manager.kubernetes_api import load_cluster_config  # noqa: E402,I202
from kubernetes import client, config  # noqa: E402

KUBECONFIG_TEMPLATE = """apiVersion: v1
kind: Config
clusters:
  - name: cluster
    cluster:
      server: https://{host}:6443
users:
  - name: user
    user:
      token: token
contexts:
  - name: context
    context:
      cluster: cluster
      user: user
current-context: context
"""


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """Isolates each test: empty home directory, no KUBECONFIG, not in a Kubernetes pod, new client configuration"""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for name in ("KUBECONFIG", "KUBERNETES_SERVICE_HOST", "KUBERNETES_SERVICE_PORT"):
        monkeypatch.delenv(name, raising=False)
    client.Configuration.set_default(client.Configuration())
    return home


def write_kubeconfig(path, host):
    """Writes a cluster configuration file for the API server 'host' and returns its path as string"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(KUBECONFIG_TEMPLATE.format(host=host))
    return str(path)


def loaded_host():
    """Returns the API server of the loaded cluster configuration"""
    return client.Configuration.get_default_copy().host


def in_pod(monkeypatch, load_incluster_config=None):
    """Simulates running in a Kubernetes pod, optionally with a stand-in for loading the in-cluster configuration"""
    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "10.0.0.1")
    monkeypatch.setenv("KUBERNETES_SERVICE_PORT", "443")
    if load_incluster_config is not None:
        monkeypatch.setattr(config, "load_incluster_config", load_incluster_config)


def test_parameter_wins(tmp_path, home, monkeypatch):
    """The file in the parameter 'cluster_config' is used before KUBECONFIG, in-cluster and ~/.kube/config"""
    file = write_kubeconfig(tmp_path / "parameter.yml", "parameter")
    monkeypatch.setenv("KUBECONFIG", write_kubeconfig(tmp_path / "env.yml", "env"))
    in_pod(monkeypatch, load_incluster_config=lambda: pytest.fail("in-cluster configuration loaded"))
    write_kubeconfig(home / ".kube" / "config", "home")
    source, helm_file = load_cluster_config(file)
    assert loaded_host() == "https://parameter:6443"
    assert "parameter 'cluster_config'" in source
    assert helm_file == file


def test_parameter_relative_to_working_directory(tmp_path, monkeypatch):
    """A relative path in the parameter 'cluster_config' is resolved against the working directory"""
    write_kubeconfig(tmp_path / "parameter.yml", "parameter")
    monkeypatch.chdir(tmp_path)
    source, helm_file = load_cluster_config("parameter.yml")
    assert loaded_host() == "https://parameter:6443"
    assert helm_file == os.path.join(os.getcwd(), "parameter.yml")
    assert helm_file in source


def test_parameter_with_home_directory(home):
    """'~' in the parameter 'cluster_config' is expanded to the home directory"""
    write_kubeconfig(home / "parameter.yml", "parameter")
    _, helm_file = load_cluster_config("~/parameter.yml")
    assert loaded_host() == "https://parameter:6443"
    assert helm_file == str(home / "parameter.yml")


def test_missing_parameter_file_is_an_error(home):
    """A missing file in the parameter 'cluster_config' is an error, without falling back to ~/.kube/config"""
    write_kubeconfig(home / ".kube" / "config", "home")
    with pytest.raises(config.ConfigException, match="Missing cluster configuration file"):
        load_cluster_config("/nonexistent/parameter.yml")


def test_kubeconfig_wins_over_in_cluster_and_home(tmp_path, home, monkeypatch):
    """The file in KUBECONFIG is used before the in-cluster configuration and ~/.kube/config; Helm reads it itself"""
    monkeypatch.setenv("KUBECONFIG", write_kubeconfig(tmp_path / "env.yml", "env"))
    in_pod(monkeypatch, load_incluster_config=lambda: pytest.fail("in-cluster configuration loaded"))
    write_kubeconfig(home / ".kube" / "config", "home")
    source, helm_file = load_cluster_config()
    assert loaded_host() == "https://env:6443"
    assert "environment variable KUBECONFIG" in source
    assert helm_file is None


def test_kubeconfig_with_several_files(tmp_path, monkeypatch):
    """KUBECONFIG may contain several files, of which missing ones are ignored"""
    env_file = write_kubeconfig(tmp_path / "env.yml", "env")
    monkeypatch.setenv("KUBECONFIG", os.pathsep.join([str(tmp_path / "missing.yml"), env_file]))
    load_cluster_config()
    assert loaded_host() == "https://env:6443"


def test_missing_kubeconfig_file_is_an_error(tmp_path, home, monkeypatch):
    """A missing file in KUBECONFIG is an error, without falling back to the in-cluster configuration or ~/.kube/config"""
    monkeypatch.setenv("KUBECONFIG", str(tmp_path / "missing.yml"))
    in_pod(monkeypatch, load_incluster_config=lambda: pytest.fail("in-cluster configuration loaded"))
    write_kubeconfig(home / ".kube" / "config", "home")
    with pytest.raises(config.ConfigException, match="environment variable KUBECONFIG"):
        load_cluster_config()


def test_empty_kubeconfig_is_ignored(home, monkeypatch):
    """An empty KUBECONFIG is ignored"""
    monkeypatch.setenv("KUBECONFIG", "")
    write_kubeconfig(home / ".kube" / "config", "home")
    load_cluster_config()
    assert loaded_host() == "https://home:6443"


def test_in_cluster_wins_over_home(home, monkeypatch):
    """Inside a Kubernetes pod, the in-cluster configuration is used before ~/.kube/config; Helm finds it itself"""
    calls = []
    in_pod(monkeypatch, load_incluster_config=lambda: calls.append("in-cluster"))
    write_kubeconfig(home / ".kube" / "config", "home")
    source, helm_file = load_cluster_config()
    assert calls == ["in-cluster"]
    assert "in-cluster configuration" in source
    assert helm_file is None


def test_failing_in_cluster_is_an_error(home, monkeypatch):
    """An in-cluster configuration which cannot be loaded (e.g., no service account token) is an error"""

    def load_incluster_config():
        raise config.ConfigException("Service token file does not exist.")

    in_pod(monkeypatch, load_incluster_config=load_incluster_config)
    write_kubeconfig(home / ".kube" / "config", "home")
    with pytest.raises(config.ConfigException, match="Failed to load in-cluster configuration"):
        load_cluster_config()


def test_home_kubeconfig(home):
    """Outside of a Kubernetes pod and without parameter and KUBECONFIG, ~/.kube/config is used and passed to Helm"""
    write_kubeconfig(home / ".kube" / "config", "home")
    source, helm_file = load_cluster_config()
    assert loaded_host() == "https://home:6443"
    assert str(home / ".kube" / "config") in source
    assert helm_file == str(home / ".kube" / "config")


def test_no_cluster_configuration_is_an_error():
    """Without any cluster configuration, the error names what was tried"""
    with pytest.raises(config.ConfigException, match="No cluster configuration found"):
        load_cluster_config()
