#!/usr/bin/env python3

# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

"""Shared logic of the kopf operators which deploy Helm releases on behalf of requesters.

The spec of the Custom Resources declares the complete desired state:
  - 'requests': requests by request key '<requester ID>@<DeploymentRequest ID>', each with the ID of its requester
    ('requesterId', e.g., an approaching vehicle). A requester can request the same Custom Resource via several
    DeploymentRequests (e.g., via several applications). Requests are added or withdrawn by means of a JSON merge patch
    on 'spec.requests' (null withdraws a request).
  - operator-specific keys (e.g., 'location', 'locationInputs')
  - 'charts': chart reference ('chart') and version ('chartVersion') by application type of the ITS services, as
    resolved by the application manager with its application registry interface (see 'get_chart_and_version')
  - Helm values of the ITS services (e.g., Object Fusion and K8s ConfigMap Watcher): each ITS service is deployed
    as a separate Helm release of its chart. Its Helm values are given under its key in the spec (see
    'HelmReleaseDefinition'). The charts are based on the OpenADS base chart 'openadservice' (values below
    'openadservice'); the operators change only the ROS parameter file ('openadservice.rosParamFileData', see
    'update_ros_parameters') and, for ITS services which read it only at startup, its checksum in the pod template
    (see 'set_ros_parameters_checksum').

The charts are pulled once and cached: the charts of the application registry interface of the operator (if
configured) at startup, all other charts on first use (see 'initialize_operator' and 'fetch_charts').

The operators are stateless: on every change of the spec, they reconcile the Helm releases with the spec. If no
request is left, the Helm releases are uninstalled, but the Custom Resource is kept, so that requests can be added
again at any time. The observed state is reported in the status of the Custom Resource (status subresource).

ITS services whose ROS configuration (ConfigMap) changes while they run (e.g., Object Fusion: input topics of the
requests) are only reconfigured while their Deployments are ready (see 'HelmReleaseDefinition.wait_until_ready').
kopf handles one event of a Custom Resource at a time, so changes of the spec that arrive while waiting are
reconciled afterwards, together, with the latest spec.

For the evaluation, the reconciliation logs structured '[EVAL]' lines (see 'log_eval'): 'op_reconcile_start' and
'op_reconcile_end' per handler run, 'op_chart_fetch' per chart not in the chart cache yet, 'op_helm_release' per Helm
installation, upgrade, or uninstallation, and 'op_release_ready' per wait for a Helm release. Their key 'generation'
(the reconciled generation of the Custom Resource) relates them to the line 'am_cr_deployed' of the application
manager.
"""

import asyncio
import base64
import copy
import hashlib
import json
import logging
import os
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Optional

import kopf
import yaml
from helm_api import ChartKey, HelmAPI, OCI_CHART_PREFIX
from kubernetes_asyncio import client, config
from kubernetes_asyncio.client.exceptions import ApiException
from pyhelm3 import Chart

PHASE_RUNNING = "Running"
PHASE_IDLE = "Idle"

# Status fields which are set for all Custom Resources
STATUS_FIELDS_BASE = ("phase", "requesters", "releases", "observedGeneration")

# Maximum length of a Helm release name
HELM_RELEASE_NAME_MAX_LENGTH = 53

# Keys of an entry of 'helm_charts' in the application registry interface
HELM_CHART_ENTRY_KEYS = {"type", "chart", "chart_version"}

# '{{' escaped for a Helm value which the chart renders as template (see 'escape_helm_template')
HELM_TEMPLATE_ESCAPED_BRACES = '{{ "{{" }}'

# Pod template annotation with the checksum of the ROS parameter file (see 'set_ros_parameters_checksum')
ROS_PARAMETERS_CHECKSUM_ANNOTATION = "ika.rwth-aachen.de/ros-parameters-checksum"

# Maximum time in seconds to wait until the Deployments of a Helm release are ready (see
# 'HelmReleaseDefinition.wait_until_ready'); can be set with the environment variable 'RELEASE_READY_TIMEOUT'
DEFAULT_RELEASE_READY_TIMEOUT = 60.0
# Interval in seconds to poll the status of the Deployments while waiting
RELEASE_READY_POLL_INTERVAL = 0.2

# Cluster configuration file used by kubectl if the environment variable KUBECONFIG is not set
DEFAULT_KUBECONFIG = os.path.join("~", ".kube", "config")
# Default name of the secret with the registry credentials (environment variable 'SECRET_CREDENTIALS_APP_REGISTRY')
DEFAULT_SECRET_CREDENTIALS_APP_REGISTRY = "registry-credentials"
# File with the namespace of the pod, mounted into every pod with the token of its service account
SERVICE_ACCOUNT_NAMESPACE_FILE = "/var/run/secrets/kubernetes.io/serviceaccount/namespace"

# Structured log lines for the evaluation
EVAL_LOGGER = logging.getLogger("eval")
EVAL_PREFIX = "[EVAL]"


def log_eval(event: str, **fields: Any) -> None:
    """Logs a structured log line for the evaluation: '[EVAL]' followed by one JSON object on the same line.

    Args:
        event (str): Name of the event, e.g., 'op_reconcile_start'
        **fields (Any): Further keys of the JSON object. 'wall_time_ns' defaults to the current system time.
    """
    record = {"event": event, **fields}
    record.setdefault("wall_time_ns", time.time_ns())
    EVAL_LOGGER.info(f"{EVAL_PREFIX} {json.dumps(record, default=str)}")


def _duration_s(start_wall_time_ns: int, end_wall_time_ns: int) -> float:
    """Returns the duration between two times in ns as seconds (rounded to µs)."""
    return round((end_wall_time_ns - start_wall_time_ns) * 1e-9, 6)


@dataclass(frozen=True)
class HelmReleaseDefinition:
    """Definition of a Helm release of a Custom Resource

    Defines how the Helm release of one of its ITS services is derived from the Custom Resource (Helm values, chart,
    and release name).

    Attributes:
        spec_key (str): Key of the Helm values in the spec of the Custom Resource
        app_type (str): Application type, which selects the chart and its version (see 'get_chart_and_version')
        release_suffix (str): Suffix appended to the name of the Custom Resource to form the Helm release name
        wait_until_ready (bool): Wait (bounded by the release ready timeout) until the Deployments of the release are
            ready after installing and before upgrading it. Needed if the ConfigMap changes at runtime: it is mounted
            via 'subPath', so changing it while the container is created makes the container start fail.
    """

    spec_key: str
    app_type: str
    release_suffix: str = ""
    wait_until_ready: bool = False


