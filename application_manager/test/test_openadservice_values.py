# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

"""Tests of the Helm values of the ITS services for their charts based on the OpenADS base chart 'openadservice'.

The values are checked as generated, without rendering the charts; whether they fit the charts is checked in the
cluster runs with the charts from the registries. The service tests need ROS and application_manager_interfaces and
are skipped otherwise.
"""

import types

import pytest
import yaml
from application_manager.utils import (
    build_openadservice_values,
    drop_none,
    escape_helm_template,
    get_ros_param_configmap_name,
    rfc1123_name,
)

NODE_LABEL_KEY = "profile"
# Charts of the types without public default chart, which the application registry interface has to specify
CHARTS_WITHOUT_DEFAULT = {
    "TYPE_COOPERATIVE_TRAJECTORY_PLANNER": "oci://registry.example/helm/cooperative-trajectory-planner",
    "TYPE_OBJECT_FUSION": "oci://registry.example/helm/object-fusion",
    "TYPE_OUSTER_LIDAR": "oci://registry.example/helm/ouster-lidar",
}
IMAGE_PULL_SECRET = "registry-credentials"


def get_ros_parameters(values: dict) -> dict:
    """ROS parameter file of the values ('openadservice.rosParamFileData')"""
    return yaml.safe_load(values["rosParamFileData"])


def assert_zenoh_client_of_router(values: dict, router_hostname: str) -> None:
    """Asserts that the service waits for and connects to the Zenoh router of its node without shared memory"""
    assert values["rmw"]["zenoh"]["router"]["host"] == router_hostname
    assert values["rmw"]["zenoh"]["configOverrides"] == {"transport/shared_memory/enabled": False}
    assert values["dependsOn"][0]["host"] == router_hostname
    assert values["shm"] is False


# --- Helpers -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name, expected",
    [
        ("My_Service.Config", "my-service-config"),
        ("--My Service--", "my-service"),
        ("mqtt-collective_srisu4-source", "mqtt-collective-srisu4-source"),
    ],
)
def test_rfc1123_name(name, expected):
    """Names are lowercased, with '_', '.' and other invalid characters replaced by '-' and without '-' at both ends"""
    assert rfc1123_name(name) == expected


LONG_NAMES = [
    "a" * 70,
    "object-fusion-" + "x" * 39 + "-" + "y" * 20,  # '-' at the cut (54 characters)
    "pcod-params-dynamic-model-upgrade-" + "node_" * 8,
]


@pytest.mark.parametrize("name", LONG_NAMES)
def test_rfc1123_name_of_long_names_is_shortened(name):
    """Long names are shortened to at most 63 characters, and a normalized name is not changed by normalizing it again"""
    assert len(rfc1123_name(name)) <= 63
    assert rfc1123_name(name) == rfc1123_name(rfc1123_name(name))


def test_ros_param_configmap_name():
    """The name of the ROS parameter ConfigMap is the normalized name with the normalized file name, at most 63 characters"""
    assert get_ros_param_configmap_name("Object_Fusion.A") == "object-fusion-a-params-yml"
    assert get_ros_param_configmap_name("ouster", "driver_params.yaml") == "ouster-driver-params-yaml"
    assert all(len(get_ros_param_configmap_name(name)) <= 63 for name in LONG_NAMES)


def test_ros_parameters_are_escaped_for_helm_template():
    """The ROS parameter file data is escaped, so that the chart renders '{{' in it literally"""
    data = "node:\n  ros__parameters:\n    text: '{{ .Values.name }} and {{'\n"
    values = build_openadservice_values(
        name="x",
        labels={},
        rmw_implementation="rmw_fastrtps_cpp",
        zenoh_router_node_id="node",
        zenoh_router_port=7447,
        ros_param_file_data=data,
    )["openadservice"]
    assert values["rosParamFileData"] == escape_helm_template(data)
    assert escape_helm_template("a: '{{ b }}'") == "a: '{{ \"{{\" }} b }}'"


def test_drop_none():
    """Entries with value None are removed from nested dicts, also from dicts in lists"""
    assert drop_none({"a": None, "b": {"c": None, "d": 1}, "e": [{"f": None}]}) == {"b": {"d": 1}, "e": [{}]}


