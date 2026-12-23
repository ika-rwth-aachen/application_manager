# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

from typing import Optional, TYPE_CHECKING

import rclpy
from application_manager.application_registry_interface import ApplicationRegistryInterface
from application_manager.applications.application import BaseApplication
from application_manager.deployment_models import HelmRelease
from application_manager.kubernetes_api import KubernetesAPI, NodeIdentifier
from application_manager.mlflow_api import ModelInfo
from application_manager.services.event_detector_database_service import EventDetectorDatabaseService
from application_manager.services.event_detector_recording_trigger_service import EventDetectorRecordingTriggerService
from application_manager_interfaces.msg import Topic

if TYPE_CHECKING:
    from application_manager.application_manager import ApplicationManagerNode


class ShadowModeDetectionEvalApp(BaseApplication):
    """Shadow Mode Detection Evaluation application: compares the object lists of a baseline and a shadow model

    On the node of each deployment target, the Event Detector Recording Trigger service is deployed with the rule
    'ShadowModeEvaluatorRule', which compares the object lists of the baseline and the candidate (shadow) model,
    publishes evaluation metrics and triggers bag recordings. The evaluation metrics of all nodes are recorded into a
    database by the Event Detector Database service on the database host node. Used by the ML Model Upgrade
    application with the upgrade strategy "Shadow Mode".
    """

    RULE_NAME = "event_detector_recording_trigger_plugin::ShadowModeEvaluatorRule"

    # ShadowModeEvaluatorRule parameters forwarded 1:1: (name, default, description)
    RULE_PARAMETERS = [
        ("stamp_tolerance", 0.0, "Max stamp difference of a baseline/candidate frame pair (0 = identical) [s]"),
        ("iou_fg", 0.5, "BEV IoU threshold above which a same-class pair counts as AGREEMENT"),
        ("iou_bg", 0.1, "BEV IoU threshold below which a pair is rejected (baseline-only / candidate-only)"),
        ("persistence_m", 3, "M-of-N persistence: required hits ..."),
        ("persistence_n", 5, "M-of-N persistence: ... within the last N frames"),
        ("persistence_gate", 1.5, "M-of-N persistence: frame-to-frame association gate [m]"),
        ("cusum_k", 0.5, "CUSUM slack [sigma]"),
        ("cusum_h", 5.0, "CUSUM alarm threshold [sigma]"),
        (
            "cusum_z_clip",
            2.5,
            "CUSUM max standardized sample per frame, >= 3 elevated frames per alarm (0 = no clipping) [sigma]",
        ),
        ("reference_frames", 600, "CUSUM online warm-up length [frames]"),
        ("point_threshold", 0.0, "Discrepancy score threshold for POINT triggers (0 = disabled)"),
        ("budget_seconds_per_hour", 300.0, "Raw-data recording budget (0 = unlimited) [s/h]"),
        ("aggregation_window_size", 50, "Rolling window size for aggregated metrics (count-based)"),
        ("past_buffer_duration", 3.0, "Ring-buffer duration before the trigger event [s]"),
        ("future_duration", 0.0, "Additional capture duration after the trigger event [s]"),
        ("trigger_cooldown", 5.0, "Minimum time between two consecutive triggers [s]"),
    ]

    def __init__(
        self,
        event_detector_database_service: EventDetectorDatabaseService,
        event_detector_recording_trigger_service: EventDetectorRecordingTriggerService,
    ):
        """Constructor

        Args:
            event_detector_database_service (EventDetectorDatabaseService): Shared Event Detector Database
                service instance
            event_detector_recording_trigger_service (EventDetectorRecordingTriggerService): Shared Event
                Detector Recording Trigger service instance
        """
        super().__init__()

        self.app_type = "TYPE_SHADOW_MODE_DETECTION_EVAL"
        self.event_detector_database_service = event_detector_database_service
        self.event_detector_recording_trigger_service = event_detector_recording_trigger_service

        # Event Detector Recording Trigger deployment
        self.ed_recording_trigger_ros_node_name = "event_detector_recording_trigger_plugin"
        self.ed_recording_trigger_ros_namespace = "analysis"
        self.source_client_name = "shadow_mode_client"
        self.analyzed_topic_msg_type = "perception_msgs__ObjectList"
        self.eval_metrics_topic_suffix = (
            f"/{self.ed_recording_trigger_ros_namespace}/{self.ed_recording_trigger_ros_node_name}" "/detection_eval_metrics"
        )

    def load_parameters(self, application_manager_node: "ApplicationManagerNode", k8s_node_label_key: str = "") -> None:
        """Declares and loads parameters used for the application

        Args:
            application_manager_node (ApplicationManagerNode): ROS node instance of the Application Manager
            k8s_node_label_key (str): Default of the node label key of the application (global parameter
                'k8s_node_label_key' of the Application Manager). If empty, the default is 'profile'.
        """
        self.k8s_node_label_key = application_manager_node.declare_and_load_parameter(
            "applications.shadow_mode_detection_eval.k8s_node_label_key",
            rclpy.Parameter.Type.STRING,
            "Key of the Kubernetes node label used to look up the database host node.",
            k8s_node_label_key or "profile",
        )
        self.database_host_k8s_node_label_value = application_manager_node.declare_and_load_parameter(
            "applications.shadow_mode_detection_eval.database_host_k8s_node_label_value",
            rclpy.Parameter.Type.STRING,
            "Value of the Kubernetes node label identifying the database host node.",
            "server",
        )
        self.eval_metrics_topic_type = application_manager_node.declare_and_load_parameter(
            "applications.shadow_mode_detection_eval.eval_metrics_topic_type",
            rclpy.Parameter.Type.STRING,
            "Message type of the evaluation metrics topics to be recorded.",
            "shadow_mode_detection_eval_msgs__DetectionEvalMetrics",
        )

        self._load_shadow_mode_evaluator_rule_parameters(application_manager_node)

    def setup(
        self,
        kubernetes_api: KubernetesAPI,
        ros_middleware_implementation: str,
        zenoh_router_port: int,
        application_registry_interface: Optional[ApplicationRegistryInterface] = None,
        image_pull_secret: Optional[str] = None,
    ) -> None:
        """Sets up the Shadow Mode Detection Evaluation application

        Args:
            kubernetes_api (KubernetesAPI): Kubernetes API instance used to interact with the Kubernetes cluster
            ros_middleware_implementation (str): ROS Middleware Implementation to be used by the application
            zenoh_router_port (int): Port of the Zenoh routers of the nodes, used with RMW Zenoh.
            application_registry_interface (ApplicationRegistryInterface, optional): Application registry
                interface content. Defaults to an empty registry if None.
            image_pull_secret (str, optional): Name of the Kubernetes secret used for pulling container
                images from the application registry. Defaults to None.
        """
        super().setup(application_registry_interface, image_pull_secret)
        self.rmw_implementation = ros_middleware_implementation
        self.zenoh_router_port = zenoh_router_port

        self.event_detector_database_service.setup(
            ros_middleware_implementation=self.rmw_implementation,
            zenoh_router_port=self.zenoh_router_port,
            application_registry_interface=self.application_registry_interface,
            image_pull_secret=self.image_pull_secret,
        )
        self.event_detector_recording_trigger_service.setup(
            ros_middleware_implementation=self.rmw_implementation,
            zenoh_router_port=self.zenoh_router_port,
            application_registry_interface=self.application_registry_interface,
            image_pull_secret=self.image_pull_secret,
        )

        k8s_node_name = kubernetes_api.get_node_name_by_label(
            label_key=self.k8s_node_label_key, label_value=self.database_host_k8s_node_label_value
        )
        self.k8s_node_identifier = NodeIdentifier(
            node_name=k8s_node_name,
            node_label_key=self.k8s_node_label_key,
            node_label_value=self.database_host_k8s_node_label_value,
        )

    def _load_shadow_mode_evaluator_rule_parameters(self, application_manager_node: "ApplicationManagerNode") -> None:
        """Declares and loads the parameters of the ShadowModeEvaluatorRule

        The rule is part of the Event Detector with Recording Trigger Plugin.

        Args:
            application_manager_node (ApplicationManagerNode): ROS node instance of the Application Manager
        """
        prefix = "applications.shadow_mode_detection_eval.shadow_mode_evaluator_rule"

        # the type of each rule parameter is the type of its default
        self.rule_parameters = {
            name: application_manager_node.declare_and_load_parameter(
                f"{prefix}.{name}",
                rclpy.Parameter.Type.from_parameter_value(default),
                f"ShadowModeEvaluatorRule: {description}",
                default,
            )
            for name, default, description in self.RULE_PARAMETERS
        }
        for name in ("reference_mu", "reference_sigma"):
            value = application_manager_node.declare_and_load_parameter(
                f"{prefix}.{name}",
                rclpy.Parameter.Type.DOUBLE_ARRAY,
                "ShadowModeEvaluatorRule: Optional static CUSUM reference (3 doubles: discrepancy_score, "
                "baseline_only_rate, mean_offset); leave empty to use the online warm-up",
                [],
            )
            if value:
                self.rule_parameters[name] = [float(v) for v in value]
        self.target_topics_to_record = application_manager_node.declare_and_load_parameter(
            f"{prefix}.target_topics_to_record",
            rclpy.Parameter.Type.STRING_ARRAY,
            "ShadowModeEvaluatorRule: Topics to record on trigger; "
            "the shadow (candidate) object-list topic is appended to this list automatically",
            [],
        )
        self.target_client_name = application_manager_node.declare_and_load_parameter(
            f"{prefix}.target_client.name",
            rclpy.Parameter.Type.STRING,
            "ShadowModeEvaluatorRule: Name of the target client of the Event Detector with bag recording plugin",
            "client",
        )
        self.target_client_start_recording_topic = application_manager_node.declare_and_load_parameter(
            f"{prefix}.target_client.start_recording_topic",
            rclpy.Parameter.Type.STRING,
            "ShadowModeEvaluatorRule: Topic to trigger the start of a bag recording on the target client",
            "/event_detector_bag_recording/start_recording",
        )
        self.target_client_stop_recording_topic = application_manager_node.declare_and_load_parameter(
            f"{prefix}.target_client.stop_recording_topic",
            rclpy.Parameter.Type.STRING,
            "ShadowModeEvaluatorRule: Topic to trigger the stop of a bag recording on the target client",
            "/event_detector_bag_recording/end_recording",
        )

    def generate_helm_release_ed_database_recording(
        self,
        k8s_nodes_identifiers: list[NodeIdentifier],
        namespace: str,
        application_manager_helm_release_tag: Optional[str] = None,
    ) -> HelmRelease:
        """Generates the Helm release configuration for the Event Detector Database Recording Plugin

        Args:
            k8s_nodes_identifiers (list[NodeIdentifier]): List of identifiers for the Kubernetes nodes
                for which the evaluation metrics topics should be recorded
            namespace (str): Namespace in which the Helm release should be deployed
            application_manager_helm_release_tag (Optional[str]): Tag of the Application Manager Helm release.
                If None, no dependency on the Application Manager Helm release is created.
        Returns:
            HelmRelease: Helm release to be deployed
        """
        release_name = f"shadow-mode-eval-ed-database-recording-{self.k8s_node_identifier.resolved_value}"

        topics_to_record: list[Topic] = []
        for k8s_node_identifier in k8s_nodes_identifiers:
            topics_to_record.append(
                Topic(
                    topic_name=f"/{k8s_node_identifier.resolved_value}{self.eval_metrics_topic_suffix}",
                    type=self.eval_metrics_topic_type,
                )
            )
        return self.event_detector_database_service.generate_helm_release_recordall_rule(
            k8s_node_identifier=self.k8s_node_identifier,
            topics_to_record=topics_to_record,
            namespace=namespace,
            release_name=release_name,
            application_manager_helm_release_tag=application_manager_helm_release_tag,
        )

    def generate_helm_release_ed_recording_trigger(
        self,
        k8s_node_identifier: NodeIdentifier,
        namespace: str,
        baseline_topic_name: str,
        candidate_topic_name: str,
        baseline_model: ModelInfo,
        candidate_model: ModelInfo,
        application_manager_helm_release_tag: Optional[str] = None,
    ) -> HelmRelease:
        """Generates the Helm release configuration for the Event Detector Recording Trigger Plugin

        Args:
            k8s_node_identifier (NodeIdentifier): Identifier for the Kubernetes node on which the Helm
                release should be deployed
            namespace (str): Namespace in which the Helm release should be deployed
            baseline_topic_name (str): Name of the topic on which the baseline object list is published
            candidate_topic_name (str): Name of the topic on which the candidate object list is published
            baseline_model (ModelInfo): Info of the baseline model being evaluated against
            candidate_model (ModelInfo): Info of the candidate model being evaluated
            application_manager_helm_release_tag (Optional[str]): Tag of the Application Manager
                Helm release. If None, no dependency on the Application Manager Helm release is created.
        Returns:
            HelmRelease: Helm release for the Event Detector Recording Trigger Plugin
        """
        release_name = f"shadow-mode-eval-ed-recording-trigger-{k8s_node_identifier.resolved_value}"

        client_params = EventDetectorRecordingTriggerService.build_client_params(
            client_name=self.source_client_name,
            data_type=self.analyzed_topic_msg_type,
            topics=[baseline_topic_name, candidate_topic_name],
        )
        rule_params = EventDetectorRecordingTriggerService.build_rule_params(
            self.RULE_NAME,
            {
                "client_name": self.source_client_name,
                "baseline_topic": baseline_topic_name,
                "candidate_topic": candidate_topic_name,
                "metrics_topic": f"/{k8s_node_identifier.resolved_value}{self.eval_metrics_topic_suffix}",
                # baseline model
                "baseline_model_name": baseline_model.name,
                "baseline_model_version": baseline_model.version,
                "baseline_model_checkpoint": baseline_model.checkpoint or "",
                "baseline_model_description": baseline_model.description or "",
                # candidate model
                "candidate_model_name": candidate_model.name,
                "candidate_model_version": candidate_model.version,
                "candidate_model_checkpoint": candidate_model.checkpoint or "",
                "candidate_model_description": candidate_model.description or "",
                # discrepancy quantification, temporal confirmation, trigger policy and recording window
                **self.rule_parameters,
                # recording infrastructure (BagRecordingTriggerRule)
                **EventDetectorRecordingTriggerService.build_bag_recording_rule_params(
                    target_client_name=self.target_client_name,
                    start_recording_topic=self.target_client_start_recording_topic,
                    stop_recording_topic=self.target_client_stop_recording_topic,
                    target_topics=list(self.target_topics_to_record) + [candidate_topic_name],
                ),
            },
        )
        return self.event_detector_recording_trigger_service.generate_helm_release(
            k8s_node_identifier=k8s_node_identifier,
            namespace=namespace,
            client_params=client_params,
            rule_params=rule_params,
            release_name=release_name,
            application_manager_helm_release_tag=application_manager_helm_release_tag,
            ros_node_name=self.ed_recording_trigger_ros_node_name,
            ros_namespace=self.ed_recording_trigger_ros_namespace,
        )