@dataclass(frozen=True)
class OperatorConfig:
    """Configuration of an operator (see 'load_operator_config')

    Attributes:
        secret_credentials_app_registry (str): Name of the secret (type kubernetes.io/dockerconfigjson) with the
            credentials of the registries of the Helm charts and container images
        configmap_application_registry_interface (str, optional): Name of the ConfigMap with the application registry
            interface, whose charts are pulled at startup and used for Custom Resources without chart. If None, the
            charts are only taken from the Custom Resources.
        namespace (str): Namespace of the secret and the ConfigMap
        release_ready_timeout (float): Maximum time in seconds to wait until the Deployments of a Helm release are ready
    """

    secret_credentials_app_registry: str
    configmap_application_registry_interface: Optional[str]
    namespace: str
    release_ready_timeout: float


def load_operator_config(
    environ: Mapping[str, str] = os.environ,
    service_account_namespace_file: str = SERVICE_ACCOUNT_NAMESPACE_FILE,
) -> OperatorConfig:
    """Loads the configuration of an operator from environment variables; empty variables count as unset

    - SECRET_CREDENTIALS_APP_REGISTRY: name of the secret with the registry credentials (default
      'registry-credentials')
    - CONFIGMAP_APPLICATION_REGISTRY_INTERFACE: name of the ConfigMap with the application registry interface
      (default: none, i.e., the charts are only taken from the Custom Resources)
    - NAMESPACE: namespace of the secret and the ConfigMap (default: namespace of the pod of the operator, 'default'
      outside a pod)
    - RELEASE_READY_TIMEOUT: maximum time in seconds to wait until the Deployments of a Helm release are ready
      (default 60.0)

    Args:
        environ (Mapping[str, str], optional): Environment variables. Defaults to the environment of the process.
        service_account_namespace_file (str, optional): File with the namespace of the pod of the operator
    Returns:
        OperatorConfig: Configuration of the operator
    Raises:
        kopf.PermanentError: If RELEASE_READY_TIMEOUT is not a non-negative number
    """

    def get(name: str) -> Optional[str]:
        return environ.get(name, "").strip() or None

    namespace = get("NAMESPACE")
    if namespace is None:
        try:
            with open(service_account_namespace_file, "r") as namespace_file:
                namespace = namespace_file.read().strip() or None
        except OSError:
            pass

    timeout_value = get("RELEASE_READY_TIMEOUT")
    try:
        release_ready_timeout = float(timeout_value) if timeout_value else DEFAULT_RELEASE_READY_TIMEOUT
        if not release_ready_timeout >= 0:  # negative or NaN
            raise ValueError
    except ValueError:
        raise kopf.PermanentError(
            f"RELEASE_READY_TIMEOUT must be a non-negative number of seconds, got '{timeout_value}'"
        ) from None

    return OperatorConfig(
        secret_credentials_app_registry=get("SECRET_CREDENTIALS_APP_REGISTRY") or DEFAULT_SECRET_CREDENTIALS_APP_REGISTRY,
        configmap_application_registry_interface=get("CONFIGMAP_APPLICATION_REGISTRY_INTERFACE"),
        namespace=namespace or "default",
        release_ready_timeout=release_ready_timeout,
    )


async def load_cluster_config() -> str:
    """Loads the same Kubernetes cluster configuration as the login of kopf, which watches the Custom Resources.

    Order: the in-cluster configuration (service account of the pod, inside a Kubernetes pod), otherwise the file(s) in
    the environment variable KUBECONFIG or ~/.kube/config.

    Returns:
        str: Description of the loaded cluster configuration, e.g. for logging

    Raises:
        config.ConfigException: If no cluster configuration can be loaded.
    """
    try:
        config.load_incluster_config()
        return "in-cluster configuration (service account of the pod)"
    except config.ConfigException:
        pass
    # KUBECONFIG may contain several files (separated as in PATH), which are merged as by kubectl
    kubeconfig = os.environ.get("KUBECONFIG") or os.path.expanduser(DEFAULT_KUBECONFIG)
    source = f"cluster configuration file '{kubeconfig}'"
    try:
        await config.load_kube_config(config_file=kubeconfig)
    except Exception as e:
        raise config.ConfigException(f"Not in a Kubernetes pod, and failed to load the {source}: {e}") from e
    return source


async def initialize_operator(memo: kopf.Memo, release_definitions: Iterable[HelmReleaseDefinition]) -> None:
    """Initializes an operator on startup.

    This function loads the configuration from environment variables (see 'load_operator_config'), sets up the
    Kubernetes client, and initializes the Helm API. It also fetches the Helm charts of the Helm release definitions.

    Args:
        memo (kopf.Memo): A shared memory object for storing data across handlers
        release_definitions (Iterable[HelmReleaseDefinition]): Definitions of the Helm releases of the Custom
            Resources handled by the operator
    """
    operator_config = load_operator_config()
    logging.info(f"Configuration: {operator_config}")

    try:
        cluster_config_source = await load_cluster_config()
    except config.ConfigException as e:
        logging.error(f"Cannot access the Kubernetes cluster: {e}")
        raise
    logging.info(f"Accessing the Kubernetes cluster with the {cluster_config_source}")

    core_v1_api = client.CoreV1Api()
    # Readiness of the Deployments of the Helm releases (see 'wait_until_release_ready')
    memo.apps_v1_api = client.AppsV1Api()
    memo.release_ready_timeout = operator_config.release_ready_timeout
    memo.release_deployment_names = {}
    # Credentials of the OCI registries of the charts (Docker config JSON, used as Helm registry configuration)
    secret_name = operator_config.secret_credentials_app_registry
    secret = await core_v1_api.read_namespaced_secret(name=secret_name, namespace=operator_config.namespace)
    try:
        registry_config = base64.b64decode(secret.data[".dockerconfigjson"]).decode()
        json.loads(registry_config)["auths"]
    except (KeyError, TypeError, ValueError) as e:
        # without the content of the secret in the message
        raise kopf.PermanentError(f"Secret '{secret_name}' contains no valid Docker config JSON ({type(e).__name__})") from None
    # without --kubeconfig: Helm finds the same configuration, unless a pod contains a kubeconfig
    memo.helm_api = HelmAPI(registry_config=registry_config)

    # Read the application registry interface (if configured)
    helm_charts_reference = None
    configmap_name = operator_config.configmap_application_registry_interface
    if configmap_name:
        try:
            helm_charts_configmap = await core_v1_api.read_namespaced_config_map(
                name=configmap_name, namespace=operator_config.namespace
            )
            interface = yaml.safe_load(helm_charts_configmap.data["application_registry_interface.yml"]) or {}
            if not isinstance(interface, Mapping):
                raise kopf.PermanentError(f"The application registry interface in ConfigMap '{configmap_name}' is no mapping")
            helm_charts_reference = interface.get("helm_charts")
        except ApiException as e:
            if e.status == 404:
                logging.error(f"ConfigMap '{configmap_name}' does not exist in namespace {operator_config.namespace}.")
            else:
                logging.error(f"Error occurred while fetching ConfigMap {configmap_name}: {e}")

    # Charts of the application registry interface by application type (Helm releases of the same type share the
    # chart, e.g., source and target MQTT client): pulled now, so that the reconciliation does not wait for the
    # registries, and used for Custom Resources without chart (see 'get_chart_and_version')
    memo.registry_charts = {}
    for app_type in dict.fromkeys(release_definition.app_type for release_definition in release_definitions):
        chart_key = get_registry_chart(app_type, helm_charts_reference)
        if chart_key is not None:
            await memo.helm_api.get_chart(*chart_key)
            memo.registry_charts[app_type] = chart_key
    if not memo.registry_charts:
        logging.info("No charts in the application registry interface: the charts are pulled on first use")


