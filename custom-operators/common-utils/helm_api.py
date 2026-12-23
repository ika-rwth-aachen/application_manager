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
from typing import Optional

from pyhelm3 import Chart, Client, Error, ReleaseRevision

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(message)s")

# Prefix of OCI chart references, e.g., 'oci://ghcr.io/<owner>/<repository>/helm/<chart>'
OCI_CHART_PREFIX = "oci://"
# Maximum time in seconds to pull a chart from its OCI registry
CHART_PULL_TIMEOUT_S = 120.0

# Key of a chart in the chart cache: chart reference and version (None for the latest release)
ChartKey = tuple[str, Optional[str]]


class ChartFetchError(Exception):
    """Raised if a chart cannot be pulled from its OCI registry or read from its local path"""


class HelmAPI:
    """Wrapper of pyhelm3 for the Helm charts of the ITS services, which are pulled from OCI registries.

    'fetch_chart' pulls a chart into a local directory with a separate Helm process, which authenticates with the
    registry configuration (a private file, see 'HELM_REGISTRY_CONFIG'), so the credentials appear neither on a command
    line nor in a log. pyhelm3 only operates on the local chart directories. 'get_chart' fetches each chart once and
    caches it.
    """

    def __init__(
        self,
        registry_config: Optional[str] = None,
        kube_config_file: Optional[str] = None,
    ) -> None:
        """Initializes the Helm API

        Args:
            registry_config (str, optional): Credentials of the OCI registries the charts are pulled from, as Docker
                config JSON (content of a Kubernetes secret of type 'kubernetes.io/dockerconfigjson'), used as Helm
                registry configuration. Defaults to None (anonymous access only).
            kube_config_file (str, optional): Path to the kubeconfig file. Defaults to None, i.e., Helm uses the
                environment variable KUBECONFIG, ~/.kube/config or the in-cluster configuration.
        """
        if kube_config_file is None:
            self.client = Client()
        else:
            self.client = Client(kubeconfig=kube_config_file)

        # Private working directory (mode 0700) for the registry configuration and the pulled charts
        self.work_dir = pathlib.Path(tempfile.mkdtemp(prefix="operator-helm-"))
        atexit.register(shutil.rmtree, self.work_dir, ignore_errors=True)
        self.registry_config_file = None
        if registry_config is not None:
            self.registry_config_file = self.work_dir / "registry-config.json"
            file_descriptor = os.open(self.registry_config_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(file_descriptor, "w") as file:
                file.write(registry_config)

        # Charts fetched so far, by chart reference and version. Each chart is fetched once; a chart pushed again
        # with the same version (e.g., a branch build) is used after a restart of the operator.
        self.charts: dict[ChartKey, Chart] = {}
        # One lock per chart, so that concurrent reconciliations fetch a chart only once
        self.chart_locks: dict[ChartKey, asyncio.Lock] = {}

    def has_chart(self, chart_ref: str, version: Optional[str] = None) -> bool:
        """Checks whether a chart has been fetched already, i.e., 'get_chart' returns it without fetching

        Args:
            chart_ref (str): Helm chart reference
            version (str, optional): Exact chart version, or None for the latest release
        Returns:
            bool: Whether the chart is in the chart cache
        """
        return (chart_ref, version) in self.charts

    async def get_chart(self, chart_ref: str, version: Optional[str] = None) -> Chart:
        """Returns a chart from the chart cache, fetching it first if it has not been fetched yet (see 'fetch_chart')

        Concurrent calls for the same chart wait for one fetch. A failed fetch is not cached, so the next call tries
        again.

        Args:
            chart_ref (str): Helm chart reference: 'oci://<registry>/<path>/<chart>' (without tag) or a local path to
                a chart archive or directory
            version (str, optional): Exact chart version. Defaults to None, i.e., the latest release at the time of
                the first fetch.
        Returns:
            Chart: Chart object, referring to a local chart directory or archive
        Raises:
            ChartFetchError: If the chart cannot be pulled or read
        """
        key = (chart_ref, version)
        if key not in self.charts:
            async with self.chart_locks.setdefault(key, asyncio.Lock()):
                if key not in self.charts:
                    self.charts[key] = await self.fetch_chart(chart_ref, version)
        return self.charts[key]

    async def fetch_chart(self, chart_ref: str, version: Optional[str] = None) -> Chart:
        """Fetches a chart: pulls it from its OCI registry into the working directory or reads it from its local path.

        The returned chart refers to the local chart, so subsequent Helm commands (e.g., 'helm upgrade') need
        neither the credentials nor the registry.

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
            logging.warning(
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
            logging.warning(f"Chart '{chart_ref}' has version '{chart.metadata.version}', but version '{version}' was requested")
        logging.info(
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
        command = ["helm", "pull", chart_ref, "--untar", "--destination", str(destination)]
        if version is not None:
            command.extend(["--version", version])
        env = dict(os.environ)
        if self.registry_config_file is not None:
            env["HELM_REGISTRY_CONFIG"] = str(self.registry_config_file)
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=CHART_PULL_TIMEOUT_S)
        except asyncio.TimeoutError:
            process.kill()
            await process.communicate()
            raise ChartFetchError(f"Pulling chart '{chart_ref}' timed out after {CHART_PULL_TIMEOUT_S} s")
        # Helm 3 reports the pulled reference and its digest on stderr, Helm >= 4.2.1 on stdout
        output = (stdout + stderr).decode(errors="replace")
        if process.returncode != 0:
            raise ChartFetchError(f"'helm pull' of chart '{chart_ref}' failed: {output.strip()}")
        # The unpacked chart is the only directory with a Chart.yaml one level down (its subcharts are further down)
        chart_files = list(destination.glob("*/Chart.yaml"))
        if len(chart_files) != 1:
            raise ChartFetchError(f"Expected one chart in the archive of '{chart_ref}', found {len(chart_files)}")
        digest = re.search(r"^Digest:\s*(\S+)", output, re.MULTILINE)
        return chart_files[0].parent, digest.group(1) if digest else None

    async def install_or_upgrade_release(self, release_name: str, chart: Chart, config: dict, namespace: str) -> ReleaseRevision:
        """Upgrades or install a release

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

    async def get_deployment_names(
        self, release_name: str, namespace: str, revision: Optional[ReleaseRevision] = None
    ) -> list[str]:
        """Returns the names of the Deployments of a release, taken from the manifest of a release revision.

        The Deployments are found independently of the chart (names and labels are defined by the chart).

        Args:
            release_name (str): Release name
            namespace (str): Namespace of the release (and of its Deployments)
            revision (ReleaseRevision, optional): Revision of the release, e.g., the result of
                'install_or_upgrade_release' (contains the manifest, so no further Helm command is needed).
                Defaults to None, i.e., the current revision of the release is read ('helm status').
        Returns:
            list[str]: Names of the Deployments of the release
        """
        if revision is None:
            revision = await self.client.get_current_revision(release_name, namespace=namespace)
        return [
            resource["metadata"]["name"]
            for resource in await revision.resources()
            if resource and resource.get("kind") == "Deployment"
        ]

    async def uninstall_release(self, release_name: str, namespace: str) -> bool:
        """Uninstalls a release identified by release name and namespace

        Args:
            release_name (str): Release name
            namespace (str): Namespace of the release name
        Returns:
            bool: True if the release was uninstalled, False if the uninstallation failed (also if the release does
                not exist)
        """
        try:
            await self.client.uninstall_release(release_name=release_name, namespace=namespace)
        except Error as e:
            logging.error(f"Failed to uninstall helm release: {e}")
            return False
        return True