def test_values_with_zenoh():
    """With Zenoh, the service waits for and connects to the Zenoh router of its node; values that are None are omitted"""
    values = build_openadservice_values(
        name="service",
        labels={"tag": "application-manager"},
        rmw_implementation="rmw_zenoh_cpp",
        zenoh_router_node_id="srisu_4",
        zenoh_router_port=7447,
        env={"NAME": "node", "NAMESPACE": None},
        node_selector={NODE_LABEL_KEY: "srisu_4"},
        depends_on=[{"host": "triton", "port": 8001}],
    )["openadservice"]
    assert values["rmw"]["zenoh"]["router"] == {"host": "zenoh-router-srisu-4", "port": 7447}
    assert values["rmw"]["zenoh"]["configOverrides"] == {"transport/shared_memory/enabled": False}
    assert values["dependsOn"] == [{"host": "zenoh-router-srisu-4", "port": 7447}, {"host": "triton", "port": 8001}]
    assert values["env"] == {"RMW_IMPLEMENTATION": "rmw_zenoh_cpp", "NAME": "node"}
    assert values["shm"] is False
    assert "image" not in values and "overrides" not in values and "imagePullSecrets" not in values


def test_values_without_zenoh_and_with_node_name():
    """Without Zenoh, no Zenoh router is configured; a node name is set by an override of the Deployment, not a node selector"""
    values = build_openadservice_values(
        name="service",
        labels={},
        rmw_implementation="rmw_fastrtps_cpp",
        zenoh_router_node_id="node",
        zenoh_router_port=7447,
        node_name="k3d-agent-0",
        image="image:tag",
        image_pull_secret="secret",
    )["openadservice"]
    assert "rmw" not in values and "dependsOn" not in values and "nodeSelector" not in values
    assert values["overrides"] == {"deployment": {"spec": {"template": {"spec": {"nodeName": "k3d-agent-0"}}}}}
    assert values["image"] == "image:tag"
    assert values["imagePullSecrets"] == ["secret"]


# --- Services ------------------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def ros_context():
    """Initializes rclpy for the tests of the module and shuts it down afterwards"""
    pytest.importorskip("application_manager_interfaces")
    import rclpy

    rclpy.init()
    yield
    rclpy.shutdown()


def create_parameter_node(node_name, parameter_overrides=None):
    """Creates a node providing the parameter helper of the Application Manager node, as the services use it

    Args:
        node_name (str): Name of the node
        parameter_overrides (list[rclpy.parameter.Parameter], optional): Values overriding the parameter defaults
    Returns:
        rclpy.node.Node: Node with the method 'declare_and_load_parameter' of the Application Manager node
    """
    application_manager = pytest.importorskip("application_manager.application_manager")
    import rclpy

    node = rclpy.create_node(node_name, parameter_overrides=parameter_overrides or [])
    helper = application_manager.ApplicationManagerNode.declare_and_load_parameter
    node.declare_and_load_parameter = types.MethodType(helper, node)
    return node


@pytest.fixture
def ros_node(ros_context):
    """New node per test, since the services declare their parameters on it"""
    node = create_parameter_node("test_openadservice_values")
    yield node
    node.destroy_node()


@pytest.fixture
def interface():
    """Returns an application registry interface with only the charts of the types without public default chart

    All other services use their default charts, and all services the images of their charts.
    """
    from application_manager.application_registry_interface import ApplicationRegistryInterface, HelmChartEntry

    return ApplicationRegistryInterface(
        helm_charts=[HelmChartEntry(type=entry_type, chart=chart) for entry_type, chart in CHARTS_WITHOUT_DEFAULT.items()]
    )


def setup_service(service, interface, ros_node=None):
    """Sets up an ITS service with Zenoh and the image pull secret, loading its parameters from the ROS node if given

    Args:
        service (BaseApplication): ITS service to set up
        interface (ApplicationRegistryInterface): Application registry interface of the service
        ros_node (rclpy.node.Node, optional): Node the service declares its parameters on (if it has parameters).
            Defaults to None, i.e., no parameters are loaded.
    Returns:
        BaseApplication: The set up ITS service
    """
    if ros_node is not None and hasattr(service, "load_parameters"):
        service.load_parameters(ros_node)
    service.setup(
        ros_middleware_implementation="rmw_zenoh_cpp",
        zenoh_router_port=7447,
        application_registry_interface=interface,
        image_pull_secret=IMAGE_PULL_SECRET,
    )
    return service