def validate_chart_reference(chart: str) -> None:
    """Checks that a Helm chart reference is an OCI reference without tag or an absolute local path

    The rules are those of the application manager.

    Args:
        chart (str): Helm chart reference
    Raises:
        ValueError: If the chart reference is invalid
    """
    if chart.startswith(OCI_CHART_PREFIX):
        segments = chart[len(OCI_CHART_PREFIX) :].split("/")
        if len(segments) < 2 or not all(segments):
            raise ValueError(f"Invalid OCI chart reference '{chart}': expected 'oci://<registry>/<path>/<chart>'")
        if ":" in segments[-1] or "@" in segments[-1]:
            raise ValueError(f"OCI chart reference '{chart}' contains a tag or digest: give the version separately")
    elif not chart.startswith("/"):
        raise ValueError(f"Chart reference '{chart}' is neither an OCI reference ('oci://...') nor an absolute path")


def _chart_key(chart: str, chart_version: Any, source: str) -> ChartKey:
    """Validates a chart reference and returns it with its version (as string, None for the latest release)

    Args:
        chart (str): Helm chart reference
        chart_version (Any): Chart version (None for the latest release)
        source (str): Where the chart is specified (used in the error message)
    Returns:
        ChartKey: Chart reference and version
    Raises:
        kopf.PermanentError: If the chart reference is invalid
    """
    try:
        validate_chart_reference(chart)
    except ValueError as e:
        raise kopf.PermanentError(f"{source}: {e}") from None
    return chart, str(chart_version) if chart_version is not None else None


def get_registry_chart(app_type: str, helm_charts_reference: Optional[list[dict]]) -> Optional[ChartKey]:
    """Gets chart reference and version of an application type from the application registry interface of the operator

    An entry with only a version specifies no chart: the default chart of the type is known to the application
    manager only, which gives it in the Custom Resources.

    Args:
        app_type (str): Type of the application
        helm_charts_reference (list[dict], optional): Entries 'helm_charts' of the application registry interface
    Returns:
        ChartKey, optional: Chart reference and version (None for the latest release), or None if the application
            registry interface specifies no chart for the type
    Raises:
        kopf.PermanentError: If the entry of the application type is invalid, e.g., uses the former key 'chart_name'
    """
    for entry in helm_charts_reference or []:
        if not isinstance(entry, Mapping) or entry.get("type") != app_type:
            continue
        if "chart_name" in entry:
            raise kopf.PermanentError(
                f"Entry '{app_type}' of 'helm_charts' uses 'chart_name', which is no longer supported: give the chart "
                "reference as 'chart' (e.g., 'oci://<registry>/<path>/<chart>') and its version as 'chart_version'"
            )
        unknown_keys = set(entry) - HELM_CHART_ENTRY_KEYS
        if unknown_keys:
            raise kopf.PermanentError(f"Entry '{app_type}' of 'helm_charts' has unknown keys {sorted(unknown_keys)}")
        if not entry.get("chart"):
            logging.warning(
                f"Entry '{app_type}' of 'helm_charts' has no 'chart': the operator neither pulls it at startup nor uses "
                "it for Custom Resources without chart"
            )
            return None
        return _chart_key(entry["chart"], entry.get("chart_version"), f"Entry '{app_type}' of 'helm_charts'")
    return None


def get_chart_and_version(spec: Mapping, app_type: str, registry_charts: Mapping[str, ChartKey]) -> ChartKey:
    """Gets chart reference and version of an application type for a Custom Resource

    The chart in the spec ('charts.<type>', resolved by the application manager with its application registry
    interface) takes precedence. The chart of the application registry interface of the operator serves Custom
    Resources without chart, e.g., created by hand.

    Args:
        spec (Mapping): The spec of the Custom Resource
        app_type (str): Type of the application
        registry_charts (Mapping[str, ChartKey]): Charts of the application registry interface of the operator by
            application type (see 'get_registry_chart')
    Returns:
        ChartKey: Chart reference and version (None for the latest release)
    Raises:
        kopf.PermanentError: If the chart in the spec is invalid, or if neither the spec nor the application registry
            interface of the operator specifies a chart for the type
    """
    entry = (spec.get("charts") or {}).get(app_type)
    if entry:
        if not entry.get("chart"):
            raise kopf.PermanentError(f"'spec.charts.{app_type}' has no 'chart'")
        return _chart_key(entry["chart"], entry.get("chartVersion"), f"'spec.charts.{app_type}'")
    if app_type in registry_charts:
        return registry_charts[app_type]
    raise kopf.PermanentError(
        f"No chart for '{app_type}': neither in 'spec.charts' of the Custom Resource nor in the application registry "
        "interface of the operator (CONFIGMAP_APPLICATION_REGISTRY_INTERFACE)"
    )


