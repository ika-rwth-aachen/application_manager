# Application Manager: Implementation

This document describes how the [Application Manager](../README.md) processes deployment requests and realizes them on Kubernetes. The applications, ITS services, connections, and parameters mentioned below are documented in the [package README](../application_manager/README.md).


## Processing Chain

```mermaid
flowchart LR
    ED["Event detector<br/>(operator plugin)"] -- "DeploymentRequest<br/>(ROS 2 action)" --> AM["Application Manager"]
    AM -- "shared: JSON merge patch of custom resources<br/>dedicated: helm install / uninstall<br/>one-shot: command in a pod" --> API["Kubernetes API server"]
    API -- "watch custom resources" --> OP["Custom operators"]
    OP -- "helm install / upgrade / uninstall,<br/>status of the custom resources" --> API
    API --> PODS["ITS service pods"]
    AM -- "one-shot: Triton HTTP API" --> PODS
    API -. "watch ConfigMap" .-> CMW["K8s ConfigMap Watcher"]
    CMW -. "SetParametersAtomically" .-> PODS
```

1. A client, e.g., an analysis rule of the [event detector with operator plugin](https://github.com/ika-rwth-aachen/event_detector_operator), detects a current demand and sends a deployment request. It describes the demanded applications, the connections between nodes, the requesters (e.g., connected vehicles), and whether the demand ends (`shutdown`). The client does not know the state of the cluster.
1. The Application Manager decomposes each application of the deployment request into ITS services and connections, decides on their placement and configuration, and chooses how to realize them depending on who owns their lifecycle (see [Lifecycle Ownership](#lifecycle-ownership)).
1. The custom operators reconcile the Helm releases of each custom resource with its requests and report the observed state in its status.
1. Kubernetes runs the pods. The [K8s ConfigMap Watcher](https://github.com/ika-rwth-aachen/k8s_configmap_watcher) deployed next to a service applies a changed ROS 2 parameters file to the running service without restart.


## Processing of a Deployment Request

- Deployment requests are goals of the action [`application_manager_interfaces/action/DeploymentRequest`](https://github.com/ika-rwth-aachen/application_manager_interfaces/blob/main/application_manager_interfaces/action/DeploymentRequest.action) with the name `deployment_action_name`. The node runs a single-threaded executor, so goals are executed one after the other; further goals wait in the goal service queue (depth 100).
- Per application, the Application Manager configures the Helm releases of the dedicated ITS services, the custom resources of the shared ITS services, and the commands of the one-shot actions, depending on the application type. The connections are split into shared and dedicated connections (see [Connections](#connections)).
- Then it installs or upgrades all Helm releases concurrently (not on shutdown), patches all custom resources concurrently, and executes all commands concurrently. On shutdown, it uninstalls the Helm releases stored for the ID of the deployment request.
- The Application Manager publishes one feedback message per operation. The goal succeeds if all operations succeeded and is aborted otherwise. An invalid deployment request (e.g., a missing parameter needed by the application) aborts the goal with the error as result message.


## Lifecycle Ownership

Who owns the lifecycle of a workload decides how it is realized:
- **Shared** ITS services and connections are requested by several requesters, possibly via several applications, e.g., the object fusion at an intersection approached by several vehicles.
- **Dedicated** ITS services and connections belong to one deployment request, e.g., the perception services on roadside units.
- **One-shot actions** leave no workload behind, e.g., triggering a recording in running pods or loading an ML model into a Triton Inference Server.

| | Shared | Dedicated | One-shot action |
| --- | --- | --- | --- |
| Lifecycle owner | All requests in the custom resource (requesters × deployment requests) | One deployment request ID | None |
| Selected by | Application type; connection **with** `requester_ids` | Application type; connection **without** `requester_ids` | Application type |
| Realized as | One custom resource per service instance, whose custom operator installs the Helm releases | Helm releases installed by the Application Manager | Command in a running pod, Triton HTTP API |
| Bookkeeping | `spec.requests` (desired) and `status` (observed) of the custom resource | Memory of the Application Manager, per deployment request ID | None |
| Stop | The request is withdrawn; the operator uninstalls the releases when no request is left | Shutdown request with the same ID | — |
| Restart of the Application Manager | No effect | Bookkeeping lost | — |
| Examples | `CollectivePerceptionApp`, `CooperativePerceptionPlanningApp`, `CooperativeTrajectoryPlanningApp` | `MLModelUpgradeApp`, `PosePointCloudDBRecordingApp`, `RitaPerceptionOnDemandApp` | `RitaROSRecordingOnDemandApp`, ML model unload |

An ITS service demanded by several requesters cannot be dedicated: a dedicated deployment belongs to a single deployment request, and its bookkeeping does not keep track of the other requesters that still demand the instance. The first shutdown request would therefore remove the instance for all requesters. A shared instance, in contrast, keeps the requests of all its requesters in its custom resource and is removed only when the last request is withdrawn.

### Shared: Custom Resources

Each shared ITS service instance has one custom resource. Its name is derived from what makes the instance unique, not from the requester or the application, so at most one instance per service, node, and location or client exists:

| Kind | Name | Helm releases installed by the operator |
| --- | --- | --- |
| `ObjectDetection` | `pcod-<node>-<client>` (one per point cloud source) | Point Cloud Object Detection |
| `ObjectFusion` | `object-fusion-<node>-<location>` | Object Fusion, K8s ConfigMap Watcher (`-watcher`) |
| `CooperativeTrajectoryPlanner` | `coop-traj-planner-<node>-<location>` | Cooperative Trajectory Planner, K8s ConfigMap Watcher (`-watcher`) |
| `MqttConnection` | `mqtt-connection-<connection ID>` | MQTT clients on the source and the target node |

- The Application Manager applies the custom resources as JSON merge patch. A request is keyed by `<requester ID>@<deployment request ID>`, so a requester can request the same service via several applications and withdraw the requests independently. A start request adds its keys and leaves the requests of others untouched; a shutdown request sets its keys to `null` and does not create a missing custom resource.
- Everything outside `spec.requests` (e.g., the location inputs, the charts, and the Helm values) is written by every start request, so the last start request determines it.
- `spec.charts` gives the chart of each ITS service of the custom resource by type, as resolved with the [application registry interface](#application-registry-interface), e.g., `TYPE_OBJECT_FUSION: {chart: oci://…/object-fusion, chartVersion: "1.4.0"}`. `chartVersion` is `null` for the latest release. If the chart changes (e.g., after a restart of the Application Manager with another interface), the operator upgrades the Helm release to it.
- The custom operators are stateless. On every change of the spec, an operator merges the inputs of the location and of all requests, installs or upgrades its Helm releases, or uninstalls them if no request is left (phase `Idle`; the custom resource is kept).
- The Object Fusion and the Cooperative Trajectory Planner are reconfigured at runtime: the upgrade changes the ConfigMap with their ROS 2 parameters file, and the [K8s ConfigMap Watcher](https://github.com/ika-rwth-aachen/k8s_configmap_watcher) sets the changed parameters in the running node.
- The MQTT clients read their topics only at startup: the operator sets the checksum of their ROS 2 parameters file as pod annotation, so Kubernetes restarts a client when its topics change (requires the `overrides` of the `openadservice` chart, version 1.3.0 or later).

### Dedicated: Helm Releases

- The Application Manager installs the Helm releases (install or upgrade) and stores them under the ID of the deployment request. A shutdown request with the same ID uninstalls them.
- The release names are derived from the service and the node, e.g., `point-cloud-object-detection-<node>`, prefixed with `helm_release_tag` if set.
- The bookkeeping is kept in memory and is lost when the Application Manager restarts. `MLModelUpgradeApp` additionally keeps the deployed models and their releases in `model_bookkeeping.yaml` in the model repository (`applications.ml_model_upgrade.model_repo_path`).

### One-Shot Actions

- `RitaROSRecordingOnDemandApp` executes a command in the running [Event Detector Bag Recording](https://github.com/ika-rwth-aachen/event_detector_bag_recording) pods of the requested sRISUs, which publishes the start of a recording with a time window around the event.
- `MLModelUpgradeApp` loads and unloads models via the HTTP API of the Triton Inference Servers.


## Placement and Configuration of the ITS Services

- The ITS services run on the node given by the application, e.g., `header.node_id`. If the application has a node label key (`applications.<application>.k8s_node_label_key`, default `k8s_node_label_key`), the pods get a node selector `<key>: <node ID>`; otherwise, they are placed by the node name.
- The Helm values follow the [OpenADS base chart](https://github.com/openads-project/openads-helm) `openadservice`: name, labels (`tag: application-manager`), container image (if set in the [application registry interface](#application-registry-interface)), image pull secret (`secret_credentials_app_registry`), ROS 2 parameters file, and the ROS middleware `ros_middleware_implementation`.
- With `rmw_zenoh_cpp`, an ITS service connects to the Zenoh router of its node, the Kubernetes service `zenoh-router-<node>` at port `zenoh_router_port`, and waits for it before its start. Shared memory transport is disabled.


## Connections

- A connection bridges ROS 2 topics from a source Kubernetes node to a target Kubernetes node with a pair of MQTT clients: the source client publishes the source topics to the MQTT broker as `mqtt/<ROS topic>`, the target client publishes them as the target topics. A connection bridges in one direction only.
- A connection **with** `requester_ids` is shared and deployed as custom resource `MqttConnection`; the operator merges the topics of all requests. A connection **without** `requester_ids` is dedicated to the deployment request and deployed as Helm releases. The Application Manager warns if a shared application comes with dedicated connections.
- Topics listed in `connections.mqtt.already_bridged_topics` are already bridged by the initial deployment and skipped.


## Application Registry Interface

The application registry interface selects the Helm chart and the container image per type of ITS service or connection. It is read once at startup from the key `application_registry_interface.yml` of the ConfigMap `configmap_application_registry_interface`. Types without entry use the defaults. The Object Fusion, the Cooperative Trajectory Planner and the Ouster lidar driver have no public chart, hence no default chart: their entries must specify `chart`, otherwise their deployment requests are aborted.

```yaml
helm_charts:
  - type: "TYPE_EVENT_DETECTOR_DATABASE"
    # OCI reference without tag, or an absolute local path to a chart archive or directory (e.g., for debugging)
    chart: "oci://ghcr.io/ika-rwth-aachen/event_detector_db_recording/helm/event-detector-db-recording"
    # exact version (OCI tag); without it, the latest release is used (branch builds are prereleases)
    chart_version: "1.1.2"
# optional; without an entry, the image of the chart is used
container_images:
  - type: "TYPE_EVENT_DETECTOR_DATABASE"
    image: "ghcr.io/ika-rwth-aachen/event_detector_db_recording:v1.1.2"
    image_pull_policy: "IfNotPresent"
```

- A chart specified in the interface must be based on the OpenADS base chart `openadservice`: the Application Manager and the custom operators set the Helm values below `openadservice`.
- An invalid interface stops the Application Manager at startup, e.g., an unknown key, a chart reference with tag, or the removed key `chart_name`.
- The charts that the interface specifies for the types installed by the Application Manager are pulled at startup, so that goals do not wait for the registries; a chart that cannot be pulled stops the Application Manager. Other charts are pulled on first use. Each chart is pulled once and cached.
- For a shared ITS service, the Application Manager resolves chart and container image the same way and writes both into its custom resource: the chart in `spec.charts`, the image in the Helm values. The operator installs the chart of the custom resource. It reads the ConfigMap only if configured (`CONFIGMAP_APPLICATION_REGISTRY_INTERFACE`, ideally the same ConfigMap): it pulls the charts the interface specifies at startup and uses them for custom resources without chart. Any other chart is pulled on first use, which delays that reconciliation. See [Custom Operators](../custom-operators/README.md#helm-charts).

| Type | Installed by |
| --- | --- |
| `TYPE_EVENT_DETECTOR_DATABASE`, `TYPE_EVENT_DETECTOR_RECORDING_TRIGGER`, `TYPE_OUSTER_LIDAR` | Application Manager |
| `TYPE_POINT_CLOUD_OBJECT_DETECTION`, `TYPE_MQTT` | Application Manager (dedicated) and custom operators (shared) |
| `TYPE_OBJECT_FUSION`, `TYPE_COOPERATIVE_TRAJECTORY_PLANNER`, `TYPE_K8S_CONFIGMAP_WATCHER` | Custom operators |

### Registry Credentials

The secret `secret_credentials_app_registry` (type `kubernetes.io/dockerconfigjson`) holds the credentials of the registries, e.g., `ghcr.io` (GitHub) and a GitLab container registry. The Application Manager writes its Docker config JSON to a private temporary file and passes it to Helm as registry configuration (`HELM_REGISTRY_CONFIG`), so charts are pulled from GitHub and GitLab alike without credentials on command lines. Public charts are pulled without matching entry. The same secret is the image pull secret of the deployed ITS services and provides the token of the model registry (password of the entry for the host of `uri_model_registry`, otherwise of the first entry).


## Access to the Kubernetes API

- The Application Manager uses the first available cluster configuration, in the same order as [controller-runtime](https://pkg.go.dev/sigs.k8s.io/controller-runtime/pkg/client/config#GetConfig):
    1. the file in the parameter `cluster_config` (absolute or relative to the working directory),
    1. the file(s) in the environment variable `KUBECONFIG`,
    1. the in-cluster configuration, i.e., the service account of the pod (inside a Kubernetes pod, i.e., with the environment variables `KUBERNETES_SERVICE_HOST` and `KUBERNETES_SERVICE_PORT`),
    1. `~/.kube/config`.

  A configuration which is found but cannot be loaded (e.g., a missing file in `cluster_config`) stops the Application Manager; it does not fall back to the next one. The log line `Accessing the Kubernetes cluster with ...` at the start names the configuration in use. Helm uses the same configuration: the file of `cluster_config` or `~/.kube/config` is passed to Helm, otherwise Helm finds `KUBECONFIG` or the in-cluster configuration itself (inside a pod which contains no `~/.kube/config`).
- Its identity needs permissions to read the secret and the ConfigMaps (application registry interface, ROS 2 parameters file templates), to create and patch the custom resources, to install and uninstall the Helm releases (i.e., create and delete their resources), to list pods and nodes, and to execute commands in pods.
- At startup, the Application Manager checks once that Helm can connect to the cluster.


## Structured Log Lines

For the evaluation of the application management, the Application Manager logs structured lines at level INFO: the prefix `[EVAL]` followed by one JSON object on the same line (same format as the event detector rules and the custom operators). To parse them, strip the ANSI color codes, take the text after `[EVAL] ` and parse it as JSON. Example:

```text
[EVAL] {"event": "am_cr_deployed", "goal_id": "5f0c…", "deployment_request_id": "intersection/cooperative-perception-planning", "shutdown": false, "kind": "ObjectFusion", "name": "object-fusion-srisu4-intersection", "operation": "updated", "generation": 42, "resource_version": "1034567", "request_keys_set": ["vehicle12@intersection/cooperative-perception-planning"], "request_keys_withdrawn": [], "succeeded": true, "plural": "objectfusions", "namespace": "default", "start_wall_time_ns": 1796217195982011234, "duration_s": 0.012345, "wall_time_ns": 1796217195994356234}
```

| Event | When | Keys (besides `event` and `wall_time_ns`, the time of the event in ns since the epoch, system clock) |
| --- | --- | --- |
| `am_goal_received` | The Application Manager takes a `DeploymentRequest` goal (goal callback). Goals are processed one after the other, so a goal waits while the previous one is executed | `deployment_request_id`, `shutdown`, `requester_ids` (of all applications and connections), `app_types`, `connection_ids` |
| `am_goal_rejected` | The goal is rejected | `deployment_request_id`, `shutdown`, `error` |
| `am_goal_accepted` | The goal is accepted (directly after `am_goal_received`) | `goal_id` (UUID of the action goal), `deployment_request_id`, `shutdown`, `requester_ids` |
| `am_cr_deployed` | Per custom resource of the goal, after it was patched or created | `goal_id`, `deployment_request_id`, `shutdown`, `kind`, `name`, `operation` (`updated`, `created`, `not_found`, `failed`), `generation` and `resource_version` after the change (the custom operators log the generation they reconcile), `request_keys_set`, `request_keys_withdrawn`, `succeeded`, `plural`, `namespace`, `start_wall_time_ns` and `duration_s` of the API call |
| `am_goal_finished` | All custom resources patched, Helm releases installed and commands executed, before the result is sent | `goal_id`, `deployment_request_id`, `shutdown`, `requester_ids`, `succeeded`, `operations`, `failed_operations`, `custom_resources`, `helm_releases`, `pod_command_executions`, `start_wall_time_ns` and `duration_s` of the execution |


## How to Add a New Application

1. Extend the [`application_manager_interfaces`](https://github.com/ika-rwth-aachen/application_manager_interfaces) with the new application type in `Application.msg` and a message with the information the application needs from a deployment request (e.g., location, requesters, topics).
1. Create a class for the application in [`applications`](../application_manager/application_manager/applications/), derived from `BaseApplication`, e.g., like the [`CollectivePerceptionApp`](../application_manager/application_manager/applications/collective_perception_app.py). It configures its ITS services from the deployment request and generates their Kubernetes resources, e.g., in `generate_custom_resources()` or `generate_helm_releases()`.
1. If the application needs an ITS service that does not exist yet, create a class for it in [`services`](../application_manager/application_manager/services/), e.g., like the [`ObjectFusionService`](../application_manager/application_manager/services/object_fusion_service.py), with its type in the application registry interface and its default chart (None if the chart is not public). An ITS service only depends on the information it needs (e.g., node, location, requesters, topics), not on the requesting application, so that several applications can share it. A shared ITS service builds its requests with `build_requests()` from [`utils.py`](../application_manager/application_manager/utils.py). Pass the service instances to the constructor of the application.
1. Instantiate the application (and new ITS services) in the constructor of `ApplicationManagerNode` in [`application_manager.py`](../application_manager/application_manager/application_manager.py). Declare their parameters with `declare_and_load_parameter()` in a method `load_parameters()` below `applications.<application>.` or `services.<service>.` and call it in `ApplicationManagerNode.load_parameters()`.
1. Add the application to the method of `ApplicationManagerNode` that matches its lifecycle (see [Lifecycle Ownership](#lifecycle-ownership)): `configure_helm_releases_applications()` (dedicated), `configure_custom_resource_deployments_applications()` (shared), or `configure_pod_command_execution_applications()` (one-shot action).
1. A shared ITS service of a new kind needs a Custom Resource Definition and a custom operator, which installs its Helm releases. Add them to [`custom-operators`](../custom-operators/), e.g., like the [Object Fusion operator](../custom-operators/object-fusion/): CRD, operator code with configuration file, and Dockerfile. Add the operator to the matrix of the job `custom-operators` in [`.gitlab-ci.yml`](../.gitlab-ci.yml) and of the job `build` in [`.github/workflows/custom-operators.yml`](../.github/workflows/custom-operators.yml), and its image to `images` in [`.github/workflows/ghcr-cleanup.yml`](../.github/workflows/ghcr-cleanup.yml).
1. Document the application, its ITS services, and their parameters in the [package README](../application_manager/README.md), and add a module with the deployment and shutdown request of the application to the [`application_manager_examples`](../application_manager_examples/README.md) package (executables in its `setup.py`).


## Debugging in a Kubernetes Cluster

- The Application Manager can be debugged in the [Dev Container](../README.md#set-up-development-environment) against a Kubernetes cluster on the host, e.g., a [k3d](https://k3d.io) cluster. Set `--network=host` in the `runArgs` of `.devcontainer/devcontainer.json` (the commented `--network` entry; a local change in the `.openads-dev-environment` submodule) to reach the API server of the cluster, write its configuration into the workspace, e.g., to `cluster_config.yml` (ignored by Git and Docker), set the parameter `cluster_config` to `/docker-ros/ws/src/target/cluster_config.yml` (or export it as `KUBECONFIG` in the terminal of `ros2 launch`), and create the secret `secret_credentials_app_registry`.
- The cluster of the [demo](../README.md#-quick-start) fits the default parameter file [`params.yml`](../application_manager/config/params.yml) (Pose Point Cloud DB Recording application). Create it and apply the [demo](../demo/demo.yml) as in the Quick Start, but stop the Application Manager of the demo (`kubectl scale deployment/application-manager --replicas=0`); its secret, MQTT broker, and MongoDB stay. Write its cluster configuration on the host with `k3d kubeconfig get application-manager-demo > cluster_config.yml`.
- Launch the Application Manager with one of the [example parameter files](../application_manager/config/), e.g., with *Run and Debug* of VS Code or `ros2 launch application_manager application_manager.launch.py params:=<parameter file>`, and send deployment and shutdown requests with the action clients of the [`application_manager_examples`](../application_manager_examples/README.md) package. Observe the result with `helm list`, `kubectl get pods`, and `kubectl get <kind> -o yaml` for the custom resources.