def test_object_fusion_and_watcher(ros_node, interface):
    """The Object Fusion runs on its node, and its watcher watches the ConfigMap the chart creates for its ROS parameters"""
    from application_manager.services.k8s_configmap_watcher_service import K8sConfigmapWatcherService
    from application_manager.services.object_fusion_service import ObjectFusionService

    watcher_service = K8sConfigmapWatcherService()
    watcher_service.load_parameters(ros_node)
    service = setup_service(ObjectFusionService(watcher_service), interface, ros_node)
    spec = service.generate_spec(
        k8s_node_label_key=NODE_LABEL_KEY,
        node_id="srisu4",
        location_id="intersection",
        requester_ids=["cv_1"],
        deployment_request_id="request",
        shutdown=False,
        namespace="default",
        topics_ego_data_requesters=None,
        topics_objectlist_requesters=None,
        topics_objectlist_location=["/srisu4/object_list"],
    )
    name = service.get_name("srisu4", "intersection")
    ros_node_name = service.get_ros_node_name("srisu4", "intersection")
    fused_object_list_topic, fused_trajectories_topic = service.get_output_topics("srisu4", "intersection")

    # the operator installs the Object Fusion with the chart of the application registry interface and the watcher
    # with its default chart, both in their latest version
    assert spec["charts"] == {
        "TYPE_OBJECT_FUSION": {"chart": CHARTS_WITHOUT_DEFAULT["TYPE_OBJECT_FUSION"], "chartVersion": None},
        "TYPE_K8S_CONFIGMAP_WATCHER": {"chart": watcher_service.default_chart, "chartVersion": None},
    }
    fusion = spec["objectFusion"]["openadservice"]
    assert fusion["name"] == name
    assert fusion["nodeSelector"] == {NODE_LABEL_KEY: "srisu4"}
    assert fusion["labels"]["tag"] == "application-manager"
    assert fusion["env"]["NAME"] == ros_node_name
    assert fusion["env"]["FUSED_OBJECT_LIST_TOPIC"] == fused_object_list_topic
    assert fusion["env"]["FUSED_TRAJECTORIES_TOPIC"] == fused_trajectories_topic
    assert fusion["env"]["RMW_IMPLEMENTATION"] == "rmw_zenoh_cpp"
    assert get_ros_parameters(fusion)[ros_node_name]["ros__parameters"]["additional_inputs"]["mode"] == "dynamic"
    assert_zenoh_client_of_router(fusion, "zenoh-router-srisu4")

    # The watcher watches the ConfigMap the chart creates for the parameters of the Object Fusion
    watcher = spec["k8sConfigmapWatcher"]["openadservice"]
    watcher_parameters = get_ros_parameters(watcher)[f"{ros_node_name}_watcher"]["ros__parameters"]
    assert watcher_parameters["configmap_name"] == get_ros_param_configmap_name(name)
    assert watcher_parameters["ros_params_file_name"] == "params.yml"
    assert watcher_parameters["target_ros_node"] == ros_node_name
    assert watcher["name"] == f"{name}-watcher"
    assert watcher["env"]["NAME"] == f"{ros_node_name}_watcher"
    assert watcher["nodeSelector"] == {NODE_LABEL_KEY: "srisu4"}
    assert (
        watcher["overrides"]["deployment"]["spec"]["template"]["spec"]["serviceAccountName"]
        == "service-account-configmap-watcher"
    )


def test_watcher_service_account_parameter(ros_context, interface):
    """The service account of the watcher is set by the parameter 'services.k8s_configmap_watcher.service_account_name'"""
    from application_manager.services.k8s_configmap_watcher_service import K8sConfigmapWatcherService
    from rclpy.parameter import Parameter

    node = create_parameter_node(
        "test_watcher_service_account",
        parameter_overrides=[Parameter("services.k8s_configmap_watcher.service_account_name", value="watcher-account")],
    )
    try:
        service = setup_service(K8sConfigmapWatcherService(), interface, node)
    finally:
        node.destroy_node()
    values = service.generate_helm_values(
        k8s_resource_name="object-fusion-srisu4-intersection-watcher",
        ros_node_name="watcher",
        node_selector={NODE_LABEL_KEY: "srisu4"},
        node_id="srisu4",
        namespace="default",
        configmap_name="object-fusion-srisu4-intersection-params-yml",
        target_ros_node="object_fusion",
    )["openadservice"]
    assert values["overrides"]["deployment"]["spec"]["template"]["spec"]["serviceAccountName"] == "watcher-account"


