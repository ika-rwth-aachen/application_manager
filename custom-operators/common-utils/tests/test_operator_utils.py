# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

"""Tests of the configuration, chart lookup, and ROS parameter updates of the operators (run with pytest in 'common-utils')."""

import asyncio
import json
import logging
import types

import kopf
import pytest
import yaml
from helm_api import ChartFetchError
from operator_utils import (
    escape_helm_template,
    fetch_charts,
    get_chart_and_version,
    get_registry_chart,
    HelmReleaseDefinition,
    load_operator_config,
    OperatorConfig,
    ROS_PARAMETERS_CHECKSUM_ANNOTATION,
    set_ros_parameters_checksum,
    unescape_helm_template,
    update_ros_parameters,
)

REGISTRY_CHART = ("oci://ghcr.io/x/helm/service", "2.0.0-branch")


@pytest.mark.parametrize(
    "entries, expected",
    [
        (None, None),
        ([{"type": "TYPE_OTHER", "chart": "oci://ghcr.io/x/helm/other", "chart_version": "1.0.0"}], None),
        (
            [{"type": "TYPE_SERVICE", "chart": "oci://ghcr.io/x/helm/service", "chart_version": "2.0.0-branch"}],
            REGISTRY_CHART,
        ),
        # without 'chart', the default chart of the type is unknown to the operator
        ([{"type": "TYPE_SERVICE", "chart_version": 1.5}], None),
        ([{"type": "TYPE_SERVICE", "chart": "/charts/service-1.0.0.tgz"}], ("/charts/service-1.0.0.tgz", None)),
    ],
)
def test_registry_chart(entries, expected):
    """The application registry interface of the operator gives the chart of a type only in an entry with 'chart'"""
    assert get_registry_chart("TYPE_SERVICE", entries) == expected


@pytest.mark.parametrize(
    "entry, message",
    [
        ({"type": "TYPE_SERVICE", "chart_name": "service-helm"}, "'chart_name', which is no longer supported"),
        ({"type": "TYPE_SERVICE", "chart": "oci://ghcr.io/x/helm/service:1.0.0"}, "contains a tag"),
        ({"type": "TYPE_SERVICE", "chart": "service-helm"}, "neither an OCI reference"),
        ({"type": "TYPE_SERVICE", "chart": "oci://ghcr.io"}, "Invalid OCI chart reference"),
        ({"type": "TYPE_SERVICE", "chart_versio": "1.0.0"}, "unknown keys"),
    ],
)
def test_invalid_registry_entry_is_permanent_error(entry, message):
    """Invalid entries (removed key 'chart_name', tag, invalid reference, unknown keys) raise a kopf.PermanentError"""
    with pytest.raises(kopf.PermanentError, match=message):
        get_registry_chart("TYPE_SERVICE", [entry])


@pytest.mark.parametrize(
    "charts, expected",
    [
        # the chart of the Custom Resource takes precedence over the application registry interface of the operator
        (
            {"TYPE_SERVICE": {"chart": "oci://ghcr.io/y/helm/service", "chartVersion": "3.0.0"}},
            ("oci://ghcr.io/y/helm/service", "3.0.0"),
        ),
        (
            {"TYPE_SERVICE": {"chart": "oci://ghcr.io/y/helm/service", "chartVersion": None}},
            ("oci://ghcr.io/y/helm/service", None),
        ),
        (
            {"TYPE_SERVICE": {"chart": "oci://ghcr.io/y/helm/service", "chartVersion": 1.5}},
            ("oci://ghcr.io/y/helm/service", "1.5"),
        ),
        # without chart of the type, the chart of the application registry interface is used
        ({"TYPE_OTHER": {"chart": "oci://ghcr.io/y/helm/other"}}, REGISTRY_CHART),
        (None, REGISTRY_CHART),
    ],
)
def test_chart_of_custom_resource(charts, expected):
    """A Helm release is installed with the chart in 'spec.charts', otherwise with the chart of the registry"""
    spec = {"charts": charts} if charts is not None else {}
    assert get_chart_and_version(spec, "TYPE_SERVICE", {"TYPE_SERVICE": REGISTRY_CHART}) == expected


