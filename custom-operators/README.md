# Custom Operators

[Kopf](https://kopf.readthedocs.io) operators which realize the shared ITS services and connections of the [Application Manager](../README.md). The Application Manager adds or withdraws the request of each requester in a Kubernetes custom resource per service instance (JSON merge patch on `spec.requests`). The operator of its kind reconciles the Helm releases with the requests: it installs or upgrades them as long as at least one request is left, uninstalls them when no request is left, and reports the observed state in the status of the custom resource. For details, see [Shared: Custom Resources](../doc/IMPLEMENTATION.md#shared-custom-resources).

| Operator | Custom resource | Helm releases | Used by |
| --- | --- | --- | --- |
| [`cooperative-trajectory-planner`](cooperative-trajectory-planner/) | [`CooperativeTrajectoryPlanner`](cooperative-trajectory-planner/custom-resource-definition/cooperative_trajectory_planner_crd.yml) | Cooperative Trajectory Planner, K8s ConfigMap Watcher | `CooperativePerceptionPlanningApp`, `CooperativeTrajectoryPlanningApp` |
| [`mqtt-connection`](mqtt-connection/) | [`MqttConnection`](mqtt-connection/custom-resource-definition/mqtt_connection_crd.yml) | MQTT client on the source node, MQTT client on the target node | Shared connections (with `requester_ids`) |
| [`object-detection`](object-detection/) | [`ObjectDetection`](object-detection/custom-resource-definition/object_detection_crd.yml) | Point Cloud Object Detection | `CollectivePerceptionApp`, `CooperativeTrajectoryPlanningApp` |
| [`object-fusion`](object-fusion/) | [`ObjectFusion`](object-fusion/custom-resource-definition/object_fusion_crd.yml) | Object Fusion, K8s ConfigMap Watcher | `CollectivePerceptionApp`, `CooperativePerceptionPlanningApp` |

Each operator folder contains the operator (`operator/`), the Custom Resource Definition (`custom-resource-definition/`), and the `Dockerfile`. The code shared by all operators (Helm API, reconciliation, status) is in [`common-utils`](common-utils/).

## Container Images

The images are built by the CI pipelines together with the images of the Application Manager and get the same tags:

```
ghcr.io/ika-rwth-aachen/application_manager/custom-operator/<operator>:<tag>
```

To build an image locally, copy `common-utils` into the build context of the operator:

```bash
# application_manager/custom-operators$
cp -r common-utils object-fusion/common-utils
docker build -t custom-operator/object-fusion object-fusion
```

## Usage

1. Create the Custom Resource Definition, e.g., `kubectl apply -f object-fusion/custom-resource-definition/object_fusion_crd.yml`.
1. Create the secret with the registry credentials and, optionally, the ConfigMap with the application registry interface, as for the Application Manager (see [Application Registry Interface](../doc/IMPLEMENTATION.md#application-registry-interface)).
1. Run the operator in a pod whose service account may watch and patch its custom resources (including their status), read the secret and the ConfigMap, and install the Helm releases of its ITS services. The operator is configured by the environment variables below; empty variables count as unset. Inside a Kubernetes pod, it accesses the cluster with the service account of the pod; otherwise, with the file(s) in the environment variable `KUBECONFIG` or `~/.kube/config`.

| Environment variable | Default | Description |
| --- | --- | --- |
| `SECRET_CREDENTIALS_APP_REGISTRY` | `registry-credentials` | Name of the secret (type `kubernetes.io/dockerconfigjson`) with the credentials of the registries of the Helm charts and container images, also used as image pull secret (Application Manager: `secret_credentials_app_registry`) |
| `CONFIGMAP_APPLICATION_REGISTRY_INTERFACE` | - | Name of the ConfigMap with the application registry interface, ideally the same as for the Application Manager (`configmap_application_registry_interface`): its charts are pulled at startup and used for custom resources without chart, see [Helm Charts](#helm-charts) |
| `NAMESPACE` | namespace of the pod of the operator, `default` outside a pod | Namespace of the secret and the ConfigMap |
| `RELEASE_READY_TIMEOUT` | `60.0` | Maximum duration in seconds to wait until the Deployments of a Helm release are ready before reconfiguring it (Object Fusion, Cooperative Trajectory Planner) |

For example, in the container spec of the Deployment of an operator:

```yaml
containers:
  - name: object-fusion-operator
    image: ghcr.io/ika-rwth-aachen/application_manager/custom-operator/object-fusion:latest
    env:
      - name: CONFIGMAP_APPLICATION_REGISTRY_INTERFACE
        value: application-registry-interface
```

A complete deployment of an operator (service account, RBAC, and Deployment) is part of the [demo](#demo).

## Helm Charts

An operator installs each ITS service with the chart given for its type in `spec.charts` of the custom resource, e.g., `TYPE_OBJECT_FUSION: {chart: oci://…/object-fusion, chartVersion: "1.4.0"}`. The Application Manager resolves these charts with its [application registry interface](../doc/IMPLEMENTATION.md#application-registry-interface): the chart and version of the entry of the type, otherwise the default chart of the ITS service. The Object Fusion and the Cooperative Trajectory Planner have no public default chart, so their charts must be given in the registry interface of the Application Manager. For a custom resource without chart of a type (e.g., created by hand), the operator uses the entry of its own application registry interface; without one, the reconciliation fails until the custom resource gives the chart.

Each chart is pulled once and cached in memory, by reference and version:

- At startup, the operator pulls the charts that its application registry interface specifies (entries with `chart`); a chart that cannot be pulled stops the startup. With the ConfigMap (application registry interface) of the Application Manager, the reconciliations find their charts in the cache.
- Any other chart is pulled at the first reconciliation that needs it, which delays this reconciliation (structured log line `op_chart_fetch`), e.g., without ConfigMap, with another chart or version in the custom resource, or for an entry with only `chart_version` (the operator does not know the default charts). If the pull fails, kopf retries the reconciliation.
- A chart without version stays in the release that was the latest at its pull, until the operator restarts.
- Withdrawing requests and deleting a custom resource need no chart.

## Demo

The [demo](../demo/) of the Application Manager can also run the MQTT Connection operator. The operator realizes an [example custom resource `MqttConnection`](../demo/mqtt_connection.yml), as the Application Manager creates it for a shared connection: from `cloud` to `vehicle_00`, requested by `vehicle_00` in the deployment requests `planning` and `perception`, each with the topic it needs. Instead of the Application Manager, `kubectl` adds and withdraws the requests. [`operators.yml`](../demo/operators.yml) contains an example deployment of an operator; the other operators are deployed the same way, each with its own image and Custom Resource Definition.

1. Create the cluster and deploy the demo as in the first step of the [Quick Start](../README.md#-quick-start): the operator uses its secret and its MQTT broker. Then create the Custom Resource Definition, deploy the operator, and follow its log.
    ```bash
    kubectl apply -f custom-operators/mqtt-connection/custom-resource-definition/mqtt_connection_crd.yml
    kubectl apply -f demo/operators.yml
    kubectl logs -f deployment/mqtt-connection-operator
    ```
1. In a second terminal, create the custom resource with both requests. The operator pulls the chart of the custom resource (the demo configures no application registry interface) and installs the MQTT client on `cloud` and the one on `vehicle_00` as Helm releases; both bridge the topics of both requests.
    ```bash
    kubectl apply -f demo/mqtt_connection.yml
    kubectl get mqttconnections
    kubectl get mqttconnection mqtt-connection-cloud-vehicle-00 -o jsonpath='{.status}'
    kubectl get pods -o wide
    ```
1. Withdraw the request of `planning` with a JSON merge patch, as the Application Manager does on shutdown. The operator upgrades the clients, which restart and only bridge the topic of `perception` now.
    ```bash
    kubectl patch mqttconnection mqtt-connection-cloud-vehicle-00 --type merge \
      -p '{"spec": {"requests": {"vehicle_00@planning": null}}}'
    kubectl get mqttconnection mqtt-connection-cloud-vehicle-00 -o jsonpath='{.status}'
    kubectl get pods -o wide
    ```
1. Withdraw the last request. The operator uninstalls the clients, but keeps the custom resource (phase `Idle`), so that requests can be added again.
    ```bash
    kubectl patch mqttconnection mqtt-connection-cloud-vehicle-00 --type merge \
      -p '{"spec": {"requests": {"vehicle_00@perception": null}}}'
    kubectl get mqttconnections
    kubectl get pods -o wide
    ```
1. Delete the cluster.
    ```bash
    k3d cluster delete application-manager-demo
    ```

## Tests

```bash
# application_manager/custom-operators$
pip install -r common-utils/requirements.txt pytest
pytest common-utils/tests
```
