#!/usr/bin/env python3

# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

import asyncio
import atexit
import logging
import os
import pathlib
import re
import shutil
import tempfile
from collections.abc import Iterable
from typing import Optional

from application_manager.application_registry_interface import OCI_CHART_PREFIX
from application_manager.deployment_models import (
    HelmRelease,
)
from application_manager.feedback import ApplicationManagerFeedback
from pyhelm3 import Chart, Client, ReleaseRevision
from rclpy.impl.rcutils_logger import RcutilsLogger

# Maximum duration of pulling a chart from an OCI registry
CHART_PULL_TIMEOUT_S = 120.0

# Key of a chart in the chart cache: Helm chart reference and version (None for the latest release)
ChartKey = tuple[str, Optional[str]]


class ChartFetchError(Exception):
    """Raised if a chart cannot be pulled from its OCI registry or read from its local path"""


class HelmAPI:
    """Interface to Helm for fetching charts (from OCI registries or local paths) and installing and uninstalling releases"""

    def __init__(
        self,
        logger: RcutilsLogger,
        registry_config: Optional[str] = None,
        kube_config_file: Optional[str] = None,
        helm_executable: str = "helm",
    ) -> None:
        """Initializes the Helm API

        Args:
            logger (RcutilsLogger): Logger instance
            registry_config (str, optional): Credentials of the OCI registries the charts are pulled from, as Docker
                config JSON (content of a Kubernetes secret of type 'kubernetes.io/dockerconfigjson'), used as Helm
                registry configuration. Defaults to None (anonymous access only).
            kube_config_file (str, optional): Path to the kubeconfig file. Defaults to None, i.e., Helm uses the
                environment variable KUBECONFIG, ~/.kube/config or the in-cluster configuration.
            helm_executable (str, optional): Helm executable used to pull charts. Defaults to 'helm'.
        """
        self.logger = logger
        self.helm_executable = helm_executable
        # Silence the library logger: the Application Manager logs failed Helm operations itself.
        logging.getLogger("pyhelm3.command").setLevel(logging.CRITICAL)

        if kube_config_file is None:
            self.client = Client()
        else:
            self.client = Client(kubeconfig=kube_config_file)

        # Private working directory (mode 0700) for the registry configuration and the pulled charts
        self.work_dir = pathlib.Path(tempfile.mkdtemp(prefix="application-manager-helm-"))
        atexit.register(shutil.rmtree, self.work_dir, ignore_errors=True)
        self.registry_config_file = None
        if registry_config is not None:
            self.registry_config_file = self.work_dir / "registry-config.json"
            file_descriptor = os.open(self.registry_config_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(file_descriptor, "w") as file:
                file.write(registry_config)

        # Charts fetched so far, by chart reference and version. Each chart is fetched once; a chart pushed again
        # with the same version (e.g., a branch build) is used after a restart of the Application Manager.
        self.charts: dict[ChartKey, Chart] = {}

    async def check_cluster_connection(self) -> None:
        """Checks whether the pyhelm3 client can connect to the cluster"""
        try:
            await self.client.list_releases(all=True, all_namespaces=True)
        except Exception as e:
            self.logger.error(f"Failed to connect to the cluster with the pyhelm3 client: {e}")
            raise e

    async def install_releases_concurrently(
        self,
        helm_releases: list[HelmRelease],
    ) -> list[ApplicationManagerFeedback]:
        """Fetches the charts (if not fetched yet) and installs Helm releases concurrently

        Args:
            helm_releases (list[HelmRelease]): Helm releases to be installed
        Returns:
            list[ApplicationManagerFeedback]: Feedback messages for the client if the deployment was successful or not
        """
        await self.fetch_charts((helm_release.chart_ref, helm_release.chart_version) for helm_release in helm_releases)
        for helm_release in helm_releases:
            helm_release.chart = self.charts.get((helm_release.chart_ref, helm_release.chart_version))

        # Install all Helm releases concurrently
        coroutines_install = [self.install(helm_release) for helm_release in helm_releases]
        return list(await asyncio.gather(*coroutines_install))

    async def fetch_charts(self, chart_keys: Iterable[ChartKey]) -> list[ChartKey]:
        """Fetches the charts that have not been fetched yet, concurrently and each chart once, into the chart cache

        No lock is kept between calls, since each call may run in another event loop.

        Args:
            chart_keys (Iterable[ChartKey]): Chart references and versions
        Returns:
            list[ChartKey]: Charts that could not be fetched (errors are logged)
        """
        missing_keys = [key for key in dict.fromkeys(chart_keys) if key not in self.charts]
        results = await asyncio.gather(*(self.fetch_chart(*key) for key in missing_keys), return_exceptions=True)
        failed_keys = []
        for (chart_ref, version), result in zip(missing_keys, results):
            if isinstance(result, Exception):
                self.logger.error(f"Failed to fetch chart '{chart_ref}' with version '{version}': {result}")
                failed_keys.append((chart_ref, version))
            elif isinstance(result, BaseException):
                raise result
            else:
                self.charts[(chart_ref, version)] = result
        return failed_keys

    async def fetch_chart(self, chart_ref: str, version: Optional[str] = None) -> Chart:
        """Fetches a chart: pulls it from its OCI registry into the working directory or reads it from its local path

        Args:
            chart_ref (str): Helm chart reference: 'oci://<registry>/<path>/<chart>' (without tag) or a local path to
                a chart archive or directory
            version (str, optional): Exact chart version. Defaults to None, i.e., the latest release (Helm does not
                select prereleases such as branch builds).
        Returns:
            Chart: Chart object, referring to a local chart directory or archive
        Raises:
            ChartFetchError: If the chart cannot be pulled or read
        """
        if version is None:
            self.logger.warning(
                f"No version given for chart '{chart_ref}': using the latest release (prereleases such as branch "
                "builds are never selected)"
            )
        digest = None
        if chart_ref.startswith(OCI_CHART_PREFIX):
            chart_path, digest = await self.pull_chart(chart_ref, version)
        else:
            chart_path = pathlib.Path(chart_ref)
            if not chart_path.exists():
                raise ChartFetchError(f"Local chart '{chart_ref}' does not exist")
        try:
            chart = await self.client.get_chart(chart_path)
        except Exception as e:
            raise ChartFetchError(f"Failed to read chart '{chart_path}': {e}") from e
        if version is not None and str(chart.metadata.version) != version.replace("_", "+"):
            # Helm ignores the version of local charts
            self.logger.warning(
                f"Chart '{chart_ref}' has version '{chart.metadata.version}', but version '{version}' was requested"
            )
        self.logger.info(
            f"Fetched chart '{chart_ref}' with version '{chart.metadata.version}'" + (f" (digest {digest})" if digest else "")
        )
        return chart

    async def pull_chart(self, chart_ref: str, version: Optional[str]) -> tuple[pathlib.Path, Optional[str]]:
        """Pulls a chart from an OCI registry and unpacks it into a new directory in the working directory

        The registry configuration is used for authentication.

        Args:
            chart_ref (str): OCI chart reference 'oci://<registry>/<path>/<chart>' (without tag)
            version (str, optional): Exact chart version, or None for the latest release
        Returns:
            tuple[pathlib.Path, Optional[str]]: Chart directory and digest of the pulled chart (None if not reported)
        Raises:
            ChartFetchError: If the chart cannot be pulled
        """
        destination = pathlib.Path(tempfile.mkdtemp(prefix="chart-", dir=self.work_dir))
        command = [self.helm_executable, "pull", chart_ref, "--untar", "--destination", str(destination)]
        if version is not None:
            command.extend(["--version", version])
        env = dict(os.environ)
        if self.registry_config_file is not None:
            env["HELM_REGISTRY_CONFIG"] = str(self.registry_config_file)
        process = await asyncio.create_subprocess_exec(
            *command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env
        )
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=CHART_PULL_TIMEOUT_S)
        except asyncio.TimeoutError:
            process.kill()
            await process.communicate()
            raise ChartFetchError(f"Pulling the chart timed out after {CHART_PULL_TIMEOUT_S} s")
        # Helm 3 reports the pulled reference and its digest on stderr, Helm >= 4.2.1 on stdout
        output = (stdout + stderr).decode(errors="replace")
        if process.returncode != 0:
            raise ChartFetchError(f"'helm pull' failed: {output.strip()}")
        # The unpacked chart is the only directory with a Chart.yaml one level down (its subcharts are further down)
        chart_files = list(destination.glob("*/Chart.yaml"))
        if len(chart_files) != 1:
            raise ChartFetchError(f"Expected one chart in the pulled archive, found {len(chart_files)}")
        digest = re.search(r"^Digest:\s*(\S+)", output, re.MULTILINE)
        return chart_files[0].parent, digest.group(1) if digest else None

    async def install(self, helm_release: HelmRelease) -> ApplicationManagerFeedback:
        """Installs a Helm release and returns a feedback message

        Args:
            helm_release (HelmRelease): The Helm release to install
        Returns:
            ApplicationManagerFeedback: Feedback message for the client if the deployment was successful or not
        """
        if helm_release.chart is None:
            feedback = ApplicationManagerFeedback(
                message=f"Failed to deploy '{helm_release.release_name}': Helm chart could not be fetched",
                operation_succeeded=False,
            )
            self.logger.error(feedback.message)
            return feedback

        app_release = await self.install_or_upgrade_release(
            release_name=helm_release.release_name,
            chart=helm_release.chart,
            config=helm_release.config_dict,
            namespace=helm_release.namespace,
        )

        if str(app_release.status) == "ReleaseRevisionStatus.DEPLOYED":
            feedback = ApplicationManagerFeedback(
                message=f"Successfully deployed '{app_release.release.name}' with revision {app_release.revision}",
                operation_succeeded=True,
            )
            self.logger.info(feedback.message)
        else:
            feedback = ApplicationManagerFeedback(
                message=f"Failed to deploy '{app_release.release.name}' with status {app_release.status}",
                operation_succeeded=False,
            )
            self.logger.error(feedback.message)
        return feedback

    async def install_or_upgrade_release(
        self,
        release_name: str,
        chart: Chart,
        config: dict,
        namespace: str,
    ) -> ReleaseRevision:
        """Upgrades or installs a release

        Args:
            release_name (str): Release name
            chart (Chart): Chart object
            config (dict): Values to be set in the values.yaml file
            namespace (str): Namespace to install the release to
        Returns:
            ReleaseRevision: Metadata of the release revision
        """
        revision = await self.client.install_or_upgrade_release(release_name, chart, config, namespace=namespace)
        return revision

    async def uninstall_listed_releases(self, release_names: list[str], namespace: str) -> None:
        """Uninstalls all releases in a list

        Args:
            releases (list[str]): List of releases to uninstall
            namespace (str): Namespace to uninstall the releases from
        """
        coroutines = [self.client.uninstall_release(release_name, namespace=namespace) for release_name in release_names]
        await asyncio.gather(*coroutines)
