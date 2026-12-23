# application_manager

<p align="center">
  <a href="https://www.ros.org"><img src="https://img.shields.io/badge/ROS 2-jazzy-22314e"/></a>
  <a href="https://github.com/ika-rwth-aachen/application_manager/releases/latest"><img src="https://img.shields.io/github/v/release/ika-rwth-aachen/application_manager"/></a>
  <a href="https://github.com/ika-rwth-aachen/application_manager/blob/main/LICENSE"><img src="https://img.shields.io/github/license/ika-rwth-aachen/application_manager"/></a>
  <br>
  <a href="https://github.com/ika-rwth-aachen/application_manager/actions/workflows/docker-ros.yml"><img src="https://github.com/ika-rwth-aachen/application_manager/actions/workflows/docker-ros.yml/badge.svg"/></a>
  <a href="https://github.com/ika-rwth-aachen/application_manager/actions/workflows/compose-oci.yml"><img src="https://github.com/ika-rwth-aachen/application_manager/actions/workflows/compose-oci.yml/badge.svg"/></a>
  <a href="https://github.com/ika-rwth-aachen/application_manager/actions/workflows/helm-oci.yml"><img src="https://github.com/ika-rwth-aachen/application_manager/actions/workflows/helm-oci.yml/badge.svg"/></a>
  <a href="https://ika-rwth-aachen.github.io/application_manager"><img src="https://github.com/ika-rwth-aachen/application_manager/actions/workflows/docs.yml/badge.svg"/></a>
  <a href="https://github.com/ika-rwth-aachen/application_manager/actions/workflows/consistency.yml"><img src="https://github.com/ika-rwth-aachen/application_manager/actions/workflows/consistency.yml/badge.svg"/></a>
</p>

**ROS 2 action server that decomposes the applications in deployment requests into ITS services and connections and realizes them on Kubernetes**

