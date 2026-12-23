# `application_manager_examples`

Action clients sending example deployment and shutdown requests of the applications to the Application Manager

Each executable sends one deployment or shutdown request (action [`application_manager_interfaces/action/DeploymentRequest`](https://github.com/ika-rwth-aachen/application_manager_interfaces/blob/main/application_manager_interfaces/action/DeploymentRequest.action)) to the [Application Manager](../application_manager/README.md), waits for the result, and exits with 0 if the request succeeded. The requests fit the example [parameter files](../application_manager/config/) of the Application Manager. The shutdown request of a shared application withdraws the request of the given requester; that of a dedicated application only contains the ID of the deployment request. All executables list their options with `--help` and wait for the action server at most `--timeout` seconds (default 30).

The default action name matches the example parameter files: `/event_detector_operator_plugin/operator_plugin/deployment_request`, or `/analysis/deployment_request` for the Cooperative Perception and Planning and the ML Model Upgrade applications. Another action name is set with the parameter `action_name`, e.g.:

```bash
ros2 run application_manager_examples deploy_pose_point_cloud_db_recording --ros-args -p action_name:=/analysis/deployment_request
```

| Executable | Request | Options |
| --- | --- | --- |
| `deploy_collective_perception`, `shutdown_collective_perception` | `CollectivePerceptionApp` of a requester at the intersection | `--requester` (default `vehicle00`), `--pointcloud` (lidar point cloud of the requester as additional input) |
| `deploy_cooperative_perception_planning`, `shutdown_cooperative_perception_planning` | `CooperativePerceptionPlanningApp` as sent by the analysis rule `CooperativePerceptionPlanningRule` | `--location` (`intersection` or `roundabout`), `--requester` (repeatable, default `vehicle1`) |
| `deploy_cooperative_trajectory_planning`, `shutdown_cooperative_trajectory_planning` | `CooperativeTrajectoryPlanningApp` of a requester at the intersection | `--requester` (default `vehicle_00`) |
| `deploy_ml_model_upgrade` | `MLModelUpgradeApp` deploying, upgrading, or unloading an ML model, or uninstalling the shadow mode | `--strategy`, `--uninstall-strategy`, `--model-name`, `--model-version`, `--model-tag`, `--target`, `--not-triton-based`, `--unload` |
| `deploy_pose_point_cloud_db_recording`, `shutdown_pose_point_cloud_db_recording` | `PosePointCloudDBRecordingApp` recording the poses and point clouds of vehicles | `--vehicle` (repeatable, default `vehicle_00` and `vehicle_01`) |
| `deploy_rita_perception_on_demand`, `shutdown_rita_perception_on_demand` | `RitaPerceptionOnDemandApp` on sRISUs | `--srisu` (repeatable, default `srisu1` and `srisu4`) |
| `trigger_rita_ros_recording_on_demand` | `RitaROSRecordingOnDemandApp` with the current time as event time | `--location` (`intersection`: `srisu1` to `srisu4`, `roundabout`: `srisu5` to `srisu8`) |

## Nodes

### `deployment_request_client`

#### Parameters

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `action_name` | `string` | `default_action_name` | Name of the deployment request action of the Application Manager |
