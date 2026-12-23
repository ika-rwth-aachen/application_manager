# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

from dataclasses import dataclass, field
from typing import Optional

from pyhelm3 import Chart


@dataclass(slots=True)
class HelmRelease:
    """Helm release to be installed (or upgraded) by the Helm API

    Attributes:
        chart_ref (str): Helm chart reference ('oci://<registry>/<path>/<chart>' or local path)
        chart_version (str, optional): Chart version (None for the latest release)
        config_dict (dict): Helm values of the release
        namespace (str): Kubernetes namespace of the release
        release_name (str): Name of the release
        chart (Chart, optional): Chart fetched for the chart reference and version, set by the Helm API before the
            installation (None if not fetched yet or if it could not be fetched)
    """

    chart_ref: str
    chart_version: Optional[str]
    config_dict: dict
    namespace: str
    release_name: str
    chart: Optional[Chart] = None


@dataclass(slots=True)
class CustomResourceDeployment:
    """Custom Resource to be updated (patched) or created by the Kubernetes API

    Attributes:
        group (str): API group of the Custom Resource
        version (str): API version of the Custom Resource
        namespace (str): Kubernetes namespace of the Custom Resource
        plural (str): Plural name of the kind of the Custom Resource
        name (str): Name of the Custom Resource
        body (dict): Body of the Custom Resource, used as patch of an existing Custom Resource or to create it
        create_if_missing (bool): Whether to create the Custom Resource if it does not exist yet (otherwise, the update
            is skipped). Defaults to True.
    """

    group: str
    version: str
    namespace: str
    plural: str
    name: str
    body: dict
    create_if_missing: bool = True


@dataclass(slots=True)
class PodCommandExecutionManifest:
    """Command to be executed in a pod by the Kubernetes API

    Attributes:
        pod_name (str): Name of the pod
        namespace (str): Kubernetes namespace of the pod
        command (list[str]): Command to be executed in the pod, as list of its arguments
    """

    pod_name: str
    namespace: str
    command: list[str] = field(default_factory=list)