def test_cooperative_trajectory_planner(ros_node, interface):
    """The Cooperative Trajectory Planner keeps its default planning frame, and its watcher watches its ROS parameter ConfigMap"""
    from application_manager.services.cooperative_trajectory_planner_service import CooperativeTrajectoryPlannerService
    from application_manager.services.k8s_configmap_watcher_service import K8sConfigmapWatcherService

    service = setup_service(CooperativeTrajectoryPlannerService(K8sConfigmapWatcherService()), interface, ros_node)
    spec = service.generate_spec(
        k8s_node_label_key=NODE_LABEL_KEY,
        node_id="srisu4",
        location_id="intersection",
        requester_ids=["cv_1"],
        deployment_request_id="request",
        shutdown=False,
        namespace="default",
        topics_ego_data=["/cv_1/ego"],
        topics_route=["/cv_1/route"],
        topics_trajectory=["/cv_1/trajectory"],
        topics_objectlist_location=[],
    )
    name = service.get_name("srisu4", "intersection")
    ros_node_name = service.get_ros_node_name("srisu4", "intersection")
    assert spec["charts"] == {
        "TYPE_COOPERATIVE_TRAJECTORY_PLANNER": {
            "chart": CHARTS_WITHOUT_DEFAULT["TYPE_COOPERATIVE_TRAJECTORY_PLANNER"],
            "chartVersion": None,
        },
        "TYPE_K8S_CONFIGMAP_WATCHER": {
            "chart": service.k8s_configmap_watcher_service.default_chart,
            "chartVersion": None,
        },
    }
    planner = spec["cooperativeTrajectoryPlanner"]["openadservice"]
    assert planner["name"] == name
    assert planner["env"]["NAME"] == ros_node_name
    assert planner["env"]["USE_SIM_TIME"] is False
    # without the parameter, the planner keeps its own default frame
    assert "planning_frame" not in get_ros_parameters(planner)[ros_node_name]["ros__parameters"]
    assert_zenoh_client_of_router(planner, "zenoh-router-srisu4")
    watcher = spec["k8sConfigmapWatcher"]["openadservice"]
    watcher_parameters = get_ros_parameters(watcher)[f"{ros_node_name}_watcher"]["ros__parameters"]
    assert watcher_parameters["configmap_name"] == get_ros_param_configmap_name(name)


def test_cooperative_trajectory_planner_planning_frame_parameter(ros_context, interface):
    """The planning frame of the Cooperative Trajectory Planner is set by its parameter of the Application Manager

    The parameter is 'services.cooperative_trajectory_planner.planning_frame'.
    """
    from application_manager.services.cooperative_trajectory_planner_service import CooperativeTrajectoryPlannerService
    from application_manager.services.k8s_configmap_watcher_service import K8sConfigmapWatcherService
    from rclpy.parameter import Parameter

    node = create_parameter_node(
        "test_planning_frame",
        parameter_overrides=[Parameter("services.cooperative_trajectory_planner.planning_frame", value="carla_map")],
    )
    try:
        service = setup_service(CooperativeTrajectoryPlannerService(K8sConfigmapWatcherService()), interface, node)
    finally:
        node.destroy_node()
    spec = service.generate_spec(
        k8s_node_label_key=NODE_LABEL_KEY,
        node_id="srisu4",
        location_id="intersection",
        requester_ids=["cv_1"],
        deployment_request_id="request",
        shutdown=False,
        namespace="default",
        topics_ego_data=["/cv_1/ego"],
        topics_route=["/cv_1/route"],
        topics_trajectory=["/cv_1/trajectory"],
        topics_objectlist_location=[],
    )
    planner = spec["cooperativeTrajectoryPlanner"]["openadservice"]
    ros_parameters = get_ros_parameters(planner)[service.get_ros_node_name("srisu4", "intersection")]
    assert ros_parameters["ros__parameters"]["planning_frame"] == "carla_map"


@pytest.mark.parametrize("service_name", ["cooperative_trajectory_planner", "object_fusion", "ouster_lidar_driver"])
def test_service_without_default_chart_needs_registry_interface(service_name):
    """A service without public default chart cannot be set up without its chart in the application registry interface

    The ValueError aborts the DeploymentRequest with its message.
    """
    pytest.importorskip("rclpy")
    from application_manager.application_registry_interface import ApplicationRegistryInterface
    from application_manager.services.cooperative_trajectory_planner_service import CooperativeTrajectoryPlannerService
    from application_manager.services.k8s_configmap_watcher_service import K8sConfigmapWatcherService
    from application_manager.services.object_fusion_service import ObjectFusionService
    from application_manager.services.ouster_lidar_driver_service import OusterLidarDriverService

    service = {
        "cooperative_trajectory_planner": lambda: CooperativeTrajectoryPlannerService(K8sConfigmapWatcherService()),
        "object_fusion": lambda: ObjectFusionService(K8sConfigmapWatcherService()),
        "ouster_lidar_driver": OusterLidarDriverService,
    }[service_name]()
    with pytest.raises(ValueError, match=f"No chart for type '{service.app_type}'"):
        setup_service(service, ApplicationRegistryInterface())


