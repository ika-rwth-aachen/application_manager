# `application_manager`

ROS 2 action server that decomposes the applications in deployment requests into ITS services and connections and realizes them on Kubernetes

**Contents:** [Node](#nodes) • [Applications](#applications) • [ITS Services](#its-services) • [Connections](#connections) • [General Parameters](#parameters) • [Launch Files](#launch-files)

The Application Manager receives deployment requests ([`application_manager_interfaces/action/DeploymentRequest`](https://github.com/ika-rwth-aachen/application_manager_interfaces/blob/main/application_manager_interfaces/action/DeploymentRequest.action)) with the demanded *applications* and the *connections* between nodes of the cluster. Each application is composed of *ITS services*, which are deployed with their Helm charts, either as Kubernetes custom resources operated by the custom operators (shared), as Helm releases (dedicated), or as one-shot actions. For an overview, see the [repository README](../README.md); for implementation details, see [doc/IMPLEMENTATION.md](../doc/IMPLEMENTATION.md).

## Nodes

### `application_manager`

Receives deployment requests with its action server and executes them one after the other: the Application Manager configures the Helm releases, custom resources, and commands of the applications and connections of a deployment request, deploys them, and reports the result of each operation as feedback.

- The Application Manager accesses the Kubernetes cluster with the first available cluster configuration: the file `cluster_config`, the file(s) in the environment variable `KUBECONFIG`, the in-cluster configuration of its service account (inside a Kubernetes pod) or `~/.kube/config`, see [Access to the Kubernetes API](../doc/IMPLEMENTATION.md#access-to-the-kubernetes-api).
- The secret `secret_credentials_app_registry` (type `kubernetes.io/dockerconfigjson`) is required: it holds the credentials for pulling the Helm charts from OCI registries, is the image pull secret of the deployed ITS services, and provides the token of the model registry.
- The optional ConfigMap `configmap_application_registry_interface` selects the Helm chart and container image per type, see [Application Registry Interface](../doc/IMPLEMENTATION.md#application-registry-interface).
- Example parameter files of the applications are provided in [`config/`](config/) (`params.<application>.yml`). The launch file uses the simplified [`params.yml`](config/params.yml) by default: the Pose Point Cloud DB Recording application on the cluster of the [Quick Start](../README.md#-quick-start).
- The Application Manager receives the deployment requests with its action server; it neither subscribes to nor publishes topics and offers no services:

| Action | Type | Description |
| --- | --- | --- |
| `<deployment_action_name>` | [`application_manager_interfaces/action/DeploymentRequest`](https://github.com/ika-rwth-aachen/application_manager_interfaces/blob/main/application_manager_interfaces/action/DeploymentRequest.action) | Deployment and shutdown requests of applications and connections; one feedback message per operation, the result message reports success or the error |

Besides its [general parameters](#parameters), the Application Manager declares the parameters of the [applications](#applications) below `applications.<application>.`, of the [ITS services](#its-services) below `services.<service>.`, and of the [connection types](#connections) below `connections.<connection type>.`.

<details><summary><i>Click to show an example</i></summary>

```yaml
application_manager:
  ros__parameters:
    deployment_action_name: "/analysis/deployment_request"
    secret_credentials_app_registry: "registry-credentials"
    applications:
      pose_point_cloud_db_recording:
        k8s_node_label_key: "node_id"
    services:
      event_detector_database:
        database:
          host: "mongodb"
    connections:
      mqtt:
        broker_nodes: ["cloud"]
        brokers:
          cloud:
            host: "mqtt-broker"
            port: 1883
```

</details>

##### Applications

The type of an application is given in [`Application.msg`](https://github.com/ika-rwth-aachen/application_manager_interfaces/blob/main/application_manager_interfaces/msg/Application.msg) of the `application_manager_interfaces`. The analysis rules of the [event detector with operator plugin](https://github.com/ika-rwth-aachen/event_detector_operator) send the requests of most applications. The *RITA* applications are tailored to the stationary roadside ITS station units (sRISUs) of the [Roadside Infrastructure Testfield Aachen (RITA)](https://arxiv.org/abs/2605.21145).

| Application | Type | ITS services | Lifecycle | Analysis rule |
| --- | --- | --- | --- | --- |
| [`CollectivePerceptionApp`](#collectiveperceptionapp) | `TYPE_COLLECTIVE_PERCEPTION` | Point Cloud Object Detection, Object Fusion | shared | `CollectivePerceptionRule` |
| [`CooperativePerceptionPlanningApp`](#cooperativeperceptionplanningapp) | `TYPE_COOPERATIVE_PERCEPTION_PLANNING` | Object Fusion, Cooperative Trajectory Planner | shared | `CooperativePerceptionPlanningRule` |
| [`CooperativeTrajectoryPlanningApp`](#cooperativetrajectoryplanningapp) | `TYPE_COOPERATIVE_TRAJECTORY_PLANNING` | Point Cloud Object Detection, Cooperative Trajectory Planner | shared | `CooperativeTrajectoryPlanningRule` |
| [`MLModelUpgradeApp`](#mlmodelupgradeapp) | `TYPE_ML_MODEL_UPGRADE` | Point Cloud Object Detection, Shadow Mode Detection Evaluation | dedicated, one-shot | - |
| [`PosePointCloudDBRecordingApp`](#posepointclouddbrecordingapp) | `TYPE_POSE_POINT_CLOUD_DB_RECORDING` | Event Detector Database | dedicated | `PosePointCloudDbRecordingRule` |
| [`RitaPerceptionOnDemandApp`](#ritaperceptionondemandapp) | `TYPE_RITA_PERCEPTION_ON_DEMAND` | Ouster Lidar Driver, Point Cloud Object Detection | dedicated | `RitaPerceptionOnDemandRule` |
| [`RitaROSRecordingOnDemandApp`](#ritarosrecordingondemandapp) | `TYPE_RITA_ROS_RECORDING_ON_DEMAND` | - (command in running pods) | one-shot | `RitaRecordingTriggerRule` |
| [`ShadowModeDetectionEvalApp`](#shadowmodedetectionevalapp) | - (part of `MLModelUpgradeApp`) | Event Detector Recording Trigger, Event Detector Database | dedicated | - |

<details><summary><i>Click to show</i></summary>

###### `CollectivePerceptionApp`

Detects objects in the point clouds of the requesters and of the stationary sensors at a location (one Point Cloud Object Detection per point cloud source) and fuses the object lists with the EgoData of the requesters (Object Fusion), on the node of the application (`header.node_id`). Example: [`params.collective_perception.yml`](config/params.collective_perception.yml).

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `applications.collective_perception.k8s_node_label_key` | `string` | `node_id` | Key of the Kubernetes node label identifying the node of the application (default: `k8s_node_label_key` if set) |

###### `CooperativePerceptionPlanningApp`

Fuses the object lists of the stationary sensors at a location with the CAMs and CPMs of the requesters (Object Fusion) and plans the trajectories of the requesters (connected vehicles) based on their CAMs, their routes, and the fused object list (Cooperative Trajectory Planner), on the node of the application (`header.node_id`). Only the routes and trajectories of the requesters need connections; their CAMs and CPMs are expected to reach the node independently of the application. Example: [`params.cooperative_perception_planning.yml`](config/params.cooperative_perception_planning.yml).

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `applications.cooperative_perception_planning.k8s_node_label_key` | `string` | `node_id` | Key of the Kubernetes node label identifying the node of the application (default: `k8s_node_label_key` if set) |

###### `CooperativeTrajectoryPlanningApp`

Detects objects in the point clouds of the stationary sensors at a location (one Point Cloud Object Detection per point cloud source) and plans the trajectories of the requesters (connected vehicles) based on their EgoData, their routes, and the object lists (Cooperative Trajectory Planner), on the node of the application (`header.node_id`). Example: [`params.cooperative_trajectory_planning.yml`](config/params.cooperative_trajectory_planning.yml).

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `applications.cooperative_trajectory_planning.k8s_node_label_key` | `string` | `node_id` | Key of the Kubernetes node label identifying the node of the application (default: `k8s_node_label_key` if set) |

###### `MLModelUpgradeApp`

Deploys a model of an ML-based ITS service (currently supported: [point cloud object detection](https://github.com/openads-project/point_cloud_object_detection)) from the MLflow model registry (`uri_model_registry`) to Triton Inference Servers, the deployment targets, and upgrades the ITS service according to the upgrade strategy. The model version compatible with the GPUs of the targets is downloaded into the model repository shared by all targets (`model_repo_path`) and loaded into their Triton servers. The upgrade strategy *Dynamic Reconfiguration* reconfigures the running baseline ITS service to the new model; *Shadow Mode* deploys a 'shadow' ITS service with the new model next to the baseline and compares both with the [`ShadowModeDetectionEvalApp`](#shadowmodedetectionevalapp). The application also unloads models and uninstalls the deployments of the shadow mode if requested. The deployed models and Helm releases are kept in the model bookkeeping file of the model repository. Example: [`params.ml_model_upgrade.yml`](config/params.ml_model_upgrade.yml).

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `applications.ml_model_upgrade.model_repo_path` | `string` | `""` | Local directory where ML models are staged for deployment: used as the Triton model repository (`TRITON_MODEL_REPO`) and to store the model bookkeeping file; required by the application |
| `applications.ml_model_upgrade.ml_models_volume_claim_name` | `string` | `persistent-volume-claim-ml-models` | Name of the PersistentVolumeClaim providing the ML model repository volume mounted into deployments |
| `applications.ml_model_upgrade.target_k8s_node_label_key` | `string` | `""` | Key of the Kubernetes node label used to look up the deployment profile of a deployment target (default: `k8s_node_label_key`); if empty, the node name identifies the deployment target |
| `applications.ml_model_upgrade.baseline_its_service_name_prefix` | `string` | `point-cloud-object-detection` | Name prefix of the baseline ITS service deployment on the node of a deployment target (its name without the node suffix): its Triton server (env `TRITON_SERVER_URL`) must be the deployment target, and in Shadow Mode, the configuration of the 'shadow' ROS node is derived from its ConfigMap (`<prefix>-<node>-params-yml`) |
| `applications.ml_model_upgrade.triton_server_port` | `int` | `8000` | Port of the HTTP API of the Triton Inference Servers, used to load and unload models |
| `applications.ml_model_upgrade.strategy_dynamic_reconfiguration.ros_node_name` | `string` | `point_cloud_object_detection` | Name of the ROS node to be dynamically reconfigured |
| `applications.ml_model_upgrade.strategy_dynamic_reconfiguration.ros_namespace` | `string` | `perception` | ROS namespace of the ROS node to be dynamically reconfigured |
| `applications.ml_model_upgrade.strategy_shadow_mode.ros_node_name` | `string` | `point_cloud_object_detection_shadow` | Name of the 'shadow' ROS node to be deployed |
| `applications.ml_model_upgrade.strategy_shadow_mode.ros_namespace` | `string` | `perception` | ROS namespace of the 'shadow' ROS node to be deployed |
| `applications.ml_model_upgrade.strategy_shadow_mode.its_service_point_cloud_object_detection.point_cloud_topic` | `string` | `/drivers/point_cloud_fusion/points` | Point cloud topic of the 'shadow' Point Cloud Object Detection |
| `applications.ml_model_upgrade.strategy_shadow_mode.its_service_point_cloud_object_detection.shadow_object_list_topic` | `string` | `/perception/point_cloud_object_detection_shadow/object_list` | Object list topic of the 'shadow' Point Cloud Object Detection |
| `applications.ml_model_upgrade.strategy_shadow_mode.its_service_point_cloud_object_detection.baseline_object_list_topic` | `string` | `/perception/point_cloud_object_detection/object_list` | Object list topic of the baseline Point Cloud Object Detection |

###### `PosePointCloudDBRecordingApp`

Records the topics of the application (e.g., poses and point clouds of vehicles) into a MongoDB database with the [event detector database recording](https://github.com/ika-rwth-aachen/event_detector_db_recording) service (rule `RecordAllRule`) on the node of the application (`header.node_id`), e.g., for the purpose of collective learning. Example: [`params.pose_point_cloud_db_recording.yml`](config/params.pose_point_cloud_db_recording.yml).

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `applications.pose_point_cloud_db_recording.k8s_node_label_key` | `string` | `node_id` | Key of the Kubernetes node label identifying the node of the application (default: `k8s_node_label_key` if set) |

###### `RitaPerceptionOnDemandApp`

Deploys, on each requested stationary roadside ITS station unit (sRISU, identified by its profile ID), the Ouster lidar driver services of the bottom and the top lidar and a [point cloud object detection](https://github.com/openads-project/point_cloud_object_detection) service inferring on the Triton server of the sRISU (`triton-server-<sRISU>`). The ROS parameters of the services are based on ROS parameter file templates in ConfigMaps. Example: [`params.rita_perception_on_demand.yml`](config/params.rita_perception_on_demand.yml).

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `applications.rita_perception_on_demand.k8s_node_label_key` | `string` | `profile` | Key of the Kubernetes node label identifying the sRISUs (default: `k8s_node_label_key` if set) |
| `applications.rita_perception_on_demand.srisu_profile_ids_intersection` | `string[]` | `["srisu1", "srisu2", "srisu3", "srisu4"]` | Profile IDs of the sRISUs at the location 'intersection' (output frame of the object detection) |
| `applications.rita_perception_on_demand.srisu_profile_ids_roundabout` | `string[]` | `["srisu5", "srisu6", "srisu7", "srisu8"]` | Profile IDs of the sRISUs at the location 'roundabout' (output frame of the object detection) |
| `applications.rita_perception_on_demand.pcod.ros_namespace` | `string` | `perception` | ROS namespace of the Point Cloud Object Detection |
| `applications.rita_perception_on_demand.pcod.ros_node_name` | `string` | `point_cloud_object_detection` | Name of the ROS node of the Point Cloud Object Detection |
| `applications.rita_perception_on_demand.pcod.point_cloud_topic` | `string` | `~/point_cloud` | Point cloud topic of the Point Cloud Object Detection |
| `applications.rita_perception_on_demand.pcod.object_list_topic` | `string` | `~/object_list` | Object list topic of the Point Cloud Object Detection |
| `applications.rita_perception_on_demand.pcod.ml_models_volume_claim_name` | `string` | `persistent-volume-claim-ml-models` | Name of the PersistentVolumeClaim providing the ML model repository volume mounted into the Point Cloud Object Detection |
| `applications.rita_perception_on_demand.pcod.ml_models_target_mount_path` | `string` | `/model-volume` | Mount path of the ML model repository volume in the Point Cloud Object Detection |
| `applications.rita_perception_on_demand.pcod.model_repository` | `string` | `""` | Repository of the ML model of the Point Cloud Object Detection; if empty, the model repository of the ROS parameter file template is used |
| `applications.rita_perception_on_demand.pcod.configmap_ros_param_file_template` | `string` | `pcod-params-template` | Name of the ConfigMap containing the ROS parameter file template of the Point Cloud Object Detection |
| `applications.rita_perception_on_demand.pcod.file_name_ros_param_file_template` | `string` | `params_pbod_risu_combined.yml.tpl` | File name of the ROS parameter file template of the Point Cloud Object Detection |
| `applications.rita_perception_on_demand.ouster_<bottom\|top>_lidar.ros_namespace` | `string` | `/drivers/ouster_lidar_<bottom\|top>` | ROS namespace of the Ouster Lidar Driver of the bottom/top lidar |
| `applications.rita_perception_on_demand.ouster_<bottom\|top>_lidar.ros_node_name` | `string` | `driver` | Name of the ROS node of the Ouster Lidar Driver of the bottom/top lidar |
| `applications.rita_perception_on_demand.ouster_<bottom\|top>_lidar.configmap_ros_param_file_template` | `string` | `ouster-lidar-<bottom\|top>-params-template` | Name of the ConfigMap containing the ROS parameter file template of the Ouster Lidar Driver of the bottom/top lidar |
| `applications.rita_perception_on_demand.ouster_<bottom\|top>_lidar.file_name_ros_param_file_template` | `string` | `driver_params.yaml.tpl` | File name of the ROS parameter file template of the Ouster Lidar Driver of the bottom/top lidar |
| `applications.rita_perception_on_demand.ouster_<bottom\|top>_lidar.node_port_range_start` | `int` | `32501` (bottom), `32551` (top) | Start of the node port range of the Ouster Lidar Driver of the bottom/top lidar |

###### `RitaROSRecordingOnDemandApp`

Triggers the [event detector bag recording](https://github.com/ika-rwth-aachen/event_detector_bag_recording) service on the requested sRISUs: it executes a command in their running pods, which publishes the start of a recording covering a time window around the event timestamp of the application. Example: [`params.rita_ros_recording_on_demand.yml`](config/params.rita_ros_recording_on_demand.yml).

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `applications.rita_ros_recording_on_demand.topic_list` | `string[]` | `[]` | Topics to be recorded |
| `applications.rita_ros_recording_on_demand.client_name_event_detector_buffer` | `string` | `srisu` | Client name of the buffer in the event detector |
| `applications.rita_ros_recording_on_demand.target_pod_name_prefix` | `string` | `event-detector-bag-recording` | Name prefix of the pods receiving the command |
| `applications.rita_ros_recording_on_demand.start_recording_topic` | `string` | `/event_detector/start_recording` | Topic on which the Event Detector Bag Recording starts the recording |
| `applications.rita_ros_recording_on_demand.recording_pre_event_duration_sec` | `float` | `10.0` | Duration before the event timestamp to be recorded from the buffer of the event detector [s] |
| `applications.rita_ros_recording_on_demand.recording_post_event_duration_sec` | `float` | `20.0` | Duration after the event timestamp to be recorded [s] |

###### `ShadowModeDetectionEvalApp`

Compares the object lists of the baseline and the 'shadow' (candidate) model in the Shadow Mode of the [`MLModelUpgradeApp`](#mlmodelupgradeapp). On the node of each deployment target, the [event detector recording trigger](https://github.com/ika-rwth-aachen/event_detector_recording_trigger) service runs the rule [`ShadowModeEvaluatorRule`](https://github.com/ika-rwth-aachen/event_detector_recording_trigger/tree/main/event_detector_recording_trigger_plugin#shadowmodeevaluatorrule), which publishes evaluation metrics and triggers bag recordings. The [event detector with database recording plugin](https://github.com/ika-rwth-aachen/event_detector_db_recording) on the database host node records the evaluation metrics of all nodes.

<details><summary><i>Click to show the parameters</i></summary>

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `applications.shadow_mode_detection_eval.k8s_node_label_key` | `string` | `profile` | Key of the Kubernetes node label used to look up the database host node (default: `k8s_node_label_key` if set) |
| `applications.shadow_mode_detection_eval.database_host_k8s_node_label_value` | `string` | `server` | Value of the Kubernetes node label identifying the database host node |
| `applications.shadow_mode_detection_eval.eval_metrics_topic_type` | `string` | `shadow_mode_detection_eval_msgs__DetectionEvalMetrics` | Message type of the evaluation metrics topics to be recorded |
| `applications.shadow_mode_detection_eval.shadow_mode_evaluator_rule.stamp_tolerance` | `float` | `0.0` | Max stamp difference of a baseline/candidate frame pair (0 = identical) [s] |
| `applications.shadow_mode_detection_eval.shadow_mode_evaluator_rule.iou_fg` | `float` | `0.5` | BEV IoU threshold above which a same-class pair counts as AGREEMENT |
| `applications.shadow_mode_detection_eval.shadow_mode_evaluator_rule.iou_bg` | `float` | `0.1` | BEV IoU threshold below which a pair is rejected (baseline-only / candidate-only) |
| `applications.shadow_mode_detection_eval.shadow_mode_evaluator_rule.persistence_m` | `int` | `3` | M-of-N persistence: required hits ... |
| `applications.shadow_mode_detection_eval.shadow_mode_evaluator_rule.persistence_n` | `int` | `5` | M-of-N persistence: ... within the last N frames |
| `applications.shadow_mode_detection_eval.shadow_mode_evaluator_rule.persistence_gate` | `float` | `1.5` | M-of-N persistence: frame-to-frame association gate [m] |
| `applications.shadow_mode_detection_eval.shadow_mode_evaluator_rule.cusum_k` | `float` | `0.5` | CUSUM slack [sigma] |
| `applications.shadow_mode_detection_eval.shadow_mode_evaluator_rule.cusum_h` | `float` | `5.0` | CUSUM alarm threshold [sigma] |
| `applications.shadow_mode_detection_eval.shadow_mode_evaluator_rule.cusum_z_clip` | `float` | `2.5` | CUSUM max standardized sample per frame, >= 3 elevated frames per alarm (0 = no clipping) [sigma] |
| `applications.shadow_mode_detection_eval.shadow_mode_evaluator_rule.reference_frames` | `int` | `600` | CUSUM online warm-up length [frames] |
| `applications.shadow_mode_detection_eval.shadow_mode_evaluator_rule.point_threshold` | `float` | `0.0` | Discrepancy score threshold for POINT triggers (0 = disabled) |
| `applications.shadow_mode_detection_eval.shadow_mode_evaluator_rule.budget_seconds_per_hour` | `float` | `300.0` | Raw-data recording budget (0 = unlimited) [s/h] |
| `applications.shadow_mode_detection_eval.shadow_mode_evaluator_rule.aggregation_window_size` | `int` | `50` | Rolling window size for aggregated metrics (count-based) |
| `applications.shadow_mode_detection_eval.shadow_mode_evaluator_rule.past_buffer_duration` | `float` | `3.0` | Ring-buffer duration before the trigger event [s] |
| `applications.shadow_mode_detection_eval.shadow_mode_evaluator_rule.future_duration` | `float` | `0.0` | Additional capture duration after the trigger event [s] |
| `applications.shadow_mode_detection_eval.shadow_mode_evaluator_rule.trigger_cooldown` | `float` | `5.0` | Minimum time between two consecutive triggers [s] |
| `applications.shadow_mode_detection_eval.shadow_mode_evaluator_rule.reference_mu` | `float[]` | `[]` | Optional static CUSUM reference mean (3 values: discrepancy_score, baseline_only_rate, mean_offset); empty to use the online warm-up |
| `applications.shadow_mode_detection_eval.shadow_mode_evaluator_rule.reference_sigma` | `float[]` | `[]` | Optional static CUSUM reference standard deviation (3 values, same order); empty to use the online warm-up |
| `applications.shadow_mode_detection_eval.shadow_mode_evaluator_rule.target_topics_to_record` | `string[]` | `[]` | Topics to record on trigger; the object list topic of the 'shadow' model is appended automatically |
| `applications.shadow_mode_detection_eval.shadow_mode_evaluator_rule.target_client.name` | `string` | `client` | Name of the target client of the Event Detector with bag recording plugin |
| `applications.shadow_mode_detection_eval.shadow_mode_evaluator_rule.target_client.start_recording_topic` | `string` | `/event_detector_bag_recording/start_recording` | Topic to start a bag recording on the target client |
| `applications.shadow_mode_detection_eval.shadow_mode_evaluator_rule.target_client.stop_recording_topic` | `string` | `/event_detector_bag_recording/end_recording` | Topic to stop a bag recording on the target client |

</details>

</details>

##### ITS Services

An ITS service is one containerized service, deployed as one Helm release of its chart. The chart and the container image of each type are selected with the [application registry interface](../doc/IMPLEMENTATION.md#application-registry-interface); the default chart of a type is given in the attribute `default_chart` of its class in [`services`](application_manager/services/). The Object Fusion, the Cooperative Trajectory Planner and the Ouster lidar driver have no public chart: their charts must be specified in the application registry interface. For an ITS service deployed as custom resource, the Application Manager gives the chart to the custom operator in the custom resource. The parameters of an ITS service apply to all its instances, independent of the requesting application.

| ITS service | Type | Deployed as | Used by |
| --- | --- | --- | --- |
| [`CooperativeTrajectoryPlannerService`](#cooperativetrajectoryplannerservice) | `TYPE_COOPERATIVE_TRAJECTORY_PLANNER` | custom resource `CooperativeTrajectoryPlanner` | `CooperativePerceptionPlanningApp`, `CooperativeTrajectoryPlanningApp` |
| [`EventDetectorDatabaseService`](#eventdetectordatabaseservice) | `TYPE_EVENT_DETECTOR_DATABASE` | Helm release | `PosePointCloudDBRecordingApp`, `ShadowModeDetectionEvalApp` |
| [`EventDetectorRecordingTriggerService`](#eventdetectorrecordingtriggerservice) | `TYPE_EVENT_DETECTOR_RECORDING_TRIGGER` | Helm release | `ShadowModeDetectionEvalApp` |
| [`K8sConfigmapWatcherService`](#k8sconfigmapwatcherservice) | `TYPE_K8S_CONFIGMAP_WATCHER` | Helm release of the custom operator of the reconfigured service | Object Fusion, Cooperative Trajectory Planner |
| [`ObjectFusionService`](#objectfusionservice) | `TYPE_OBJECT_FUSION` | custom resource `ObjectFusion` | `CollectivePerceptionApp`, `CooperativePerceptionPlanningApp` |
| [`OusterLidarDriverService`](#ousterlidardriverservice) | `TYPE_OUSTER_LIDAR` | Helm release | `RitaPerceptionOnDemandApp` |
| [`PointCloudObjectDetectionService`](#pointcloudobjectdetectionservice) | `TYPE_POINT_CLOUD_OBJECT_DETECTION` | custom resource `ObjectDetection` (shared) or Helm release (dedicated) | `CollectivePerceptionApp`, `CooperativeTrajectoryPlanningApp`, `MLModelUpgradeApp`, `RitaPerceptionOnDemandApp` |

<details><summary><i>Click to show</i></summary>

###### `CooperativeTrajectoryPlannerService`

Plans the trajectories of the requesters at a location. Deployed as custom resource [`CooperativeTrajectoryPlanner`](../custom-operators/cooperative-trajectory-planner/custom-resource-definition/cooperative_trajectory_planner_crd.yml) per location on a node, shared by its requesters; the operator installs the planner and a [K8s ConfigMap Watcher](https://github.com/ika-rwth-aachen/k8s_configmap_watcher), which reconfigures the running planner. Its inputs are configured by the application using it, e.g., EgoData (`CooperativeTrajectoryPlanningApp`) or CAMs (`CooperativePerceptionPlanningApp`) as ego input.

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `services.cooperative_trajectory_planner.use_sim_time` | `bool` | `false` | Whether to use simulation time (`/clock` has to be published on the node of the planner, e.g., by a bag player) |
| `services.cooperative_trajectory_planner.planning_frame` | `string` | `""` | Frame of all ego data and trajectories (planner parameter `planning_frame`, e.g., `carla_map`); empty to keep the default of the planner |

###### `EventDetectorDatabaseService`

Records topics into a MongoDB database with the [event detector with database recording plugin](https://github.com/ika-rwth-aachen/event_detector_db_recording) (rule `RecordAllRule`). Deployed as Helm release `event-detector-db-recording-<node>` (or with an application-specific name).

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `services.event_detector_database.use_sim_time` | `bool` | `false` | Whether to use simulation time, e.g., when playing bag files |
| `services.event_detector_database.large_data_volume_host_path` | `string` | `""` | Host path of the volume for large data |
| `services.event_detector_database.database.host` | `string` | `db` | Hostname (or IP address) of the MongoDB instance |
| `services.event_detector_database.database.name` | `string` | `db` | Name of the MongoDB database |
| `services.event_detector_database.database.port` | `int` | `27017` | Port of the MongoDB instance |
| `services.event_detector_database.database.user` | `string` | `""` | Username used to authenticate against the MongoDB instance |
| `services.event_detector_database.database.pass` | `string` | `""` | Password used to authenticate against the MongoDB instance |
| `services.event_detector_database.database.large_data_root` | `string` | `""` | Directory for large data storage (inside the container) |
| `services.event_detector_database.buffer.default_time` | `float` | `60.0` | Buffer duration, must be >= `analysis.default_period` [s] |
| `services.event_detector_database.buffer.default_queue_size` | `int` | `20` | Default subscriber queue size |
| `services.event_detector_database.buffer.use_msg_stamp` | `bool` | `true` | Whether to use the message stamp for sorting, if present |
| `services.event_detector_database.analysis.default_period` | `float` | `60.0` | Analysis bucket period, one document per period [s] |

###### `EventDetectorRecordingTriggerService`

[Event detector whose rules trigger bag recordings](https://github.com/ika-rwth-aachen/event_detector_recording_trigger) on target clients; the rules are configured by the application using it. Deployed as Helm release `event-detector-recording-trigger-<node>` (or with an application-specific name).

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `services.event_detector_recording_trigger.use_sim_time` | `bool` | `false` | Whether to use simulation time, e.g., when playing bag files |
| `services.event_detector_recording_trigger.buffer.default_time` | `float` | `2.0` | Buffer duration to keep the latest data for evaluation [s] |
| `services.event_detector_recording_trigger.buffer.default_queue_size` | `int` | `10` | Default subscriber queue size |
| `services.event_detector_recording_trigger.buffer.use_msg_stamp` | `bool` | `true` | Whether to use the message stamp for sorting, if present |
| `services.event_detector_recording_trigger.analysis.default_period` | `float` | `0.1` | Default evaluation interval of the rules [s] |

###### `K8sConfigmapWatcherService`

The [K8s ConfigMap Watcher](https://github.com/ika-rwth-aachen/k8s_configmap_watcher) applies changes of the ROS 2 parameters file in a ConfigMap to the running ROS node of a service without restart. It is deployed by the custom operator of the service it reconfigures ([Object Fusion](../custom-operators/object-fusion/custom-resource-definition/object_fusion_crd.yml), [Cooperative Trajectory Planner](../custom-operators/cooperative-trajectory-planner/custom-resource-definition/cooperative_trajectory_planner_crd.yml)) as release `<service>-watcher` and has no custom resource of its own.

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `services.k8s_configmap_watcher.service_account_name` | `string` | `service-account-configmap-watcher` | Kubernetes service account of the watchers, which must be allowed to `get` and `watch` the watched ConfigMaps |

###### `ObjectFusionService`

Fuses the object lists of the stationary sensors at a location with the inputs of the requesters. Deployed as custom resource [`ObjectFusion`](../custom-operators/object-fusion/custom-resource-definition/object_fusion_crd.yml) per location on a node, shared by its requesters; the operator installs the Object Fusion and a K8s ConfigMap Watcher, which reconfigures the running Object Fusion. Its inputs are configured by the application using it, e.g., EgoData and object lists (`CollectivePerceptionApp`) or CAMs, CPMs, and object lists (`CooperativePerceptionPlanningApp`).

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `services.object_fusion.use_sim_time` | `bool` | `false` | Whether to use simulation time (`/clock` has to be published on the node of the fusion, e.g., by a bag player) |
| `services.object_fusion.output_frame` | `string` | `map` | Frame in which the fused object lists are published (CAMs and CPMs are transformed into it) |
| `services.object_fusion.csv_output` | `bool` | `true` | Whether to save the fused trajectories as CSV files |
| `services.object_fusion.yaml_output` | `bool` | `true` | Whether to save the fused trajectories as YAML files |

###### `OusterLidarDriverService`

Receives the lidar data of an Ouster sensor on node ports of a node. Deployed as Helm release. It declares no parameters of its own; its deployments are configured by the application using it, e.g., `applications.rita_perception_on_demand.ouster_<bottom|top>_lidar.*`.

###### `PointCloudObjectDetectionService`

[Detects objects in a point cloud topic and publishes them as object list](https://github.com/openads-project/point_cloud_object_detection), inferring on a Triton Inference Server. Deployed as custom resource [`ObjectDetection`](../custom-operators/object-detection/custom-resource-definition/object_detection_crd.yml) per point cloud source on a node, shared by its requesters, or as Helm release (`RitaPerceptionOnDemandApp`, `MLModelUpgradeApp`).

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `services.point_cloud_object_detection.use_sim_time` | `bool` | `false` | Whether to use simulation time, e.g., when playing bag files |

</details>

##### Connections

A connection bridges ROS 2 topics from a source Kubernetes node to a target node. A connection with `requester_ids` is shared and deployed as custom resource ([`MqttConnection`](../custom-operators/mqtt-connection/custom-resource-definition/mqtt_connection_crd.yml)); a connection without `requester_ids` is dedicated to its deployment request and deployed as Helm releases.

<details><summary><i>Click to show</i></summary>

###### `MQTTConnection`

Type `TYPE_MQTT`: an MQTT client on the source node publishes the source topics to the MQTT broker, an MQTT client on the target node publishes them as the target topics. Deployed as custom resource [`MqttConnection`](../custom-operators/mqtt-connection/custom-resource-definition/mqtt_connection_crd.yml) (shared) or as Helm releases `mqtt-connection-<connection ID>-source` and `-target` (dedicated). The clients are placed by the node label `connections.mqtt.k8s_node_label_key`. The broker is selected in this order: the only configured broker, the broker on `broker_node_id` of the connection, the broker on the target node, the broker on the source node.

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `connections.mqtt.broker_nodes` | `string[]` | `[]` | Kubernetes nodes running an MQTT broker |
| `connections.mqtt.brokers.<broker node>.host` | `string` | - | IP address or hostname of the MQTT broker on the node `<broker node>` of `connections.mqtt.broker_nodes`; required |
| `connections.mqtt.brokers.<broker node>.port` | `int` | - | Port of the MQTT broker on the node `<broker node>`; required |
| `connections.mqtt.already_bridged_topics` | `string[]` | `[]` | Topics already bridged by the initial deployment, which the MQTT clients of the Connections skip |
| `connections.mqtt.k8s_node_label_key` | `string` | `node_id` | Key of the Kubernetes node label identifying the source and the target node of the connections (default: `k8s_node_label_key` if set) |

</details>

#### Parameters

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `k8s_node_label_key` | `string` | - | Key of the Kubernetes node label used to identify nodes in the cluster. If set, it is the default of the node label keys of all applications and of the Connections. If empty, each of them keeps its own default. |
| `cluster_config` | `string` | - | Kubernetes cluster configuration file (absolute or relative to the working directory); if empty, the environment variable KUBECONFIG, the in-cluster configuration (inside a Kubernetes pod) or ~/.kube/config is used. |
| `deployment_action_name` | `string` | - | Name of the action receiving the deployment requests. |
| `helm_release_tag` | `string` | - | Prefix for Helm releases installed by the Application Manager |
| `namespace` | `string` | `default` | Namespace in which the deployment is created. |
| `ros_middleware_implementation` | `string` | `rmw_fastrtps_cpp` | ROS Middleware Implementation to be used by deployed applications. |
| `zenoh_router_port` | `int` | `7447` | Port of the Zenoh routers of the nodes. With RMW Zenoh, the deployed ITS services connect to the Zenoh router of their node at this port. |
| `configmap_application_registry_interface` | `string` | - | Name of ConfigMap containing the application registry interface file. |
| `secret_credentials_app_registry` | `string` | - | Name of the secret (type kubernetes.io/dockerconfigjson) containing the registry credentials: used for pulling Helm charts from OCI registries, as image pull secret, and for the model registry. |
| `uri_model_registry` | `string` | - | URI of the model registry. |

## Launch Files

### [`application_manager.launch.py`](launch/application_manager.launch.py)

| Argument | Default | Description |
| --- | --- | --- |
| `name` | `"application_manager"` | node name |
| `namespace` | `""` | node namespace |
| `params` | `os.path.join(get_package_share_directory("application_manager"), "config", "params.yml")` | path to parameter file |
| `log_level` | `"info"` | ROS logging level (debug, info, warn, error, fatal) |
