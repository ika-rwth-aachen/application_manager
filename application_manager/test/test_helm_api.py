# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

"""Tests of fetching Helm charts (OCI pulls with a fake Helm executable, local charts with Helm)"""

import asyncio
import base64
import json
import os
import shutil
import stat
import sys
import textwrap

import pytest

pytest.importorskip("rclpy")
pytest.importorskip("pyhelm3")
if shutil.which("helm") is None:
    pytest.skip("Helm is not installed", allow_module_level=True)

from application_manager.deployment_models import HelmRelease  # noqa: E402,I202
from application_manager.helm_api import HelmAPI  # noqa: E402

OCI_CHART = "oci://registry.example:5050/group/project/helm/demo-service"

# Fake 'helm pull': unpacks a chart (with a subchart) into the destination, reports a digest on stderr like Helm 3, and
# records its arguments and the registry configuration it got. Fails for charts named 'missing'.
FAKE_HELM = textwrap.dedent("""\
    #!{python}
    import json, os, pathlib, sys
    args = sys.argv[1:]
    log = pathlib.Path(os.environ["FAKE_HELM_LOG"])
    config = os.environ.get("HELM_REGISTRY_CONFIG")
    entry = {{"args": args, "registry_config": config,
              "registry_config_content": pathlib.Path(config).read_text() if config else None}}
    with log.open("a") as file:
        file.write(json.dumps(entry) + "\\n")
    ref = args[1]
    name = ref.rsplit("/", 1)[-1]
    if name == "missing":
        sys.stderr.write("Error: " + ref + ": not found\\n")
        sys.exit(1)
    version = args[args.index("--version") + 1] if "--version" in args else "1.0.0"
    chart = pathlib.Path(args[args.index("--destination") + 1]) / name
    (chart / "charts" / "openadservice").mkdir(parents=True)
    (chart / "Chart.yaml").write_text(f"apiVersion: v2\\nname: {{name}}\\nversion: {{version}}\\n")
    (chart / "charts" / "openadservice" / "Chart.yaml").write_text("apiVersion: v2\\nname: openadservice\\nversion: 1.3.1\\n")
    sys.stderr.write(f"Pulled: {{ref[len('oci://'):]}}:{{version}}\\nDigest: sha256:0123abcd\\n")
""")


class FakeLogger:
    """Fake logger that records the messages of all log levels"""

    def __init__(self):
        """Constructor"""
        self.messages = []

    def __getattr__(self, level):
        """Returns a log function of the given level (e.g. 'info') that records the messages"""
        return lambda message: self.messages.append((level, message))

    def logged(self, level, text):
        """Checks whether a message of the given level containing the text was logged

        Args:
            level (str): Log level, e.g. 'warning'
            text (str): Text the message contains
        Returns:
            bool: Whether such a message was logged
        """
        return any(lvl == level and text in message for lvl, message in self.messages)


