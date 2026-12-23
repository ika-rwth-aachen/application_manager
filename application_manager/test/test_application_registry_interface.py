# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

"""Tests of the application registry interface (Helm chart references and container images per type)"""

import pytest
from application_manager.application_registry_interface import ApplicationRegistryInterface, validate_chart_reference

# chart in an OCI registry with port, e.g., a self-hosted container registry
OCI_OBJECT_FUSION = "oci://registry.example:5050/group/object_fusion/helm/object-fusion"

INTERFACE_YAML = f"""
helm_charts:
  - type: "TYPE_OBJECT_FUSION"
    chart: "{OCI_OBJECT_FUSION}"
    chart_version: "1.0.0-feature"
  - type: "TYPE_MQTT"
    chart_version: "2.5.2"
  - type: "TYPE_OUSTER_LIDAR"
    chart: "/charts/ouster-lidar-1.0.0-feature.tgz"

container_images:
  - type: "TYPE_OBJECT_FUSION"
    image: "registry.localhost:5000/object_fusion:latest"
    image_pull_policy: "Always"
"""


def test_chart_and_version_from_entry():
    """The chart and version of a matching entry override the default chart"""
    interface = ApplicationRegistryInterface.from_yaml(INTERFACE_YAML)
    assert interface.get_chart_and_version("oci://default/chart", "TYPE_OBJECT_FUSION") == (OCI_OBJECT_FUSION, "1.0.0-feature")


def test_default_chart_if_entry_has_only_version():
    """An entry with only a version uses the default chart of the type in that version"""
    interface = ApplicationRegistryInterface.from_yaml(INTERFACE_YAML)
    assert interface.get_chart_and_version("oci://default/mqtt-client", "TYPE_MQTT") == ("oci://default/mqtt-client", "2.5.2")


def test_local_chart_without_version():
    """An entry with a local chart and without version gives the local chart and no version"""
    interface = ApplicationRegistryInterface.from_yaml(INTERFACE_YAML)
    assert interface.get_chart_and_version("oci://default/ouster-lidar", "TYPE_OUSTER_LIDAR") == (
        "/charts/ouster-lidar-1.0.0-feature.tgz",
        None,
    )


def test_default_chart_and_latest_version_without_entry():
    """Without matching entry, the default chart is used in the latest version (no version)"""
    interface = ApplicationRegistryInterface.from_yaml(INTERFACE_YAML)
    assert interface.get_chart_and_version("oci://default/chart", "TYPE_UNKNOWN") == ("oci://default/chart", None)


def test_chart_of_entry_for_type_without_default_chart():
    """A type without default chart uses the chart of its entry"""
    interface = ApplicationRegistryInterface.from_yaml(INTERFACE_YAML)
    assert interface.get_chart_and_version(None, "TYPE_OBJECT_FUSION") == (OCI_OBJECT_FUSION, "1.0.0-feature")


@pytest.mark.parametrize("entry_type", ["TYPE_UNKNOWN", "TYPE_MQTT"])
def test_type_without_default_chart_needs_chart_in_entry(entry_type):
    """A type without default chart and without chart in its entry (no entry or only a version) has no chart"""
    interface = ApplicationRegistryInterface.from_yaml(INTERFACE_YAML)
    with pytest.raises(ValueError, match=f"No chart for type '{entry_type}'.*specify 'chart'"):
        interface.get_chart_and_version(None, entry_type)


def test_container_image_of_entry():
    """The container image and pull policy of a matching entry are returned"""
    interface = ApplicationRegistryInterface.from_yaml(INTERFACE_YAML)
    assert interface.get_container_image_and_pull_policy("TYPE_OBJECT_FUSION") == (
        "registry.localhost:5000/object_fusion:latest",
        "Always",
    )


def test_no_container_image_without_entry():
    """Without matching entry, neither container image nor pull policy is returned"""
    # the chart's image is used, which matches its launch command
    interface = ApplicationRegistryInterface.from_yaml(INTERFACE_YAML)
    assert interface.get_container_image_and_pull_policy("TYPE_MQTT") == (None, None)


@pytest.mark.parametrize("content", ["", "helm_charts:\ncontainer_images:\n", "helm_charts: []\n"])
def test_empty_interface(content):
    """Empty content or empty sections give an interface without Helm chart and container image entries"""
    interface = ApplicationRegistryInterface.from_yaml(content)
    assert interface.helm_charts == []
    assert interface.container_images == []


def test_chart_name_is_rejected():
    """The removed key 'chart_name' in a Helm chart entry is rejected"""
    content = 'helm_charts:\n  - type: "TYPE_MQTT"\n    chart_name: "mqtt-client-helm"\n    chart_version: "1.1.0"\n'
    with pytest.raises(ValueError, match="'chart_name', which is no longer supported"):
        ApplicationRegistryInterface.from_yaml(content)