async def fetch_charts(
    memo: kopf.Memo,
    release_definitions: Iterable[HelmReleaseDefinition],
    spec: Mapping,
    logger: logging.Logger,
    log_prefix: str,
    eval_context: dict,
) -> dict[str, Chart]:
    """Fetches the charts of Helm releases of a Custom Resource concurrently (see 'get_chart_and_version')

    A chart in the chart cache (e.g., pulled at startup) is used without fetching. Any other chart is pulled now,
    which delays the reconciliation, and cached for later reconciliations (see 'HelmAPI.get_chart').

    Args:
        memo (kopf.Memo): A shared memory object for storing data across handlers
        release_definitions (Iterable[HelmReleaseDefinition]): Definitions of the Helm releases
        spec (Mapping): The spec of the Custom Resource
        logger (logging.Logger): Logger of the Custom Resource
        log_prefix (str): Prefix of the log messages
        eval_context (dict): Keys of the Custom Resource in the structured log lines for the evaluation
    Returns:
        dict[str, Chart]: Charts by application type
    Raises:
        kopf.PermanentError: If a chart is missing or invalid
        ChartFetchError: If a chart cannot be fetched (kopf retries the handler)
    """
    chart_keys = {
        definition.app_type: get_chart_and_version(spec, definition.app_type, memo.registry_charts)
        for definition in release_definitions
    }

    async def fetch(app_type: str, chart_ref: str, version: Optional[str]) -> Chart:
        if memo.helm_api.has_chart(chart_ref, version):
            return await memo.helm_api.get_chart(chart_ref, version)
        logger.info(f"{log_prefix} Fetching chart '{chart_ref}' (version {version or 'latest'}) of '{app_type}' ...")
        start_wall_time_ns = time.time_ns()
        error = None
        try:
            return await memo.helm_api.get_chart(chart_ref, version)
        except BaseException as e:
            error = f"{type(e).__name__}: {e}"
            raise
        finally:
            end_wall_time_ns = time.time_ns()
            log_eval(
                "op_chart_fetch",
                **eval_context,
                app_type=app_type,
                chart=chart_ref,
                version=version,
                succeeded=error is None,
                **({"error": error} if error else {}),
                start_wall_time_ns=start_wall_time_ns,
                duration_s=_duration_s(start_wall_time_ns, end_wall_time_ns),
                wall_time_ns=end_wall_time_ns,
            )

    app_types = list(chart_keys)
    results = await asyncio.gather(
        *(fetch(app_type, *chart_keys[app_type]) for app_type in app_types),
        return_exceptions=True,
    )
    _raise_first_error(results, app_types, logger, log_prefix, "fetch the chart of")
    return dict(zip(app_types, results))


async def reconcile_helm_releases(
    memo: kopf.Memo,
    release_definitions: Iterable[HelmReleaseDefinition],
    spec: Mapping,
    status: Mapping,
    meta: Mapping,
    name: str,
    namespace: str,
    patch: kopf.Patch,
    logger: logging.Logger,
    log_prefix: str,
    configure_helm_values: Optional[Callable[[Mapping, dict], dict]] = None,
    plural: Optional[str] = None,
) -> None:
    """Reconciles the Helm releases of a Custom Resource (one per ITS service) with its spec.

    If there is at least one request, the Helm releases with Helm values in the spec are installed or upgraded;
    all others are uninstalled. The Custom Resource itself is always kept.
    The Helm releases are processed concurrently. If one fails, the others are completed before the first error is
    raised (kopf retries the handler). See 'HelmReleaseDefinition' for 'wait_until_ready'.

    Args:
        memo (kopf.Memo): A shared memory object for storing data across handlers
        release_definitions (Iterable[HelmReleaseDefinition]): Definitions of the Helm releases of the Custom Resource
        spec (Mapping): The spec of the Custom Resource
        status (Mapping): The status of the Custom Resource
        meta (Mapping): The metadata of the Custom Resource
        name (str): The name of the Custom Resource
        namespace (str): The namespace of the Custom Resource
        patch (kopf.Patch): Patch applied to the Custom Resource after the handler (used to set the status)
        logger (logging.Logger): Logger of the Custom Resource
        log_prefix (str): Prefix of the log messages
        configure_helm_values (Callable[[Mapping, dict], dict], optional): Function which configures the Helm values
            based on the spec (e.g., the input topics of the ROS configuration). It receives the spec and the Helm
            values by 'spec_key' (to be modified in place) and returns additional status fields.
        plural (str, optional): Plural name of the Custom Resource, e.g., 'objectfusions' (used in the structured log
            lines for the evaluation)
    """
    eval_context = {
        "plural": plural,
        "name": name,
        "namespace": namespace,
        "handler": "reconcile",
        "generation": meta.get("generation"),
    }
    start_wall_time_ns = time.time_ns()
    log_eval(
        "op_reconcile_start",
        **eval_context,
        resource_version=meta.get("resourceVersion"),
        observed_generation=status.get("observedGeneration"),
        requesters=get_requesters(spec),
        request_keys=sorted(spec.get("requests") or {}),
        wall_time_ns=start_wall_time_ns,
    )
    try:
        result = await _reconcile_helm_releases(
            memo,
            release_definitions,
            spec,
            status,
            meta,
            name,
            namespace,
            patch,
            logger,
            log_prefix,
            configure_helm_values,
            eval_context,
        )
    except BaseException as e:
        # kopf retries the handler (unless the error is permanent), which logs a new start line
        end_wall_time_ns = time.time_ns()
        log_eval(
            "op_reconcile_end",
            **eval_context,
            succeeded=False,
            error=f"{type(e).__name__}: {e}",
            start_wall_time_ns=start_wall_time_ns,
            duration_s=_duration_s(start_wall_time_ns, end_wall_time_ns),
            wall_time_ns=end_wall_time_ns,
        )
        raise
    end_wall_time_ns = time.time_ns()
    log_eval(
        "op_reconcile_end",
        **eval_context,
        succeeded=True,
        **result,
        start_wall_time_ns=start_wall_time_ns,
        duration_s=_duration_s(start_wall_time_ns, end_wall_time_ns),
        wall_time_ns=end_wall_time_ns,
    )