def test_charts_of_custom_resource_follow_the_registry_interface(ros_node):
    """The custom resource gives the operator the charts as resolved with the application registry interface

    An entry with chart and version replaces the default chart, an entry with only a version pins the default chart.
    Withdrawing the requests leaves the charts unchanged.
    """
    from application_manager.application_registry_interface import ApplicationRegistryInterface
    from application_manager.services.k8s_configmap_watcher_service import K8sConfigmapWatcherService
    from application_manager.services.object_fusion_service import ObjectFusionService

    interface = ApplicationRegistryInterface.from_yaml("""
helm_charts:
  - type: "TYPE_OBJECT_FUSION"
    chart: "oci://registry.example/helm/object-fusion"
    chart_version: "1.0.0-feature"
  - type: "TYPE_K8S_CONFIGMAP_WATCHER"
    chart_version: "1.2.0"
""")
    watcher_service = K8sConfigmapWatcherService()
    service = setup_service(ObjectFusionService(watcher_service), interface, ros_node)
    arguments = {
        "k8s_node_label_key": NODE_LABEL_KEY,
        "node_id": "srisu4",
        "location_id": "intersection",
        "requester_ids": ["cv_1"],
        "deployment_request_id": "request",
        "namespace": "default",
        "topics_ego_data_requesters": None,
        "topics_objectlist_requesters": None,
        "topics_objectlist_location": [],
    }
    assert service.generate_spec(shutdown=False, **arguments)["charts"] == {
        "TYPE_OBJECT_FUSION": {"chart": "oci://registry.example/helm/object-fusion", "chartVersion": "1.0.0-feature"},
        "TYPE_K8S_CONFIGMAP_WATCHER": {"chart": watcher_service.default_chart, "chartVersion": "1.2.0"},
    }
    assert "charts" not in service.generate_spec(shutdown=True, **arguments)


def load_mqtt_connection(node_name, broker_nodes, already_bridged_topics=None):
    """Returns an MQTT Connection with the node label key NODE_LABEL_KEY, loading its parameters from a new ROS node

    Args:
        node_name (str): Name of the ROS node the MQTT Connection declares its parameters on
        broker_nodes (list[str]): Nodes running an MQTT broker, with the host 'mqtt-broker-<node>' and the port 1883
        already_bridged_topics (list[str], optional): Topics already bridged by the initial deployment
    Returns:
        MQTTConnection: MQTT Connection with loaded parameters
    """
    from application_manager.connections.mqtt_connection import MQTTConnection
    from rclpy.parameter import Parameter

    parameter_overrides = [Parameter("connections.mqtt.broker_nodes", value=broker_nodes)]
    for broker_node in broker_nodes:
        parameter_overrides += [
            Parameter(f"connections.mqtt.brokers.{broker_node}.host", value=f"mqtt-broker-{broker_node}"),
            Parameter(f"connections.mqtt.brokers.{broker_node}.port", value=1883),
        ]
    if already_bridged_topics:
        parameter_overrides.append(Parameter("connections.mqtt.already_bridged_topics", value=already_bridged_topics))
    node = create_parameter_node(node_name, parameter_overrides=parameter_overrides)
    try:
        mqtt = MQTTConnection()
        mqtt.load_parameters(node, NODE_LABEL_KEY)
    finally:
        node.destroy_node()
    return mqtt


def test_mqtt_connection(ros_context, interface):
    """An MQTT connection consists of a release on the source node and one on the target node, of the default chart

    The topics already bridged by the initial deployment are skipped.
    """
    pytest.importorskip("application_manager_interfaces")
    from application_manager_interfaces.msg import Connection

    connection = Connection(
        id="srisu4_cv_1",
        broker_node_id="srisu4",
        requester_ids=["cv_1"],
        source_node_id="srisu4",
        source_topics=["/srisu4/cpm", "/srisu4/cam"],
        target_node_id="cv_1",
        target_topics=["/cv_1/cam"],
        type=Connection.TYPE_MQTT,
    )
    mqtt = load_mqtt_connection("test_mqtt_connection", ["srisu4"], already_bridged_topics=["/srisu4/cam"])
    mqtt.setup(
        connection,
        ros_middleware_implementation="rmw_zenoh_cpp",
        zenoh_router_port=7447,
        application_registry_interface=interface,
    )
    releases = mqtt.generate_helm_releases(namespace="default")
    assert [release.release_name for release in releases] == [
        "mqtt-connection-srisu4-cv-1-source",
        "mqtt-connection-srisu4-cv-1-target",
    ]
    assert releases[0].chart_ref == mqtt.default_chart

    source = releases[0].config_dict["openadservice"]
    assert source["name"] == "mqtt-srisu4-cv-1-source"
    assert source["env"]["NAME"] == "mqtt_srisu4_cv_1_source"
    assert source["nodeSelector"] == {NODE_LABEL_KEY: "srisu4"}
    ros_parameters = get_ros_parameters(source)["mqtt_srisu4_cv_1_source"]["ros__parameters"]
    assert ros_parameters["broker"] == {"host": "mqtt-broker-srisu4", "port": 1883}
    assert ros_parameters["bridge"]["ros2mqtt"]["ros_topics"] == ["/srisu4/cpm"]
    assert_zenoh_client_of_router(source, "zenoh-router-srisu4")

    target = releases[1].config_dict["openadservice"]
    assert target["nodeSelector"] == {NODE_LABEL_KEY: "cv_1"}
    ros_parameters = get_ros_parameters(target)["mqtt_srisu4_cv_1_target"]["ros__parameters"]
    assert ros_parameters["bridge"]["mqtt2ros"]["mqtt_topics"] == ["mqtt/cv_1/cam"]
    assert_zenoh_client_of_router(target, "zenoh-router-cv-1")


