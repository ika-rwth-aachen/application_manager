# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

"""Tests of the lookup of the Kubernetes cluster configuration of the operators (no Kubernetes cluster needed)."""

import asyncio
import os

import pytest
from kubernetes_asyncio import client, config
from operator_utils import load_cluster_config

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


def test_in_cluster_wins(tmp_path, home, monkeypatch):
    """Inside a Kubernetes pod, the in-cluster configuration is used before KUBECONFIG and ~/.kube/config (as by kopf)"""
    calls = []
    monkeypatch.setattr(config, "load_incluster_config", lambda: calls.append("in-cluster"))
    monkeypatch.setenv("KUBECONFIG", write_kubeconfig(tmp_path / "env.yml", "env"))
    write_kubeconfig(home / ".kube" / "config", "home")
    source = asyncio.run(load_cluster_config())
    assert calls == ["in-cluster"]
    assert "in-cluster configuration" in source


def test_failing_in_cluster_falls_back(tmp_path, monkeypatch):
    """An in-cluster configuration which cannot be loaded (e.g., no service account token) falls back (as by kopf)"""

    def load_incluster_config():
        raise config.ConfigException("Service token file does not exist.")

    monkeypatch.setattr(config, "load_incluster_config", load_incluster_config)
    monkeypatch.setenv("KUBECONFIG", write_kubeconfig(tmp_path / "env.yml", "env"))
    asyncio.run(load_cluster_config())
    assert loaded_host() == "https://env:6443"


def test_kubeconfig_wins_over_home(tmp_path, home, monkeypatch):
    """Outside of a Kubernetes pod, the file in KUBECONFIG is used before ~/.kube/config"""
    env_file = write_kubeconfig(tmp_path / "env.yml", "env")
    monkeypatch.setenv("KUBECONFIG", env_file)
    write_kubeconfig(home / ".kube" / "config", "home")
    source = asyncio.run(load_cluster_config())
    assert loaded_host() == "https://env:6443"
    assert env_file in source


def test_kubeconfig_with_several_files(tmp_path, monkeypatch):
    """KUBECONFIG may contain several files, of which missing ones are ignored"""
    env_file = write_kubeconfig(tmp_path / "env.yml", "env")
    monkeypatch.setenv("KUBECONFIG", os.pathsep.join([str(tmp_path / "missing.yml"), env_file]))
    asyncio.run(load_cluster_config())
    assert loaded_host() == "https://env:6443"


def test_empty_kubeconfig_is_ignored(home, monkeypatch):
    """An empty KUBECONFIG is ignored"""
    monkeypatch.setenv("KUBECONFIG", "")
    write_kubeconfig(home / ".kube" / "config", "home")
    asyncio.run(load_cluster_config())
    assert loaded_host() == "https://home:6443"


def test_home_kubeconfig(home):
    """Outside of a Kubernetes pod and without KUBECONFIG, ~/.kube/config is used"""
    write_kubeconfig(home / ".kube" / "config", "home")
    source = asyncio.run(load_cluster_config())
    assert loaded_host() == "https://home:6443"
    assert str(home / ".kube" / "config") in source


def test_no_cluster_configuration_is_an_error(home):
    """Without any cluster configuration, the error names what was tried"""
    with pytest.raises(config.ConfigException, match="Not in a Kubernetes pod, and failed to load"):
        asyncio.run(load_cluster_config())