@pytest.mark.parametrize(
    "charts, message",
    [
        ({"TYPE_SERVICE": {"chartVersion": "1.0.0"}}, "has no 'chart'"),
        ({"TYPE_SERVICE": {"chart": "oci://ghcr.io/y/helm/service:1.0.0"}}, "spec.charts.TYPE_SERVICE.*contains a tag"),
        ({"TYPE_OTHER": {"chart": "oci://ghcr.io/y/helm/other"}}, "No chart for 'TYPE_SERVICE'"),
    ],
)
def test_missing_or_invalid_chart_of_custom_resource_is_permanent_error(charts, message):
    """A Custom Resource with an invalid chart or without chart (and none in the registry) cannot be reconciled"""
    with pytest.raises(kopf.PermanentError, match=message):
        get_chart_and_version({"charts": charts}, "TYPE_SERVICE", {})


class FakeHelmAPI:
    """Chart cache of the Helm API: charts in 'cached' are returned without fetching, the chart 'missing' fails"""

    def __init__(self, cached=()):
        """Starts with the given charts (chart reference and version) in the cache"""
        self.cached = set(cached)
        self.fetched = []

    def has_chart(self, chart_ref, version=None):
        """Whether the chart is in the cache"""
        return (chart_ref, version) in self.cached

    async def get_chart(self, chart_ref, version=None):
        """Returns the chart, fetching it (recorded in 'fetched') if it is not in the cache"""
        if (chart_ref, version) not in self.cached:
            if chart_ref.endswith("/missing"):
                raise ChartFetchError(f"'helm pull' of chart '{chart_ref}' failed")
            self.fetched.append((chart_ref, version))
            self.cached.add((chart_ref, version))
        return f"chart {chart_ref}:{version}"


RELEASE_DEFINITIONS = (
    HelmReleaseDefinition(spec_key="service", app_type="TYPE_SERVICE"),
    HelmReleaseDefinition(spec_key="watcher", app_type="TYPE_WATCHER", release_suffix="-watcher"),
)
EVAL_CONTEXT = {"plural": "services", "name": "service", "namespace": "default", "handler": "reconcile", "generation": 1}


def get_eval_lines(caplog, event):
    """Structured log lines of an event for the evaluation"""
    records = [json.loads(record.getMessage().removeprefix("[EVAL] ")) for record in caplog.records if record.name == "eval"]
    return [record for record in records if record["event"] == event]


def test_fetch_charts_pulls_only_charts_not_fetched_before(caplog):
    """Charts fetched before (e.g., at startup) are taken from the cache, others are pulled once and logged"""
    caplog.set_level(logging.INFO)
    helm_api = FakeHelmAPI(cached=[("oci://ghcr.io/x/helm/watcher", "1.0.0")])
    memo = types.SimpleNamespace(helm_api=helm_api, registry_charts={"TYPE_WATCHER": ("oci://ghcr.io/x/helm/watcher", "1.0.0")})
    spec = {"charts": {"TYPE_SERVICE": {"chart": "oci://ghcr.io/x/helm/service", "chartVersion": "2.0.0"}}}

    for _ in range(2):
        charts = asyncio.run(fetch_charts(memo, RELEASE_DEFINITIONS, spec, logging.getLogger(), "[Test]", EVAL_CONTEXT))
        assert charts == {
            "TYPE_SERVICE": "chart oci://ghcr.io/x/helm/service:2.0.0",
            "TYPE_WATCHER": "chart oci://ghcr.io/x/helm/watcher:1.0.0",
        }
    assert helm_api.fetched == [("oci://ghcr.io/x/helm/service", "2.0.0")]
    [line] = get_eval_lines(caplog, "op_chart_fetch")
    assert line["app_type"] == "TYPE_SERVICE" and line["version"] == "2.0.0" and line["succeeded"] is True
    assert line["generation"] == 1 and "error" not in line