def test_mqtt_connection_of_custom_resource(ros_context):
    """A shared MQTT connection gives the operator the chart of the MQTT clients, resolved with the registry interface"""
    pytest.importorskip("application_manager_interfaces")
    from application_manager.application_registry_interface import ApplicationRegistryInterface
    from application_manager_interfaces.msg import Connection

    connection = Connection(
        id="srisu4_cv_1",
        broker_node_id="srisu4",
        requester_ids=["cv_1"],
        source_node_id="srisu4",
        source_topics=["/srisu4/cpm"],
        target_node_id="cv_1",
        target_topics=["/cv_1/cpm"],
        type=Connection.TYPE_MQTT,
    )
    mqtt = load_mqtt_connection("test_mqtt_connection_of_custom_resource", ["srisu4"])
    mqtt.setup(
        connection,
        ros_middleware_implementation="rmw_zenoh_cpp",
        zenoh_router_port=7447,
        application_registry_interface=ApplicationRegistryInterface.from_yaml(
            'helm_charts:\n  - type: "TYPE_MQTT"\n    chart_version: "2.5.2"\n'
        ),
    )
    spec = mqtt.generate_custom_resource(shutdown=False, deployment_request_id="request").body["spec"]
    assert spec["charts"] == {"TYPE_MQTT": {"chart": mqtt.default_chart, "chartVersion": "2.5.2"}}
    assert spec["sourceClient"]["openadservice"]["name"] == "mqtt-srisu4-cv-1-source"
    assert [release.chart_version for release in mqtt.generate_helm_releases(namespace="default")] == ["2.5.2", "2.5.2"]
    assert "charts" not in mqtt.generate_custom_resource(shutdown=True, deployment_request_id="request").body["spec"]


@pytest.mark.parametrize(
    "broker_nodes, broker_node_id, expected",
    [
        (["cloud"], "srisu4", "cloud"),  # the only MQTT broker
        (["cloud", "srisu4", "cv_1"], "cloud", "cloud"),  # the MQTT broker specified in the Connection
        (["cloud", "srisu4", "cv_1"], "", "cv_1"),  # the MQTT broker on the target node
        (["cloud", "srisu4"], "", "srisu4"),  # the MQTT broker on the source node
        (["cloud", "edge"], "", None),  # no MQTT broker
    ],
)
def test_mqtt_connection_broker_selection(ros_context, broker_nodes, broker_node_id, expected):
    """The MQTT broker of a Connection is the only one, the specified one, the one on the target or on the source node"""
    pytest.importorskip("application_manager_interfaces")
    from application_manager_interfaces.msg import Connection

    mqtt = load_mqtt_connection("test_mqtt_connection_broker_selection", broker_nodes)
    connection = Connection(id="srisu4_cv_1", broker_node_id=broker_node_id, source_node_id="srisu4", target_node_id="cv_1")
    if expected is None:
        with pytest.raises(ValueError, match="No MQTT broker found for Connection 'srisu4_cv_1'"):
            mqtt.select_broker_node(connection)
    else:
        assert mqtt.select_broker_node(connection) == expected


@pytest.mark.parametrize(
    "global_k8s_node_label_key, connection_k8s_node_label_key, expected",
    [
        ("", None, "node_id"),  # default of the Connections
        ("profile", None, "profile"),  # global node label key
        ("profile", "location", "location"),  # node label key of the Connections
    ],
)
def test_mqtt_connection_node_label_key(ros_context, global_k8s_node_label_key, connection_k8s_node_label_key, expected):
    """The node label key of the MQTT clients is 'connections.mqtt.k8s_node_label_key', by default the global one if set"""
    pytest.importorskip("application_manager_interfaces")
    from application_manager.connections.mqtt_connection import MQTTConnection
    from rclpy.parameter import Parameter

    parameter_overrides = []
    if connection_k8s_node_label_key is not None:
        parameter_overrides.append(Parameter("connections.mqtt.k8s_node_label_key", value=connection_k8s_node_label_key))
    node = create_parameter_node("test_mqtt_connection_node_label_key", parameter_overrides=parameter_overrides)
    try:
        mqtt = MQTTConnection()
        mqtt.load_parameters(node, global_k8s_node_label_key)
    finally:
        node.destroy_node()
    assert mqtt.k8s_node_label_key == expected