The *Application Manager* is a ROS 2 node which turns deployment requests into workloads in a Kubernetes cluster, e.g., the cluster of a Cooperative Intelligent Transport System (C-ITS). A deployment request (ROS 2 action [`DeploymentRequest`](https://github.com/ika-rwth-aachen/application_manager_interfaces/blob/main/application_manager_interfaces/action/DeploymentRequest.action)) describes the applications currently demanded by requesters such as connected vehicles, without any knowledge of the state of the cluster. It is typically sent by the [event detector](https://github.com/ika-rwth-aachen/event_detector) with its [operator plugin](https://github.com/ika-rwth-aachen/event_detector_operator). The Application Manager decomposes each application into containerized *ITS services* and *connections* between nodes of the cluster, decides on their placement and configuration, and deploys them with the Helm charts of the ITS services, which it pulls from OCI registries (e.g., GitHub or GitLab).

ITS services shared by several requesters, e.g., the object fusion at an intersection approached by several vehicles, are handed over to the [custom operators](custom-operators/) as Kubernetes custom resources, which keep them running as long as at least one requester needs them.

The applications, ITS services, and their parameters are documented in the [package README](application_manager/README.md). For how a deployment request is processed, who owns the lifecycle of the deployed workloads, and how to add a new application, see [doc/IMPLEMENTATION.md](doc/IMPLEMENTATION.md).

<p align="center">
  <strong>🚀 <a href="#-quick-start">Quick Start</a></strong> • <strong>💻 <a href="#-development">Development</a></strong> • <strong>📝 <a href="#-documentation">Documentation</a></strong>
</p>

> [!IMPORTANT]  
> This repository is open-sourced and maintained by the [**Institute for Automotive Engineering (ika) at RWTH Aachen University**](https://www.ika.rwth-aachen.de/).  
> **Advanced C-ITS Use Cases** are one of many research topics within our [*Vehicle Intelligence & Automated Driving*](https://www.ika.rwth-aachen.de/en/competences/fields-of-research/vehicle-intelligence-automated-driving.html) domain.  
> If you would like to learn more about how we can support your advanced driver assistance and automated driving efforts, feel free to reach out to us!  
> :email: ***opensource@ika.rwth-aachen.de***

<p align="center">
  <img src="https://github.com/ika-rwth-aachen/application_manager/raw/main/doc/assets/application_management.png" alt="Architecture of the application management framework" width="100%">
</p>

## 🚀 Quick Start

The [demo](demo/demo.yml) runs the Application Manager in a local Kubernetes cluster with the nodes `cloud`, `vehicle_00`, and `vehicle_01`. On request, it deploys the *Pose Point Cloud DB Recording* application: an [event detector with database recording plugin](https://github.com/ika-rwth-aachen/event_detector_db_recording/) on `cloud` and one MQTT connection per vehicle, i.e., an MQTT client on the vehicle node and one on `cloud`. It requires [Docker](https://docs.docker.com/engine/install/), [k3d](https://k3d.io), [kubectl](https://kubernetes.io/docs/tasks/tools/) and an amd64 Linux machine.

1. Create the [local Kubernetes cluster](demo/k3d.yml) with the nodes labeled by `node_id` (k3d also switches kubectl to it) and deploy the demo from the repository root: the Application Manager with its parameters, an MQTT broker, and a MongoDB. The first start pulls the container images.
    ```bash
    k3d cluster create --config demo/k3d.yml
    kubectl get nodes -L node_id
    kubectl apply -f demo/demo.yml
    ```
1. Follow the log of the Application Manager until it is ready to receive deployment requests.
    ```bash
    kubectl logs -f deployment/application-manager
    ```
1. In a second terminal, send the deployment request with the example action client of the [application_manager_examples](application_manager_examples/README.md) package, which is included in the image of the Application Manager. Observe the Helm releases installed by the Application Manager and the nodes their pods run on.
    ```bash
    kubectl exec deployment/application-manager -- /entrypoint.sh \
      ros2 run application_manager_examples deploy_pose_point_cloud_db_recording
    kubectl exec deployment/application-manager -- helm list
    kubectl get pods -o wide
    ```
1. Send the shutdown request and observe how the Application Manager uninstalls the Helm releases again.
    ```bash
    kubectl exec deployment/application-manager -- /entrypoint.sh \
      ros2 run application_manager_examples shutdown_pose_point_cloud_db_recording
    kubectl get pods -o wide
    ```
1. Delete the cluster.
    ```bash
    k3d cluster delete application-manager-demo
    ```

To deploy other applications, adapt the parameters of the Application Manager in the demo (see [package README](application_manager/README.md) for all parameters and the example parameter files). Shared applications additionally need the Custom Resource Definitions and the [custom operators](custom-operators/README.md#usage) in the cluster. The [demo of the MQTT Connection operator](custom-operators/README.md#demo) runs one of them in the same cluster.

> [!TIP]
> Check out the [use cases of RobotKube](https://github.com/ika-rwth-aachen/robotkube#use-cases) to see the Application Manager, the custom operators, and the event detector with operator plugin orchestrate applications with simulated vehicles and sensor data in a local Kubernetes cluster.

## 💻 Development

### Set up Development Environment

1. Clone the repository.
    ```bash
    git clone https://github.com/ika-rwth-aachen/application_manager.git
    ```
1. Initialize the [`.openads-dev-environment`](https://github.com/openads-project/openads-dev-environment) submodule containing development environment configuration.
    ```bash
    cd application_manager
    git submodule update --init --recursive
    ```
1. Open the repository in [Visual Studio Code](https://code.visualstudio.com).
    ```bash
    code .
    ```
1. Install the recommended VS Code extensions.
    > *Ctrl+Shift+P / Extensions: Show Recommended Extensions / Install Workspace Recommended Extensions (Cloud Download Icon)*
1. Reopen the repository in a [Dev Container](https://code.visualstudio.com/docs/devcontainers/containers).
    > *Ctrl+Shift+P / Dev Containers: Rebuild and Reopen in Container*

### Build

> *Ctrl+Shift+B*

```bash
colcon build
```

### Run Tests

> *Ctrl+Shift+P / Tasks: Run Test Task*

```bash
colcon build --cmake-args -DCMAKE_EXPORT_COMPILE_COMMANDS=1
colcon test
colcon test-result --verbose
```


## 📝 Documentation

Package and node interfaces are documented in the respective package READMEs listed below. Implementation details are found in the [Source Code Documentation](https://ika-rwth-aachen.github.io/application_manager).

| Package | Description |
| --- | --- |
| [application_manager](application_manager/README.md) | ROS 2 action server that decomposes the applications in deployment requests into ITS services and connections and realizes them on Kubernetes |
| [application_manager_examples](application_manager_examples/README.md) | Action clients sending example deployment and shutdown requests of the applications to the Application Manager |

## ⚖️ Licensing

The source code in this repository is licensed under Apache-2.0, see [LICENSE](LICENSE). Container images provided by this repository may contain third-party software shipped with their own license terms.

## 🙏 Acknowledgements

### Research Articles

The Application Manager is part of the demand-driven orchestration approach for C-ITS described in the following research articles. If you use the Application Manager in your research, we would appreciate a citation of the article *Application Management in C-ITS*.

> **Application Management in C-ITS: Orchestrating Demand-Driven Deployments and Reconfigurations**  
> *([IEEE Xplore](https://ieeexplore.ieee.org/document/11423445), [arXiv](https://arxiv.org/abs/2509.18793))*  
>
> Lukas Zanger, Bastian Lampe, Lennart Reiher, Lutz Eckstein  
> 2025 IEEE 28th International Conference on Intelligent Transportation Systems (ITSC)

<details>
<summary>BibTeX</summary>

```bibtex
@INPROCEEDINGS{Zanger2025ApplicationManagementinCITS,
  author={Zanger, Lukas and Lampe, Bastian and Reiher, Lennart and Eckstein, Lutz},
  booktitle={2025 IEEE 28th International Conference on Intelligent Transportation Systems (ITSC)},
  title={Application Management in C-ITS: Orchestrating Demand-Driven Deployments and Reconfigurations},
  year={2025},
  pages={241-247},
  doi={10.1109/ITSC60802.2025.11423445}}
```
</details>

> **RobotKube: Orchestrating Large-Scale Cooperative Multi-Robot Systems with Kubernetes and ROS**  
> *([IEEE Xplore](https://ieeexplore.ieee.org/document/10422370), [GitHub](https://github.com/ika-rwth-aachen/robotkube))*  
>
> Bastian Lampe, Lennart Reiher, Lukas Zanger, Timo Woopen, Raphael van Kempen, Lutz Eckstein  
> 2023 IEEE 26th International Conference on Intelligent Transportation Systems (ITSC)

> **Cloud-Native Operation of Roadside Infrastructure Enabling Demand-Driven Collective Perception via V2X**  
> *([arXiv](https://arxiv.org/abs/2605.21145))*  
>
> Lukas Zanger, Fabian Thomsen, Guido Linden, Jean-Pierre Busch, Lennart Reiher, Lutz Eckstein  
> 2026 IEEE 29th International Conference on Intelligent Transportation Systems (ITSC)

### Funding

Development and maintenance of this repository are supported by the following projects. We acknowledge the funding of the respective institutions.

| Project | Funding Institution | Grant Number |
| --- | --- | --- |
| [autotech.agil](https://www.autotechagil.de/) | 🇩🇪 Federal Ministry for Research, Technology and Space (BMFTR) | 01IS22088A |
| [iEXODDUS](https://iexoddus-project.eu/) | 🇪🇺 European Union | 101146091 |

<p>
  <img src="https://www.drought.uni-freiburg.de/stressres/images/bmftr-logo/image" height=70>
  <img src="https://ec.europa.eu/regional_policy/images/information-sources/logo-download-center/eu_funded_en.jpg" height=70>
</p>

<sub><sup>Funded by the European Union. Views and opinions expressed are however those of the author(s) only and do not necessarily reflect those of the European Union or the European Climate, Infrastructure and Environment Executive Agency (CINEA). Neither the European Union nor CINEA can be held responsible for them.</sup></sub>