async def _reconcile_helm_releases(
    memo: kopf.Memo,
    release_definitions: Iterable[HelmReleaseDefinition],
    spec: Mapping,
    status: Mapping,
    meta: Mapping,
    name: str,
    namespace: str,
    patch: kopf.Patch,
    logger: logging.Logger,
    log_prefix: str,
    configure_helm_values: Optional[Callable[[Mapping, dict], dict]],
    eval_context: dict,
) -> dict:
    """Reconciles the Helm releases of a Custom Resource with its spec (see 'reconcile_helm_releases').

    Args:
        memo, release_definitions, spec, status, meta, name, namespace, patch, logger, log_prefix,
        configure_helm_values: See 'reconcile_helm_releases'
        eval_context (dict): Keys of the Custom Resource in the structured log lines for the evaluation
    Returns:
        dict: Observed state set in the status ('phase', 'requesters', 'releases'), for the structured log line
    """
    release_definitions = tuple(release_definitions)
    # Fail permanently (instead of retrying) if the name of the Custom Resource is too long for the Helm releases
    release_names_too_long = [
        release_name
        for release_name in (get_release_name(name, definition) for definition in release_definitions)
        if len(release_name) > HELM_RELEASE_NAME_MAX_LENGTH
    ]
    if release_names_too_long:
        raise kopf.PermanentError(
            f"Helm release names {release_names_too_long} exceed {HELM_RELEASE_NAME_MAX_LENGTH} characters. "
            "Shorten the name of the Custom Resource."
        )

    requesters = get_requesters(spec)
    if not requesters:
        # No request left: uninstall all Helm releases, keep the Custom Resource
        await _uninstall_releases(
            memo,
            release_definitions,
            name,
            namespace,
            status.get("releases"),
            logger,
            log_prefix,
            "No request left.",
            eval_context,
        )
        set_status(patch, status, meta, phase=PHASE_IDLE, requesters=[], releases=[])
        return {"phase": PHASE_IDLE, "requesters": [], "releases": []}

    helm_values = get_helm_values(spec, release_definitions)
    status_fields = configure_helm_values(spec, helm_values) if configure_helm_values else {}

    # Only ITS services with Helm values are deployed (e.g., an MQTT connection without target topics has no target
    # client). Uninstall the Helm releases of the other ITS services.
    release_definitions_to_install = [definition for definition in release_definitions if helm_values.get(definition.spec_key)]
    release_definitions_to_uninstall = [
        definition for definition in release_definitions if definition not in release_definitions_to_install
    ]
    # Charts of the Helm releases to install, before any Helm release changes (a missing chart changes nothing)
    charts = await fetch_charts(memo, release_definitions_to_install, spec, logger, log_prefix, eval_context)
    await _uninstall_releases(
        memo,
        release_definitions_to_uninstall,
        name,
        namespace,
        status.get("releases"),
        logger,
        log_prefix,
        "No Helm values.",
        eval_context,
    )

    # Install or upgrade the Helm releases with Helm values, all at the same time (each Helm command runs as a separate
    # process, so their durations overlap instead of adding up)
    releases_installed = set(status.get("releases") or [])
    releases = [get_release_name(name, definition) for definition in release_definitions_to_install]
    results = await asyncio.gather(
        *(
            _install_or_upgrade_release(
                memo,
                release_definition,
                release_name,
                release_name in releases_installed,
                charts[release_definition.app_type],
                helm_values[release_definition.spec_key],
                namespace,
                requesters,
                logger,
                log_prefix,
                eval_context,
            )
            for release_definition, release_name in zip(release_definitions_to_install, releases)
        ),
        return_exceptions=True,
    )
    _raise_first_error(results, releases, logger, log_prefix, "install or upgrade Helm release")
    releases_to_await = [
        release_name
        for release_definition, release_name in zip(release_definitions_to_install, releases)
        if release_definition.wait_until_ready and release_name not in releases_installed
    ]

    # Wait for the newly installed Helm releases, so that their ROS configuration is not changed before their
    # containers have started. Changes of the spec in the meantime are reconciled by the next run of the handler.
    await asyncio.gather(
        *(
            wait_until_release_ready(memo, release_name, namespace, logger, log_prefix, "after installing it", eval_context)
            for release_name in releases_to_await
        )
    )

    set_status(
        patch,
        status,
        meta,
        phase=PHASE_RUNNING,
        requesters=requesters,
        releases=releases,
        **status_fields,
    )
    return {"phase": PHASE_RUNNING, "requesters": requesters, "releases": releases}


async def _install_or_upgrade_release(
    memo: kopf.Memo,
    release_definition: HelmReleaseDefinition,
    release_name: str,
    is_installed: bool,
    chart: Chart,
    helm_values: dict,
    namespace: str,
    requesters: list[str],
    logger: logging.Logger,
    log_prefix: str,
    eval_context: dict,
) -> None:
    """Installs or upgrades one Helm release of a Custom Resource (see '_reconcile_helm_releases')

    With 'wait_until_ready', it waits until the Helm release is ready before upgrading it (if installed) and caches the
    names of its Deployments afterwards.

    Args:
        memo (kopf.Memo): A shared memory object for storing data across handlers
        release_definition (HelmReleaseDefinition): Definition of the Helm release
        release_name (str): Name of the Helm release
        is_installed (bool): Whether the Helm release is installed according to the status
        chart (Chart): Chart of the Helm release (see 'fetch_charts')
        helm_values (dict): Helm values of the Helm release
        namespace (str): Namespace of the Helm release
        requesters (list[str]): IDs of the requesters (used in the log messages)
        logger (logging.Logger): Logger of the Custom Resource
        log_prefix (str): Prefix of the log messages
        eval_context (dict): Keys of the Custom Resource in the structured log lines for the evaluation
    Raises:
        Exception: If the Helm command fails
    """
    if release_definition.wait_until_ready and is_installed:
        # Usually ready (no waiting); not ready, e.g., while its container restarts after a crash
        await wait_until_release_ready(memo, release_name, namespace, logger, log_prefix, "before upgrading it", eval_context)
    logger.info(f"{log_prefix} Requesters: {requesters}. Installing or upgrading Helm release '{release_name}' ...")
    helm_start_wall_time_ns = time.time_ns()
    try:
        revision = await memo.helm_api.install_or_upgrade_release(
            release_name=release_name,
            chart=chart,
            config=helm_values,
            namespace=namespace,
        )
    except BaseException as e:
        helm_end_wall_time_ns = time.time_ns()
        log_eval(
            "op_helm_release",
            **eval_context,
            release=release_name,
            action="install_or_upgrade",
            revision=None,
            succeeded=False,
            error=f"{type(e).__name__}: {e}",
            start_wall_time_ns=helm_start_wall_time_ns,
            duration_s=_duration_s(helm_start_wall_time_ns, helm_end_wall_time_ns),
            wall_time_ns=helm_end_wall_time_ns,
        )
        raise
    helm_end_wall_time_ns = time.time_ns()
    # Revision 1 is an installation (uninstalled releases keep no history), every later revision an upgrade
    revision_number = getattr(revision, "revision", None)
    log_eval(
        "op_helm_release",
        **eval_context,
        release=release_name,
        action="install" if revision_number == 1 else "upgrade",
        revision=revision_number,
        succeeded=True,
        start_wall_time_ns=helm_start_wall_time_ns,
        duration_s=_duration_s(helm_start_wall_time_ns, helm_end_wall_time_ns),
        wall_time_ns=helm_end_wall_time_ns,
    )
    logger.info(f"{log_prefix} Helm release '{release_name}' installed or upgraded")
    if release_definition.wait_until_ready:
        await cache_release_deployment_names(memo, release_name, namespace, logger, log_prefix, revision)