def test_unknown_key_is_rejected():
    """Unknown keys in an entry are rejected"""
    content = 'container_images:\n  - type: "TYPE_MQTT"\n    imagePullPolicy: "Always"\n'
    with pytest.raises(ValueError, match=r"unknown keys \['imagePullPolicy'\]"):
        ApplicationRegistryInterface.from_yaml(content)


@pytest.mark.parametrize(
    "content",
    [
        "helm_charts:\n  - chart: oci://ghcr.io/owner/chart\n",
        "helm_charts:\n  - TYPE_MQTT\n",
        "- TYPE_MQTT\n",
        "helm_charts: [\n",
    ],
)
def test_malformed_content_is_rejected(content):
    """Entries without type, non-mapping entries, non-mapping content and invalid YAML are rejected"""
    with pytest.raises(ValueError):
        ApplicationRegistryInterface.from_yaml(content)


def test_invalid_chart_reference_in_entry_is_rejected():
    """An entry whose chart is neither an OCI reference nor an absolute local path is rejected"""
    content = 'helm_charts:\n  - type: "TYPE_MQTT"\n    chart: "mqtt-client-helm"\n'
    with pytest.raises(ValueError, match="neither an OCI reference"):
        ApplicationRegistryInterface.from_yaml(content)


@pytest.mark.parametrize(
    "chart",
    [
        OCI_OBJECT_FUSION,
        "oci://ghcr.io/openads-project/point_cloud_object_detection/helm/point-cloud-object-detection",
        "oci://localhost:5000/chart",
        "/charts/object-fusion-1.0.0-feature.tgz",
        "/charts/object-fusion",
    ],
)
def test_valid_chart_references(chart):
    """OCI references without tag (also with registry port) and absolute local paths are valid chart references"""
    validate_chart_reference(chart)


@pytest.mark.parametrize(
    "chart, message",
    [
        (OCI_OBJECT_FUSION + ":1.0.0-feature", "contains a tag or digest"),
        ("oci://ghcr.io/owner/chart@sha256:0123", "contains a tag or digest"),
        ("oci://ghcr.io", "is invalid"),
        ("oci://registry.example:5050/", "is invalid"),
        ("oci://ghcr.io//chart", "is invalid"),
        ("https://charts.example.com/stable", "neither an OCI reference"),
        ("object-fusion-helm", "neither an OCI reference"),
        ("charts/object-fusion.tgz", "neither an OCI reference"),
    ],
)
def test_invalid_chart_references(chart, message):
    """OCI references with tag, digest or empty segments, other URLs and relative paths are invalid chart references"""
    with pytest.raises(ValueError, match=message):
        validate_chart_reference(chart)


def test_default_charts_of_services_are_valid():
    """The default charts of the ITS services and connections are valid OCI references, if public

    This includes the ITS services installed by the custom operators: the Application Manager gives their charts in
    the custom resources. Types without public chart have no default chart. Needs ROS 2 and
    application_manager_interfaces.
    """
    pytest.importorskip("rclpy")
    pytest.importorskip("application_manager_interfaces")
    from application_manager.connections.mqtt_connection import MQTTConnection
    from application_manager.services.cooperative_trajectory_planner_service import CooperativeTrajectoryPlannerService
    from application_manager.services.event_detector_database_service import EventDetectorDatabaseService
    from application_manager.services.event_detector_recording_trigger_service import EventDetectorRecordingTriggerService
    from application_manager.services.k8s_configmap_watcher_service import K8sConfigmapWatcherService
    from application_manager.services.object_fusion_service import ObjectFusionService
    from application_manager.services.ouster_lidar_driver_service import OusterLidarDriverService
    from application_manager.services.point_cloud_object_detection_service import PointCloudObjectDetectionService

    services = [
        CooperativeTrajectoryPlannerService(K8sConfigmapWatcherService()),
        EventDetectorDatabaseService(),
        EventDetectorRecordingTriggerService(),
        K8sConfigmapWatcherService(),
        ObjectFusionService(K8sConfigmapWatcherService()),
        OusterLidarDriverService(),
        PointCloudObjectDetectionService(),
        MQTTConnection(),
    ]
    without_default_chart = {"TYPE_COOPERATIVE_TRAJECTORY_PLANNER", "TYPE_OBJECT_FUSION", "TYPE_OUSTER_LIDAR"}
    for service in services:
        service_type = getattr(service, "app_type", None) or service.connection_type
        if service_type in without_default_chart:
            assert service.default_chart is None
            continue
        assert service.default_chart.startswith("oci://")
        validate_chart_reference(service.default_chart)