@pytest.fixture
def fake_helm(tmp_path, monkeypatch):
    """Returns the path of the fake Helm executable and a function returning its logged calls"""
    executable = tmp_path / "fake-helm"
    executable.write_text(FAKE_HELM.format(python=sys.executable))
    executable.chmod(executable.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "fake-helm.log"
    monkeypatch.setenv("FAKE_HELM_LOG", str(log))

    def calls():
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    return str(executable), calls


@pytest.fixture
def local_chart(tmp_path):
    """Returns the path of a local chart directory with version 0.1.0"""
    chart = tmp_path / "local-chart"
    chart.mkdir()
    (chart / "Chart.yaml").write_text("apiVersion: v2\nname: local-chart\nversion: 0.1.0\n")
    return chart


def test_registry_config_is_private_file():
    """The registry configuration is written to a file accessible only by the user (0600) in a private working directory (0700)"""
    registry_config = json.dumps({"auths": {"registry.example:5050": {"auth": "dXNlcjpwYXNz"}}})
    helm_api = HelmAPI(FakeLogger(), registry_config=registry_config)
    assert helm_api.registry_config_file.read_text() == registry_config
    assert stat.S_IMODE(helm_api.registry_config_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(helm_api.work_dir.stat().st_mode) == 0o700


def test_pull_oci_chart(fake_helm):
    """An OCI chart is pulled in the requested version with the registry configuration and its digest is logged"""
    executable, calls = fake_helm
    logger = FakeLogger()
    helm_api = HelmAPI(logger, registry_config='{"auths": {}}', helm_executable=executable)

    assert asyncio.run(helm_api.fetch_charts([(OCI_CHART, "2.0.0-some-branch")])) == []

    chart = helm_api.charts[(OCI_CHART, "2.0.0-some-branch")]
    assert str(chart.metadata.name) == "demo-service"
    assert str(chart.metadata.version) == "2.0.0-some-branch"
    # The chart directory, not its subchart
    assert os.path.basename(str(chart.ref)) == "demo-service"
    [call] = calls()
    assert call["args"][:3] == ["pull", OCI_CHART, "--untar"]
    assert call["args"][-2:] == ["--version", "2.0.0-some-branch"]
    assert call["registry_config"] == str(helm_api.registry_config_file)
    assert call["registry_config_content"] == '{"auths": {}}'
    assert logger.logged("info", "(digest sha256:0123abcd)")
    assert not logger.logged("warning", "")


def test_pull_without_registry_config(fake_helm, monkeypatch):
    """Without registry configuration, the chart is pulled without Helm registry configuration"""
    executable, calls = fake_helm
    monkeypatch.delenv("HELM_REGISTRY_CONFIG", raising=False)
    helm_api = HelmAPI(FakeLogger(), helm_executable=executable)
    assert asyncio.run(helm_api.fetch_charts([(OCI_CHART, "1.0.0")])) == []
    assert calls()[0]["registry_config"] is None


def test_each_chart_is_fetched_once(fake_helm):
    """Each chart reference and version is pulled once, also over several calls"""
    executable, calls = fake_helm
    helm_api = HelmAPI(FakeLogger(), helm_executable=executable)
    keys = [(OCI_CHART, "1.0.0"), (OCI_CHART, "1.0.0"), (OCI_CHART, "1.1.0")]
    assert asyncio.run(helm_api.fetch_charts(keys)) == []
    # A later goal runs in a new event loop and uses the cached charts
    assert asyncio.run(helm_api.fetch_charts(keys)) == []
    assert len(calls()) == 2


def test_latest_version_is_pulled_with_warning(fake_helm):
    """Without version, the latest release is pulled and a warning is logged"""
    executable, calls = fake_helm
    logger = FakeLogger()
    helm_api = HelmAPI(logger, helm_executable=executable)
    assert asyncio.run(helm_api.fetch_charts([(OCI_CHART, None)])) == []
    assert "--version" not in calls()[0]["args"]
    assert logger.logged("warning", "No version given")


def test_failed_pull_fails_only_its_releases(fake_helm, local_chart):
    """A failed pull is logged and fails only the releases of its chart, other charts are fetched"""
    executable, _ = fake_helm
    logger = FakeLogger()
    helm_api = HelmAPI(logger, helm_executable=executable)
    missing = "oci://registry.example:5050/group/helm/missing"

    failed = asyncio.run(helm_api.fetch_charts([(missing, "1.0.0"), (str(local_chart), "0.1.0")]))

    assert failed == [(missing, "1.0.0")]
    assert (missing, "1.0.0") not in helm_api.charts
    assert (str(local_chart), "0.1.0") in helm_api.charts
    assert logger.logged("error", "'helm pull' failed: Error: " + missing + ": not found")

    release = HelmRelease(
        chart_ref=missing, chart_version="1.0.0", config_dict={}, namespace="default", release_name="release-missing"
    )
    [feedback] = asyncio.run(helm_api.install_releases_concurrently([release]))
    assert not feedback.operation_succeeded
    assert "Helm chart could not be fetched" in feedback.message


def test_local_chart(local_chart):
    """A local chart in the requested version is fetched without warning"""
    logger = FakeLogger()
    helm_api = HelmAPI(logger)
    assert asyncio.run(helm_api.fetch_charts([(str(local_chart), "0.1.0")])) == []
    assert str(helm_api.charts[(str(local_chart), "0.1.0")].metadata.name) == "local-chart"
    assert not logger.logged("warning", "")


def test_local_chart_with_other_version_warns(local_chart):
    """A local chart with another version than requested is fetched with a warning"""
    logger = FakeLogger()
    helm_api = HelmAPI(logger)
    assert asyncio.run(helm_api.fetch_charts([(str(local_chart), "0.2.0")])) == []
    assert logger.logged("warning", "has version '0.1.0', but version '0.2.0' was requested")


def test_missing_local_chart_fails(tmp_path):
    """A local chart that does not exist cannot be fetched and an error is logged"""
    logger = FakeLogger()
    helm_api = HelmAPI(logger)
    key = (str(tmp_path / "no-chart.tgz"), "1.0.0")
    assert asyncio.run(helm_api.fetch_charts([key])) == [key]
    assert logger.logged("error", "does not exist")


@pytest.mark.parametrize(
    "credentials, password",
    [
        ({"username": "user", "password": "secret", "auth": "unused"}, "secret"),
        ({"auth": base64.b64encode(b"user:secret:with:colons").decode()}, "secret:with:colons"),
        ({}, None),
    ],
)
def test_registry_password(credentials, password):
    """The registry password is taken from 'password', else from 'auth' after 'user:', and is None without credentials"""
    pytest.importorskip("application_manager_interfaces")
    from application_manager.application_manager import get_registry_password

    assert get_registry_password({"registry.example:5050": credentials}, "https://other.example/mlflow") == password


def test_registry_password_prefers_host_of_url():
    """The password of the registry on the host of the URL is preferred, otherwise the one of the first registry is used"""
    pytest.importorskip("application_manager_interfaces")
    from application_manager.application_manager import get_registry_password

    registry_auths = {
        "ghcr.io": {"password": "github-token"},
        "gitlab.example:5050": {"password": "gitlab-token"},
        "https://index.docker.io/v1/": {"password": "docker-token"},
    }
    assert get_registry_password(registry_auths, "https://gitlab.example/api/v4/projects/1/ml/mlflow") == "gitlab-token"
    assert get_registry_password(registry_auths, "https://index.docker.io/v2/") == "docker-token"
    assert get_registry_password(registry_auths, "https://unknown.example") == "github-token"