def _raise_first_error(
    results: list,
    names: list[str],
    logger: logging.Logger,
    log_prefix: str,
    action: str,
) -> None:
    """Raises the first error of operations which ran at the same time, so that kopf retries the handler

    The results are those of 'asyncio.gather' with 'return_exceptions=True', in the order of the names (e.g., of the
    Helm releases). The further errors are logged before. Without errors, nothing happens.

    Args:
        results (list): Results of the operations, one per name (exceptions for failed operations)
        names (list[str]): Names of what the operations ran for (e.g., Helm releases), in the order of the results
        logger (logging.Logger): Logger of the Custom Resource
        log_prefix (str): Prefix of the log messages
        action (str): Operation (used in the log messages), e.g., 'install or upgrade Helm release'
    Raises:
        BaseException: The first error
    """
    errors = [(name, result) for name, result in zip(names, results) if isinstance(result, BaseException)]
    if not errors:
        return
    for name, error in errors[1:]:
        logger.error(f"{log_prefix} Failed to {action} '{name}': {type(error).__name__}: {error}")
    raise errors[0][1]


async def uninstall_helm_releases(
    memo: kopf.Memo,
    release_definitions: Iterable[HelmReleaseDefinition],
    name: str,
    namespace: str,
    logger: logging.Logger,
    log_prefix: str,
    plural: Optional[str] = None,
) -> None:
    """Uninstalls all Helm releases of a deleted Custom Resource.

    Args:
        memo (kopf.Memo): A shared memory object for storing data across handlers
        release_definitions (Iterable[HelmReleaseDefinition]): Definitions of the Helm releases of the Custom Resource
        name (str): The name of the Custom Resource
        namespace (str): The namespace of the Custom Resource (used as namespace of the Helm releases)
        logger (logging.Logger): Logger of the Custom Resource
        log_prefix (str): Prefix of the log messages
        plural (str, optional): Plural name of the Custom Resource, e.g., 'objectfusions' (used in the structured log
            lines for the evaluation)
    """
    eval_context = {"plural": plural, "name": name, "namespace": namespace, "handler": "delete", "generation": None}
    start_wall_time_ns = time.time_ns()
    log_eval("op_reconcile_start", **eval_context, wall_time_ns=start_wall_time_ns)
    await _uninstall_releases(
        memo,
        release_definitions,
        name,
        namespace,
        None,
        logger,
        log_prefix,
        "Custom Resource deleted.",
        eval_context,
    )
    end_wall_time_ns = time.time_ns()
    log_eval(
        "op_reconcile_end",
        **eval_context,
        succeeded=True,
        start_wall_time_ns=start_wall_time_ns,
        duration_s=_duration_s(start_wall_time_ns, end_wall_time_ns),
        wall_time_ns=end_wall_time_ns,
    )


async def _uninstall_releases(
    memo: kopf.Memo,
    release_definitions: Iterable[HelmReleaseDefinition],
    name: str,
    namespace: str,
    releases_installed: Optional[Iterable[str]],
    logger: logging.Logger,
    log_prefix: str,
    reason: str,
    eval_context: Optional[dict] = None,
) -> None:
    """Uninstalls the given Helm releases of a Custom Resource which are installed.

    Args:
        memo (kopf.Memo): A shared memory object for storing data across handlers
        release_definitions (Iterable[HelmReleaseDefinition]): Definitions of the Helm releases to be uninstalled
        name (str): The name of the Custom Resource
        namespace (str): The namespace of the Custom Resource (used as namespace of the Helm releases)
        releases_installed (Iterable[str], optional): Installed Helm releases according to the status. If None (e.g.,
            Custom Resource just created or deleted), all given Helm releases are uninstalled
            (uninstalling a release which does not exist has no effect)
        logger (logging.Logger): Logger of the Custom Resource
        log_prefix (str): Prefix of the log messages
        reason (str): Reason for the uninstallation (used in the log messages)
        eval_context (dict, optional): Keys of the Custom Resource in the structured log lines for the evaluation
    """
    release_names = [get_release_name(name, release_definition) for release_definition in release_definitions]
    if releases_installed is not None:
        releases_installed = set(releases_installed)
        release_names = [release_name for release_name in release_names if release_name in releases_installed]

    async def uninstall(release_name: str) -> None:
        logger.info(f"{log_prefix} {reason} Uninstalling Helm release '{release_name}' ...")
        start_wall_time_ns = time.time_ns()
        succeeded = await memo.helm_api.uninstall_release(release_name=release_name, namespace=namespace)
        end_wall_time_ns = time.time_ns()
        log_eval(
            "op_helm_release",
            **(eval_context or {"name": name, "namespace": namespace}),
            release=release_name,
            action="uninstall",
            revision=None,
            succeeded=succeeded,
            start_wall_time_ns=start_wall_time_ns,
            duration_s=_duration_s(start_wall_time_ns, end_wall_time_ns),
            wall_time_ns=end_wall_time_ns,
        )
        memo.release_deployment_names.pop((namespace, release_name), None)

    # Uninstall all at the same time (see the installation in '_reconcile_helm_releases')
    results = await asyncio.gather(*(uninstall(release_name) for release_name in release_names), return_exceptions=True)
    _raise_first_error(results, release_names, logger, log_prefix, "uninstall Helm release")