def test_fetch_charts_failure_is_logged_and_raised(caplog):
    """A chart which cannot be fetched fails the reconciliation (kopf retries it), logged for the evaluation"""
    caplog.set_level(logging.INFO)
    memo = types.SimpleNamespace(helm_api=FakeHelmAPI(), registry_charts={"TYPE_WATCHER": ("oci://ghcr.io/x/helm/watcher", None)})
    spec = {"charts": {"TYPE_SERVICE": {"chart": "oci://ghcr.io/x/helm/missing"}}}
    with pytest.raises(ChartFetchError, match="missing"):
        asyncio.run(fetch_charts(memo, RELEASE_DEFINITIONS, spec, logging.getLogger(), "[Test]", EVAL_CONTEXT))
    lines = {line["app_type"]: line for line in get_eval_lines(caplog, "op_chart_fetch")}
    assert lines["TYPE_SERVICE"]["succeeded"] is False and "ChartFetchError" in lines["TYPE_SERVICE"]["error"]
    assert lines["TYPE_WATCHER"]["succeeded"] is True


def test_fetch_charts_without_chart_changes_nothing():
    """Without chart of a type, no chart is fetched at all"""
    helm_api = FakeHelmAPI()
    memo = types.SimpleNamespace(helm_api=helm_api, registry_charts={})
    spec = {"charts": {"TYPE_SERVICE": {"chart": "oci://ghcr.io/x/helm/service"}}}
    with pytest.raises(kopf.PermanentError, match="No chart for 'TYPE_WATCHER'"):
        asyncio.run(fetch_charts(memo, RELEASE_DEFINITIONS, spec, logging.getLogger(), "[Test]", EVAL_CONTEXT))
    assert helm_api.fetched == []


CONFIG_VARIABLES = (
    "SECRET_CREDENTIALS_APP_REGISTRY",
    "CONFIGMAP_APPLICATION_REGISTRY_INTERFACE",
    "NAMESPACE",
    "RELEASE_READY_TIMEOUT",
)


@pytest.fixture
def namespace_file(tmp_path):
    """File with the namespace of the pod, as mounted with the token of its service account"""
    path = tmp_path / "namespace"
    path.write_text("operators")
    return str(path)


def test_operator_config_defaults_outside_pod(tmp_path):
    """Without environment variables and outside a pod, the defaults apply: no ConfigMap, i.e., charts of the Custom Resources"""
    assert load_operator_config({}, str(tmp_path / "missing")) == OperatorConfig(
        secret_credentials_app_registry="registry-credentials",
        configmap_application_registry_interface=None,
        namespace="default",
        release_ready_timeout=60.0,
    )


def test_operator_config_from_environment(namespace_file):
    """The environment variables set the configuration, NAMESPACE takes precedence over the namespace of the pod"""
    environ = dict(zip(CONFIG_VARIABLES, ("credentials", "application-registry-interface", "its", "30")))
    assert load_operator_config(environ, namespace_file) == OperatorConfig(
        "credentials", "application-registry-interface", "its", 30.0
    )


def test_operator_config_empty_variables_in_pod(namespace_file):
    """Empty environment variables count as unset; in a pod, the namespace is the namespace of the pod"""
    environ = {variable: "" for variable in CONFIG_VARIABLES}
    assert load_operator_config(environ, namespace_file) == OperatorConfig("registry-credentials", None, "operators", 60.0)


@pytest.mark.parametrize("value", ["sixty", "-1", "nan"])
def test_operator_config_invalid_release_ready_timeout(namespace_file, value):
    """A release ready timeout which is no non-negative number raises a kopf.PermanentError"""
    with pytest.raises(kopf.PermanentError, match=f"RELEASE_READY_TIMEOUT .* got '{value}'"):
        load_operator_config({"RELEASE_READY_TIMEOUT": value}, namespace_file)


def build_service_values(ros_parameters: dict) -> dict:
    """Helm values of an ITS service as the application manager generates them"""
    ros_parameter_file = yaml.safe_dump({"node": {"ros__parameters": ros_parameters}}, sort_keys=False)
    return {"openadservice": {"name": "service", "rosParamFileData": escape_helm_template(ros_parameter_file)}}


def get_ros_parameters(service_values: dict) -> dict:
    """ROS parameters of the ROS parameter file in the Helm values of an ITS service"""
    return yaml.safe_load(unescape_helm_template(service_values["openadservice"]["rosParamFileData"]))["node"]["ros__parameters"]