def test_event_detector_db_recording_on_node_name(ros_node, interface):
    """On a node given by name, the Event Detector DB Recording is placed by an override and mounts the large data volume"""
    from application_manager.kubernetes_api import NodeIdentifier
    from application_manager.services.event_detector_database_service import EventDetectorDatabaseService
    from application_manager_interfaces.msg import Topic

    service = setup_service(EventDetectorDatabaseService(), interface, ros_node)
    service.large_data_volume_host_path = "/data/large"
    service.large_data_root = "/large_data"
    release = service.generate_helm_release_recordall_rule(
        k8s_node_identifier=NodeIdentifier(node_name="k3d-agent-0"),
        topics_to_record=[Topic(topic_name="/points", source_node_id="srisu4", type="sensor_msgs/msg/PointCloud2")],
        namespace="default",
    )
    values = release.config_dict["openadservice"]
    assert values["name"] == "event-detector-db-recording-k3d-agent-0"
    assert "nodeSelector" not in values
    assert values["overrides"]["deployment"]["spec"]["template"]["spec"]["nodeName"] == "k3d-agent-0"
    assert values["imagePullSecrets"] == [IMAGE_PULL_SECRET]
    assert values["volumes"] == [{"mountPath": "/large_data", "hostPath": "/data/large"}]
    assert (values["env"]["NAME"], values["env"]["NAMESPACE"], values["env"]["STARTUP_STATE"]) == (
        "event_detector_db_recording_plugin",
        "analysis",
        3,
    )
    ros_parameters = get_ros_parameters(values)["/analysis/event_detector_db_recording_plugin"]["ros__parameters"]
    assert ros_parameters["client_params"]["srisu4"]["data_types"] == ["sensor_msgs/msg/PointCloud2"]
    assert_zenoh_client_of_router(values, "zenoh-router-k3d-agent-0")


def test_event_detector_recording_trigger(ros_node, interface):
    """The Event Detector Recording Trigger runs on the node of the label with the ROS parameters of its plugin"""
    from application_manager.kubernetes_api import NodeIdentifier
    from application_manager.services.event_detector_recording_trigger_service import EventDetectorRecordingTriggerService

    service = setup_service(EventDetectorRecordingTriggerService(), interface, ros_node)
    release = service.generate_helm_release(
        k8s_node_identifier=NodeIdentifier(node_name="", node_label_key=NODE_LABEL_KEY, node_label_value="srisu4"),
        namespace="default",
        client_params={},
        rule_params={},
    )
    values = release.config_dict["openadservice"]
    assert values["name"] == "event-detector-recording-trigger-srisu4"
    assert values["nodeSelector"] == {NODE_LABEL_KEY: "srisu4"}
    assert values["env"]["STARTUP_STATE"] == 3
    assert "/analysis/event_detector_recording_trigger_plugin" in get_ros_parameters(values)
    assert_zenoh_client_of_router(values, "zenoh-router-srisu4")


def test_ouster_lidar(interface):
    """The Ouster lidar driver exposes the lidar and IMU ports as UDP node ports and gets them as ROS parameters"""
    from application_manager.kubernetes_api import NodeIdentifier
    from application_manager.services.ouster_lidar_driver_service import OusterLidarDriverService

    service = setup_service(OusterLidarDriverService(), interface)
    release = service.generate_helm_release(
        k8s_node_identifier=NodeIdentifier(node_name="", node_label_key=NODE_LABEL_KEY, node_label_value="srisu4"),
        namespace="default",
        lidar_port=31000,
        imu_port=31001,
        ros_node_name="driver",
        ros_namespace="/drivers/ouster_lidar_top",
        k8s_resource_name="ouster-lidar-top-srisu4",
        ros_parameters={"sensor_hostname": "10.0.0.2"},
    )
    assert (release.chart_ref, release.chart_version) == (CHARTS_WITHOUT_DEFAULT["TYPE_OUSTER_LIDAR"], None)
    values = release.config_dict["openadservice"]
    assert values["name"] == "ouster-lidar-top-srisu4"
    assert (values["env"]["NAME"], values["env"]["NAMESPACE"]) == ("driver", "/drivers/ouster_lidar_top")
    assert [(port["nodePort"], port["targetPort"], port["protocol"]) for port in values["ports"]] == [
        (31000, 31000, "UDP"),
        (31001, 31001, "UDP"),
    ]
    ros_parameters = get_ros_parameters(values)["/drivers/ouster_lidar_top/driver"]["ros__parameters"]
    assert ros_parameters == {"sensor_hostname": "10.0.0.2", "lidar_port": 31000, "imu_port": 31001}