async def cache_release_deployment_names(
    memo: kopf.Memo,
    release_name: str,
    namespace: str,
    logger: logging.Logger,
    log_prefix: str,
    revision: Optional[Any] = None,
) -> list[str]:
    """Determines the names of the Deployments of a Helm release and caches them in 'memo.release_deployment_names'.

    The names do not change across upgrades, so the cached names serve until the Helm release is uninstalled.

    Args:
        memo (kopf.Memo): A shared memory object for storing data across handlers
        release_name (str): Name of the Helm release
        namespace (str): Namespace of the Helm release
        logger (logging.Logger): Logger of the Custom Resource
        log_prefix (str): Prefix of the log messages
        revision (pyhelm3.ReleaseRevision, optional): Revision of the Helm release, e.g., the result of an
            installation or upgrade. Defaults to None, i.e., the current revision is read from Helm.
    Returns:
        list[str]: Names of the Deployments (empty if they cannot be determined, i.e., there is nothing to wait for)
    """
    try:
        deployment_names = await memo.helm_api.get_deployment_names(release_name, namespace, revision)
    except Exception as e:
        logger.warning(f"{log_prefix} Cannot determine the Deployments of Helm release '{release_name}': {e}")
        memo.release_deployment_names.pop((namespace, release_name), None)
        return []
    memo.release_deployment_names[(namespace, release_name)] = deployment_names
    return deployment_names


async def wait_until_release_ready(
    memo: kopf.Memo,
    release_name: str,
    namespace: str,
    logger: logging.Logger,
    log_prefix: str,
    reason: str,
    eval_context: Optional[dict] = None,
) -> None:
    """Waits until all Deployments of a Helm release are ready, at most 'memo.release_ready_timeout' seconds

    The readiness is checked with 'is_deployment_ready'. The reconciliation continues in any case: a Helm release which
    does not become ready (e.g., image not pullable, init container waiting, container crashing) must not block
    further changes of its Custom Resource.

    Args:
        memo (kopf.Memo): A shared memory object for storing data across handlers
        release_name (str): Name of the Helm release
        namespace (str): Namespace of the Helm release
        logger (logging.Logger): Logger of the Custom Resource
        log_prefix (str): Prefix of the log messages
        reason (str): When the waiting happens (used in the log messages), e.g., 'after installing it'
        eval_context (dict, optional): Keys of the Custom Resource in the structured log lines for the evaluation
    """
    start_wall_time_ns = time.time_ns()
    deployment_names = memo.release_deployment_names.get((namespace, release_name))
    if deployment_names is None:
        # Not cached, e.g., after a restart of the operator
        deployment_names = await cache_release_deployment_names(memo, release_name, namespace, logger, log_prefix)
    loop = asyncio.get_running_loop()
    start = loop.time()
    pending = list(deployment_names)
    waiting = False
    api_error_logged = False

    def log_eval_ready(ready: bool) -> None:
        end_wall_time_ns = time.time_ns()
        log_eval(
            "op_release_ready",
            **(eval_context or {"name": None, "namespace": namespace}),
            release=release_name,
            reason=reason,
            ready=ready,
            deployments=list(deployment_names),
            not_ready_deployments=list(pending),
            start_wall_time_ns=start_wall_time_ns,
            waited_s=_duration_s(start_wall_time_ns, end_wall_time_ns),
            wall_time_ns=end_wall_time_ns,
        )

    while True:
        not_ready = []
        for deployment_name in pending:
            try:
                deployment = await memo.apps_v1_api.read_namespaced_deployment(deployment_name, namespace)
            except ApiException as e:
                if e.status == 404:
                    continue  # Deployment gone (e.g., deleted by hand): nothing to wait for
                if not api_error_logged:
                    logger.warning(f"{log_prefix} Cannot read Deployment '{deployment_name}': {e.status} {e.reason}")
                    api_error_logged = True
                not_ready.append(deployment_name)
                continue
            if not is_deployment_ready(deployment):
                not_ready.append(deployment_name)
        pending = not_ready
        elapsed = loop.time() - start
        if not pending:
            break
        if elapsed >= memo.release_ready_timeout:
            logger.warning(
                f"{log_prefix} Helm release '{release_name}' is not ready {elapsed:.1f} s {reason} (Deployments "
                f"{pending}). Continuing anyway."
            )
            log_eval_ready(ready=False)
            return
        if not waiting:
            logger.info(f"{log_prefix} Waiting for Helm release '{release_name}' to become ready {reason} ...")
            waiting = True
        await asyncio.sleep(RELEASE_READY_POLL_INTERVAL)
    log_eval_ready(ready=True)
    if waiting:
        logger.info(f"{log_prefix} Helm release '{release_name}' ready {elapsed:.1f} s {reason}")


def is_deployment_ready(deployment: client.V1Deployment) -> bool:
    """Checks whether a Deployment is ready

    A Deployment is ready if the Deployment controller has observed its current spec and all replicas run the current
    pod template and are ready (as 'kubectl rollout status', but with ready instead of available replicas). Without
    readiness probes, a pod is ready as soon as all its containers are running, i.e., after their volumes (including
    'subPath' mounts) have been mounted.

    Args:
        deployment (client.V1Deployment): The Deployment
    Returns:
        bool: True if the Deployment is ready
    """
    replicas = deployment.spec.replicas if deployment.spec.replicas is not None else 1
    status = deployment.status
    if status is None or (status.observed_generation or 0) < (deployment.metadata.generation or 0):
        return False
    updated_replicas = status.updated_replicas or 0
    return (
        updated_replicas >= replicas
        and (status.replicas or 0) <= updated_replicas  # no replicas of an old pod template left
        and (status.ready_replicas or 0) >= replicas
    )


def get_release_name(name: str, release_definition: HelmReleaseDefinition) -> str:
    """Returns the name of a Helm release of a Custom Resource: the name of the Custom Resource with the release suffix

    Args:
        name (str): The name of the Custom Resource
        release_definition (HelmReleaseDefinition): Definition of the Helm release
    Returns:
        str: Helm release name
    """
    return f"{name}{release_definition.release_suffix}"


def get_requester_id(request_key: str, request: Optional[Mapping]) -> str:
    """Returns the ID of the requester of a request.

    Args:
        request_key (str): Key of the request in 'spec.requests'
        request (Mapping, optional): The request
    Returns:
        str: ID of the requester ('requesterId' of the request, or the request key for requests without it)
    """
    return (request or {}).get("requesterId") or request_key