def test_update_ros_parameters_merges_recursively():
    """New ROS parameters are merged recursively into the ROS parameter file, other Helm values are kept"""
    values = build_service_values({"output_frame": "map", "additional_inputs": {"mode": "dynamic", "length": 0}})
    update_ros_parameters(values, {"additional_inputs": {"topics_cam": ["/cv_1/cam"]}})
    assert get_ros_parameters(values) == {
        "output_frame": "map",
        "additional_inputs": {"mode": "dynamic", "length": 0, "topics_cam": ["/cv_1/cam"]},
    }
    assert values["openadservice"]["name"] == "service"


def test_update_ros_parameters_keeps_braces_escaped():
    """Braces of Helm templates stay escaped in the updated ROS parameter file"""
    values = build_service_values({"text": "{{ .Values.name }} and {{"})
    update_ros_parameters(values, {"bridge": {"ros2mqtt": {"ros_topics": ["/a"]}}})
    ros_parameter_file = values["openadservice"]["rosParamFileData"]
    assert "{{" not in ros_parameter_file.replace('{{ "{{" }}', "")
    assert get_ros_parameters(values)["text"] == "{{ .Values.name }} and {{"


@pytest.mark.parametrize(
    "values",
    [
        None,
        {},
        {"openadservice": {"name": "service"}},
        # former flat Helm values of the legacy charts
        {"rosConfigAsLiteralString": "node:\n  ros__parameters:\n    a: 1\n"},
    ],
)
def test_update_ros_parameters_without_ros_parameter_file_is_permanent_error(values):
    """Helm values without 'openadservice.rosParamFileData' raise a kopf.PermanentError"""
    with pytest.raises(kopf.PermanentError, match="openadservice.rosParamFileData"):
        update_ros_parameters(values, {"a": 2})


@pytest.mark.parametrize(
    "ros_parameter_file, message",
    [
        ("a: [", "Cannot parse"),
        ("a:\n  ros__parameters: {}\nb:\n  ros__parameters: {}\n", "exactly one ROS node entry"),
        ("node:\n  parameters: {}\n", "ros__parameters"),
    ],
)
def test_update_ros_parameters_with_invalid_file_is_permanent_error(ros_parameter_file, message):
    """An invalid ROS parameter file raises a kopf.PermanentError"""
    with pytest.raises(kopf.PermanentError, match=message):
        update_ros_parameters({"openadservice": {"rosParamFileData": ros_parameter_file}}, {"a": 2})


def get_ros_parameters_checksum(service_values: dict) -> str:
    """Checksum of the ROS parameter file in the pod template overrides of an ITS service"""
    pod_metadata = service_values["openadservice"]["overrides"]["deployment"]["spec"]["template"]["metadata"]
    return pod_metadata["annotations"][ROS_PARAMETERS_CHECKSUM_ANNOTATION]


def test_ros_parameters_checksum_changes_only_with_ros_parameters():
    """The checksum is the same for the same ROS parameters and differs for changed ones"""
    checksums = []
    for topics in (["/a"], ["/a"], ["/a", "/b"]):
        values = build_service_values({"bridge": {}})
        update_ros_parameters(values, {"bridge": {"ros2mqtt": {"ros_topics": topics}}})
        set_ros_parameters_checksum(values)
        checksums.append(get_ros_parameters_checksum(values))
    assert checksums[0] == checksums[1] != checksums[2]


def test_ros_parameters_checksum_keeps_other_overrides():
    """Overrides of the Helm values (e.g., other pod annotations) are kept"""
    values = build_service_values({"a": 1})
    values["openadservice"]["overrides"] = {
        "deployment": {"spec": {"strategy": {"type": "Recreate"}, "template": {"metadata": {"annotations": {"x": "y"}}}}},
        "service": {"spec": {"type": "NodePort"}},
    }
    set_ros_parameters_checksum(values)
    overrides = values["openadservice"]["overrides"]
    assert overrides["deployment"]["spec"]["strategy"] == {"type": "Recreate"}
    assert overrides["deployment"]["spec"]["template"]["metadata"]["annotations"]["x"] == "y"
    assert overrides["service"] == {"spec": {"type": "NodePort"}}
    assert len(get_ros_parameters_checksum(values)) == 64


@pytest.mark.parametrize("text", ["", "a", "{{", "{{{", "a{{b}}c", '{{ "{{" }}', "{ {{ }}"])
def test_unescape_reverts_escape(text):
    """Unescaping reverts the escaping of Helm template braces"""
    assert unescape_helm_template(escape_helm_template(text)) == text