def test_point_cloud_object_detection_with_gpu_triton_and_model_volume(ros_node, interface):
    """The Point Cloud Object Detection with GPU and host IPC waits for its Triton server and mounts the model volume read-only"""
    from application_manager.kubernetes_api import NodeIdentifier
    from application_manager.services.point_cloud_object_detection_service import PointCloudObjectDetectionService

    service = setup_service(PointCloudObjectDetectionService(), interface, ros_node)
    release = service.generate_helm_release(
        k8s_node_identifier=NodeIdentifier(node_name="", node_label_key=NODE_LABEL_KEY, node_label_value="srisu4"),
        namespace="default",
        point_cloud_topic="/points",
        ml_models_volume_claim_name="ml-models",
        ml_models_target_mount_path="/model-volume",
        triton_server_hostname="triton-server-srisu4",
        triton_server_port="8001",
        ros_parameters={"prediction.model_repository": "/model-volume/models"},
    )
    values = release.config_dict["openadservice"]
    assert values["name"] == "point-cloud-object-detection-srisu4"
    assert values["gpu"] is True
    assert values["overrides"]["deployment"]["spec"]["template"]["spec"]["hostIPC"] is True
    # waits for the Zenoh router of its node and for Triton
    assert values["dependsOn"] == [{"host": "zenoh-router-srisu4", "port": 7447}, {"host": "triton-server-srisu4", "port": 8001}]
    env = values["env"]
    assert env["TRITON_SERVER_URL"] == "triton-server-srisu4:8001"
    assert (env["NAME"], env["NAMESPACE"], env["POINT_CLOUD_TOPIC"]) == ("point_cloud_object_detection", "perception", "/points")
    assert env["OBJECT_LIST_TOPIC"] == "/perception/point_cloud_object_detection/object_list"
    assert values["volumes"] == [{"mountPath": "/model-volume", "persistentVolumeClaim": "ml-models", "readOnly": True}]
    assert get_ros_parameters(values) == {
        "/perception/point_cloud_object_detection": {"ros__parameters": {"prediction.model_repository": "/model-volume/models"}}
    }


def test_point_cloud_object_detection_of_custom_resource(ros_node, interface):
    """The Point Cloud Object Detection of the custom resource has no GPU and keeps the chart's defaults and parameter file"""
    from application_manager.services.point_cloud_object_detection_service import PointCloudObjectDetectionService
    from application_manager_interfaces.msg import Topic

    service = setup_service(PointCloudObjectDetectionService(), interface, ros_node)
    object_list_topic, custom_resource = service.generate_custom_resource(
        k8s_node_label_key=NODE_LABEL_KEY,
        node_id="srisu4",
        point_cloud_topic=Topic(topic_name="/cv_1/points", source_node_id="cv_1", type="sensor_msgs/msg/PointCloud2"),
        requester_ids=["cv_1"],
        deployment_request_id="request",
        shutdown=False,
        namespace="default",
    )
    assert custom_resource.body["spec"]["charts"] == {
        "TYPE_POINT_CLOUD_OBJECT_DETECTION": {"chart": service.default_chart, "chartVersion": None}
    }
    values = custom_resource.body["spec"]["pointCloudObjectDetection"]["openadservice"]
    assert values["name"] == "pcod-srisu4-cv-1"
    assert values["gpu"] is False and "overrides" not in values
    assert values["env"]["OBJECT_LIST_TOPIC"] == object_list_topic
    # the chart's defaults of the Triton URL and the namespace and its own parameter file are kept
    assert "TRITON_SERVER_URL" not in values["env"] and "NAMESPACE" not in values["env"]
    assert "rosParamFileData" not in values


def test_point_cloud_object_detection_model_reconfiguration(ros_node, interface):
    """The model reconfiguration release only creates the ConfigMap with the new ROS parameter file, no Deployment"""
    from application_manager.kubernetes_api import NodeIdentifier
    from application_manager.services.point_cloud_object_detection_service import PointCloudObjectDetectionService

    service = setup_service(PointCloudObjectDetectionService(), interface, ros_node)
    release = service.generate_helm_release_model_reconfig(
        k8s_node_identifier=NodeIdentifier(node_name="", node_label_key=NODE_LABEL_KEY, node_label_value="srisu4"),
        namespace="default",
        k8s_resource_name="pcod-params-dynamic-model-upgrade-srisu4",
        ros_parameters={"prediction.model_repository": "/model-volume/models/new"},
    )
    values = release.config_dict["openadservice"]
    # only the ConfigMap with the ROS parameter file, no Deployment
    assert values["enableDeployment"] is False
    assert get_ros_param_configmap_name(values["name"]) == "pcod-params-dynamic-model-upgrade-srisu4-params-yml"
    assert get_ros_parameters(values) == {
        "/perception/point_cloud_object_detection": {
            "ros__parameters": {"prediction.model_repository": "/model-volume/models/new"}
        }
    }
