# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

"""Tests of the chart fetching of the operators with a fake 'helm' executable (run with pytest in 'common-utils')."""

import asyncio
import json
import logging
import os
import pathlib
import stat
import sys

import pytest
from helm_api import ChartFetchError, HelmAPI

# Fake 'helm' ('version' for the pyhelm3 client, 'pull', 'show chart'): records its arguments and registry
# configuration; 'pull' unpacks a chart with a subchart (as the service charts vendor 'openadservice') and reports a
# digest like Helm 3 (on stderr). Fails for the chart 'missing'.
FAKE_HELM = f"""#!{sys.executable}
import json, os, pathlib, sys
args = sys.argv[1:]
record = pathlib.Path(os.environ["FAKE_HELM_RECORD"])
config = os.environ.get("HELM_REGISTRY_CONFIG")
with record.open("a") as file:
    registry_config = pathlib.Path(config).read_text() if config else None
    file.write(json.dumps({{"args": args, "registry_config": registry_config}}) + "\\n")
if args[0] == "version":
    print("v3.20.2", end="")
elif args[0] == "pull":
    reference = args[1]
    name = reference.rsplit("/", 1)[-1]
    if name == "missing":
        print("Error: not found", file=sys.stderr)
        sys.exit(1)
    destination = pathlib.Path(args[args.index("--destination") + 1])
    version = args[args.index("--version") + 1] if "--version" in args else "1.0.0"
    subchart_dir = destination / name / "charts" / "openadservice"
    for chart_dir, chart_name in ((destination / name, name), (subchart_dir, "openadservice")):
        chart_dir.mkdir(parents=True)
        (chart_dir / "Chart.yaml").write_text(f"apiVersion: v2\\nname: {{chart_name}}\\nversion: {{version}}\\n")
    print(f"Pulled: {{reference[len('oci://'):]}}:{{version}}", file=sys.stderr)
    print("Digest: sha256:0123abcd", file=sys.stderr)
elif args[0] == "show" and args[1] == "chart":
    print(pathlib.Path(args[2], "Chart.yaml").read_text() if pathlib.Path(args[2]).is_dir() else "")
"""


@pytest.fixture
def fake_helm(tmp_path, monkeypatch):
    """Puts the fake 'helm' first in PATH and returns a function reading its recorded calls"""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    helm = bin_dir / "helm"
    helm.write_text(FAKE_HELM)
    helm.chmod(helm.stat().st_mode | stat.S_IEXEC)
    record = tmp_path / "record.jsonl"
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_HELM_RECORD", str(record))
    return lambda: [json.loads(line) for line in record.read_text().splitlines()] if record.exists() else []


def test_registry_config_is_private(fake_helm):
    """The working directory and the registry configuration file are only accessible by their owner"""
    helm_api = HelmAPI(registry_config='{"auths": {}}')
    assert stat.S_IMODE(helm_api.work_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(helm_api.registry_config_file.stat().st_mode) == 0o600


def test_pull_oci_chart_with_registry_config(fake_helm, caplog):
    """An OCI chart is pulled in the given version with the registry configuration, without logging credentials"""
    caplog.set_level(logging.INFO)
    registry_config = '{"auths": {"gitlab.example:5050": {"auth": "dXNlcjpzZWNyZXQ="}}}'
    helm_api = HelmAPI(registry_config=registry_config)
    chart = asyncio.run(helm_api.fetch_chart("oci://gitlab.example:5050/group/helm/object-fusion", "1.4.0-branch"))
    assert pathlib.Path(chart.ref).name == "object-fusion"
    assert chart.metadata.name == "object-fusion"
    pull = next(call for call in fake_helm() if call["args"][0] == "pull")
    assert pull["args"][1:] == [
        "oci://gitlab.example:5050/group/helm/object-fusion",
        "--untar",
        "--destination",
        pull["args"][4],
        "--version",
        "1.4.0-branch",
    ]
    assert pull["registry_config"] == registry_config
    assert "digest sha256:0123abcd" in caplog.text
    assert "c2VjcmV0" not in caplog.text and "dXNlcjpzZWNyZXQ=" not in caplog.text


def test_pull_without_version_warns(fake_helm, caplog):
    """Without version, the latest release is pulled and a warning is logged"""
    asyncio.run(HelmAPI().fetch_chart("oci://ghcr.io/x/helm/service"))
    assert "No version given" in caplog.text
    assert "--version" not in next(call for call in fake_helm() if call["args"][0] == "pull")["args"]


def test_failed_pull_raises(fake_helm):
    """A failed pull raises a ChartFetchError"""
    with pytest.raises(ChartFetchError, match="not found"):
        asyncio.run(HelmAPI().fetch_chart("oci://ghcr.io/x/helm/missing", "1.0.0"))


def test_local_chart_is_used_directly(fake_helm, tmp_path):
    """A local chart directory is used without pulling"""
    chart_dir = tmp_path / "local-chart"
    chart_dir.mkdir()
    (chart_dir / "Chart.yaml").write_text("apiVersion: v2\nname: local-chart\nversion: 0.1.0\n")
    chart = asyncio.run(HelmAPI().fetch_chart(str(chart_dir), "0.1.0"))
    assert pathlib.Path(chart.ref) == chart_dir
    assert not [call for call in fake_helm() if call["args"][0] == "pull"]


def test_missing_local_chart_raises(fake_helm, tmp_path):
    """A missing local chart raises a ChartFetchError"""
    with pytest.raises(ChartFetchError, match="does not exist"):
        asyncio.run(HelmAPI().fetch_chart(str(tmp_path / "missing.tgz"), "1.0.0"))


def test_get_chart_fetches_each_chart_once(fake_helm):
    """Concurrent and later requests of a chart are served by one pull; another version is pulled separately"""
    helm_api = HelmAPI()

    async def get_charts():
        return await asyncio.gather(
            *(helm_api.get_chart("oci://ghcr.io/x/helm/service", "1.0.0") for _ in range(3)),
            helm_api.get_chart("oci://ghcr.io/x/helm/service", "2.0.0"),
        )

    assert not helm_api.has_chart("oci://ghcr.io/x/helm/service", "1.0.0")
    charts = asyncio.run(get_charts())
    assert charts[0] is charts[1] is charts[2] and charts[3] is not charts[0]
    assert asyncio.run(helm_api.get_chart("oci://ghcr.io/x/helm/service", "1.0.0")) is charts[0]
    assert helm_api.has_chart("oci://ghcr.io/x/helm/service", "1.0.0")
    pulls = [call["args"] for call in fake_helm() if call["args"][0] == "pull"]
    assert sorted(args[-1] for args in pulls) == ["1.0.0", "2.0.0"]


def test_get_chart_does_not_cache_failures(fake_helm):
    """A failed fetch is not cached: the next request tries again"""
    helm_api = HelmAPI()
    for _ in range(2):
        with pytest.raises(ChartFetchError, match="not found"):
            asyncio.run(helm_api.get_chart("oci://ghcr.io/x/helm/missing", "1.0.0"))
    assert len([call for call in fake_helm() if call["args"][0] == "pull"]) == 2
    assert not helm_api.has_chart("oci://ghcr.io/x/helm/missing", "1.0.0")
