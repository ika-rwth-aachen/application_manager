# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

from typing import TYPE_CHECKING

import rclpy
from application_manager.applications.application import BaseApplication
from application_manager.deployment_models import PodCommandExecutionManifest
from application_manager.kubernetes_api import KubernetesAPI
from application_manager_interfaces.msg import Application

if TYPE_CHECKING:
    from application_manager.application_manager import ApplicationManagerNode


class RitaROSRecordingOnDemandApp(BaseApplication):
    """RITA ROS Recording On-Demand application: triggers the Event Detector Bag Recording on the requested sRISUs

    The recording is triggered by publishing a StartRecording message in the Event Detector Bag Recording pods of the
    sRISUs. It covers a time window around the event timestamp of the application, given by the parameters
    'recording_pre_event_duration_sec' and 'recording_post_event_duration_sec'.
    """

    NANOSECONDS_PER_SECOND = 1_000_000_000

    def __init__(self) -> None:
        """Constructor"""
        super().__init__()
        self._active_recording_windows_by_id = {}

    def load_parameters(self, application_manager_node: "ApplicationManagerNode") -> None:
        """Declares and loads parameters used for the application

        Args:
            application_manager_node (ApplicationManagerNode): ROS node instance of the Application Manager
        """
        self.topic_list = list(
            application_manager_node.declare_and_load_parameter(
                "applications.rita_ros_recording_on_demand.topic_list",
                rclpy.Parameter.Type.STRING_ARRAY,
                "List of topics to be recorded",
                [],
            )
        )
        self.client_name_event_detector_buffer = application_manager_node.declare_and_load_parameter(
            "applications.rita_ros_recording_on_demand.client_name_event_detector_buffer",
            rclpy.Parameter.Type.STRING,
            "Client name of the buffer in the event detector",
            "srisu",
        )
        self.target_pod_name_prefix = application_manager_node.declare_and_load_parameter(
            "applications.rita_ros_recording_on_demand.target_pod_name_prefix",
            rclpy.Parameter.Type.STRING,
            "Prefix of target pod names that receive recording trigger commands",
            "event-detector-bag-recording",
        )
        self.start_recording_topic = application_manager_node.declare_and_load_parameter(
            "applications.rita_ros_recording_on_demand.start_recording_topic",
            rclpy.Parameter.Type.STRING,
            "Trigger topic name which the Event Detector Bag Recording listens to for starting the recording",
            "/event_detector/start_recording",
        )
        self.recording_pre_event_duration_sec = application_manager_node.declare_and_load_parameter(
            "applications.rita_ros_recording_on_demand.recording_pre_event_duration_sec",
            rclpy.Parameter.Type.DOUBLE,
            "Seconds to include before the event timestamp by using the event detector message buffer",
            10.0,
            additional_constraints=">= 0.0",
        )
        self.recording_post_event_duration_sec = application_manager_node.declare_and_load_parameter(
            "applications.rita_ros_recording_on_demand.recording_post_event_duration_sec",
            rclpy.Parameter.Type.DOUBLE,
            "Seconds to record after the event timestamp",
            20.0,
            additional_constraints=">= 0.0",
        )
        if self.recording_pre_event_duration_sec < 0.0:
            raise ValueError("recording_pre_event_duration_sec must be greater than or equal to 0.0")
        if self.recording_post_event_duration_sec < 0.0:
            raise ValueError("recording_post_event_duration_sec must be greater than or equal to 0.0")

    def setup(self, rita_app: Application) -> None:
        """Sets up the RITA ROS Recording On-Demand application

        Args:
            rita_app (Application): Application from application_manager_interfaces
        """
        self.app = rita_app

    def _time_to_nanoseconds(self, sec: int, nanosec: int) -> int:
        """Converts a ROS sec/nanosec timestamp to nanoseconds."""
        return sec * self.NANOSECONDS_PER_SECOND + nanosec

    def _duration_to_nanoseconds(self, duration_sec: float) -> int:
        """Converts a duration in seconds to nanoseconds."""
        return int(round(duration_sec * self.NANOSECONDS_PER_SECOND))

    def _nanoseconds_to_time(self, time_nanosec: int) -> tuple[int, int]:
        """Converts nanoseconds to a normalized ROS sec/nanosec timestamp."""
        if time_nanosec < 0:
            raise ValueError("recording start time must not be before time zero")
        sec, nanosec = divmod(time_nanosec, self.NANOSECONDS_PER_SECOND)
        return sec, nanosec

    def _get_recording_time_window(self, event_time_sec: int, event_time_nanosec: int) -> tuple[int, int, int, int]:
        """Calculates the recording time window around an event timestamp."""
        event_time_ns = self._time_to_nanoseconds(event_time_sec, event_time_nanosec)
        start_time_ns = event_time_ns - self._duration_to_nanoseconds(self.recording_pre_event_duration_sec)
        end_time_ns = event_time_ns + self._duration_to_nanoseconds(self.recording_post_event_duration_sec)
        start_time_sec, start_time_nanosec = self._nanoseconds_to_time(start_time_ns)
        end_time_sec, end_time_nanosec = self._nanoseconds_to_time(end_time_ns)
        return start_time_sec, start_time_nanosec, end_time_sec, end_time_nanosec

    def generate_pod_command_execution_manifests(
        self, namespace: str, kubernetes_api: KubernetesAPI
    ) -> list[PodCommandExecutionManifest]:
        """Generates a list of configurations for executing commands in pods to trigger the recording

        Contains per-application bookkeeping keyed by `self.app.header.id` to prevent
        overlapping recording windows for the same recording scenario. If a new request
        is fully covered by an active window, no command is emitted; if it overlaps and
        extends beyond the active window, its start time is trimmed to the active
        window's end time.

        Args:
            namespace (str): Namespace where the recording should be triggered
            kubernetes_api (KubernetesAPI): KubernetesAPI object to interact with the Kubernetes cluster.
                Required to trigger the recording
        Returns:
            list[PodCommandExecutionManifest]: Pod command execution manifests to trigger the recording
        """
        if kubernetes_api is None:
            raise ValueError("kubernetes_api is required")

        # search for target pods based on the provided prefix
        pod_list = kubernetes_api.list_pods(namespace=namespace)
        pod_names = [
            pod_name
            for srisu_profile in self.app.rita_ros_recording_on_demand_app.srisu_profile_ids
            for pod_name in (
                next(
                    (
                        pod.metadata.name
                        for pod in pod_list
                        if self.target_pod_name_prefix + "-" + srisu_profile in pod.metadata.name
                    ),
                    None,
                ),
            )
            if pod_name is not None
        ]
        if not pod_names:
            return []

        # set recording time window based on event timestamp and pre/post event recording durations
        start_time_sec, start_time_nanosec, end_time_sec, end_time_nanosec = self._get_recording_time_window(
            self.app.rita_ros_recording_on_demand_app.event_time_stamp_sec,
            self.app.rita_ros_recording_on_demand_app.event_time_stamp_nanosec,
        )
        start_time_ns = self._time_to_nanoseconds(start_time_sec, start_time_nanosec)
        end_time_ns = self._time_to_nanoseconds(end_time_sec, end_time_nanosec)

        # ensure that there are no overlapping recording windows for the same application instance
        recording_window_key = self.app.header.id
        active_recording_window = self._active_recording_windows_by_id.get(recording_window_key)
        # start time of new recording window is before end time of active recording window -> overlapping recording
        # windows
        if active_recording_window is not None and start_time_ns < active_recording_window[1]:
            # end time of new recording window is before end time of active recording window -> new recording window is
            # fully contained in active recording window
            if end_time_ns <= active_recording_window[1]:
                return []
            # adjust start time of new recording window to be the same as end time of active recording window to avoid
            # overlapping recording windows
            start_time_ns = active_recording_window[1]
            start_time_sec, start_time_nanosec = self._nanoseconds_to_time(start_time_ns)

        # store the new active recording window for the application instance
        self._active_recording_windows_by_id[recording_window_key] = (start_time_ns, end_time_ns)

        # build the command to trigger the recording
        # example command: ros2 topic pub -1 /event_detector/start_recording event_detector_bag_recording_msgs/msg/StartRecording "{recording_id: 'triggered', start_time: {sec: 1775143703, nanosec: 0}, end_time: {sec: 1775143803, nanosec: 0}, topics: ['/topic'], rule: 'bag_recording', scenario_participants: ['srisu']}"  # noqa: E501
        recording_id = self.app.header.id + "-" + str(start_time_sec)
        command = f""". /docker-ros/ws/install/setup.bash &&
                    ros2 topic pub -1 {self.start_recording_topic} event_detector_bag_recording_msgs/msg/StartRecording
                    '{{recording_id: {recording_id},
                    start_time: {{sec: {start_time_sec}, nanosec: {start_time_nanosec}}},
                    end_time: {{sec: {end_time_sec}, nanosec: {end_time_nanosec}}},
                    topics: {self.topic_list},
                    rule: 'bag_recording',
                    scenario_participants: [{self.client_name_event_detector_buffer}]}}'"""
        command = " ".join(command.split())

        pod_command_execution_manifests = [
            PodCommandExecutionManifest(
                pod_name=pod_name,
                namespace=namespace,
                command=["/bin/bash", "-lc", command],
            )
            for pod_name in pod_names
        ]

        return pod_command_execution_manifests