def get_requesters(spec: Mapping) -> list[str]:
    """Returns the IDs of the requesters with at least one request in the spec

    The IDs are without duplicates and sorted for a deterministic order.

    Args:
        spec (Mapping): The spec of the Custom Resource
    Returns:
        list[str]: Sorted IDs of the requesters
    """
    requests = spec.get("requests") or {}
    return sorted({get_requester_id(request_key, request) for request_key, request in requests.items()})


def get_helm_values(spec: Mapping, release_definitions: Iterable[HelmReleaseDefinition]) -> dict:
    """Returns a copy of the Helm values of all Helm releases in the spec by 'spec_key'.

    Args:
        spec (Mapping): The spec of the Custom Resource
        release_definitions (Iterable[HelmReleaseDefinition]): Definitions of the Helm releases of the Custom Resource
    Returns:
        dict: Helm values by 'spec_key' (empty if the spec contains no Helm values for a Helm release)
    """
    return {definition.spec_key: copy.deepcopy(dict(spec.get(definition.spec_key) or {})) for definition in release_definitions}


def merge_topics(*topic_lists: Optional[Iterable[str]]) -> list[str]:
    """Merges lists of topics without duplicates, keeping the order of their first occurrence.

    Args:
        *topic_lists (Iterable[str], optional): Lists of topics
    Returns:
        list[str]: Merged topics
    """
    return list(dict.fromkeys(topic for topics in topic_lists for topic in (topics or [])))


def escape_helm_template(text: str) -> str:
    """Escapes a text for a Helm value the chart renders as template (via 'tpl'), e.g., 'rosParamFileData'

    The escaping keeps '{{' in the text literally, as in the application manager.

    Args:
        text (str): Text to escape
    Returns:
        str: Text which the chart renders as the given text
    """
    return text.replace("{{", HELM_TEMPLATE_ESCAPED_BRACES)


def unescape_helm_template(text: str) -> str:
    """Reverts 'escape_helm_template'.

    Args:
        text (str): Escaped text
    Returns:
        str: Text as the chart renders it
    """
    return text.replace(HELM_TEMPLATE_ESCAPED_BRACES, "{{")


def update_ros_parameters(service_values: Optional[dict], ros_parameters: Mapping[str, Any]) -> None:
    """Updates the ROS parameters in the ROS parameter file of an ITS service

    The ROS parameter file is the Helm value 'openadservice.rosParamFileData', rendered as template by the chart (see
    'escape_helm_template'). The given parameters are merged recursively into the 'ros__parameters' of the single ROS
    node entry: nested dictionaries are merged, all other values (e.g., lists) are replaced.

    Args:
        service_values (dict, optional): Helm values of the ITS service (modified in place). They must contain the
            ROS parameter file: the operator does not create it, so that an ITS service without Helm values in the
            spec is not installed with the defaults of its chart.
        ros_parameters (Mapping[str, Any]): ROS parameters to be set
    Raises:
        kopf.PermanentError: If the ROS parameter file is missing or cannot be interpreted
    """
    openadservice_values = (service_values or {}).get("openadservice")
    ros_parameter_file = openadservice_values.get("rosParamFileData") if isinstance(openadservice_values, dict) else None
    if not ros_parameter_file:
        raise kopf.PermanentError("Cannot find 'openadservice.rosParamFileData' in the Helm values of the ITS service")
    try:
        ros_config = yaml.safe_load(unescape_helm_template(ros_parameter_file))
    except yaml.YAMLError as e:
        raise kopf.PermanentError(f"Cannot parse 'openadservice.rosParamFileData': {e}")
    if not isinstance(ros_config, dict) or len(ros_config) != 1:
        raise kopf.PermanentError("'openadservice.rosParamFileData' must contain exactly one ROS node entry")
    ros_node_config = next(iter(ros_config.values()))
    if not isinstance(ros_node_config, dict) or not isinstance(ros_node_config.get("ros__parameters"), dict):
        raise kopf.PermanentError("'openadservice.rosParamFileData' must contain the key 'ros__parameters'")
    _merge_recursively(ros_node_config["ros__parameters"], ros_parameters)
    openadservice_values["rosParamFileData"] = escape_helm_template(
        yaml.safe_dump(ros_config, default_flow_style=False, sort_keys=False)
    )


def set_ros_parameters_checksum(service_values: dict) -> None:
    """Sets the checksum of the ROS parameter file as pod template annotation, so that a change restarts the pods

    For ITS services which read their ROS parameters only at startup. Needs the 'overrides' of 'openadservice' (>= 1.3.0).

    Args:
        service_values (dict): Helm values of the ITS service with the ROS parameter file (modified in place)
    """
    openadservice_values = service_values["openadservice"]
    checksum = hashlib.sha256(openadservice_values["rosParamFileData"].encode()).hexdigest()
    annotations = {"annotations": {ROS_PARAMETERS_CHECKSUM_ANNOTATION: checksum}}
    _merge_recursively(openadservice_values, {"overrides": {"deployment": {"spec": {"template": {"metadata": annotations}}}}})


def _merge_recursively(target: dict, source: Mapping[str, Any]) -> None:
    """Merges a source dictionary recursively into a target dictionary

    Nested dictionaries are merged, all other values are replaced by a copy.
    """
    for key, value in source.items():
        if isinstance(value, Mapping) and isinstance(target.get(key), dict):
            _merge_recursively(target[key], value)
        else:
            target[key] = copy.deepcopy(dict(value) if isinstance(value, Mapping) else value)


def set_status(
    patch: kopf.Patch,
    status: Mapping,
    meta: Mapping,
    phase: str,
    requesters: list[str],
    releases: list[str],
    **fields: Any,
) -> None:
    """Sets the observed state in the status of the Custom Resource.

    Operator-specific fields of the previous status which are not set anymore are removed.

    Args:
        patch (kopf.Patch): Patch applied to the Custom Resource after the handler
        status (Mapping): The current status of the Custom Resource
        meta (Mapping): The metadata of the Custom Resource
        phase (str): Phase, i.e., 'Running' or 'Idle'
        requesters (list[str]): IDs of the requesters
        releases (list[str]): Names of the installed Helm releases
        **fields (Any): Additional operator-specific status fields
    """
    for key in status:
        if key not in STATUS_FIELDS_BASE and key not in fields:
            patch.status[key] = None
    patch.status["phase"] = phase
    patch.status["requesters"] = requesters
    patch.status["releases"] = releases
    patch.status["observedGeneration"] = meta.get("generation")
    for key, value in fields.items():
        patch.status[key] = value
