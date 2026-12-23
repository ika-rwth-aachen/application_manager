# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

from dataclasses import dataclass, field, fields
from typing import Optional

import yaml

# Prefix of Helm chart references to charts in OCI registries
OCI_CHART_PREFIX = "oci://"


@dataclass(slots=True)
class HelmChartEntry:
    """Helm chart of an application or connection type

    Attributes:
        type (str): Type of the application or connection, e.g. 'TYPE_OBJECT_FUSION'
        chart (str, optional): Helm chart reference: 'oci://<registry>/<path>/<chart>' (without tag) or an absolute
            local path to a chart archive or directory (e.g., for debugging). Defaults to the chart of the type.
        chart_version (str, optional): Exact chart version (OCI tag), e.g. '1.4.0' or '1.4.0-<branch>'. Defaults to
            the latest release (branch builds are prereleases and are never selected without a version).
    """

    type: str  # noqa: A003
    chart: Optional[str] = None
    chart_version: Optional[str] = None


@dataclass(slots=True)
class ContainerImageEntry:
    """Container image of an application or connection type

    Attributes:
        type (str): Type of the application or connection, e.g. 'TYPE_OBJECT_FUSION'
        image (str, optional): Container image. Defaults to the image of the type's chart.
        image_pull_policy (str, optional): Image pull policy of the container image. Defaults to the policy of the type's
            chart.
    """

    type: str  # noqa: A003
    image: Optional[str] = None
    image_pull_policy: Optional[str] = None


def validate_chart_reference(chart: str) -> None:
    """Checks that a Helm chart reference is an OCI reference without tag or an absolute local path

    Args:
        chart (str): Helm chart reference
    Raises:
        ValueError: If the chart reference is neither an OCI reference without tag nor an absolute local path
    """
    if chart.startswith(OCI_CHART_PREFIX):
        # Registry, optional path, and chart name. A ':' in the chart name is a tag (in the registry, it is the port).
        segments = chart.removeprefix(OCI_CHART_PREFIX).split("/")
        if len(segments) < 2 or not all(segments):
            raise ValueError(
                f"OCI chart reference '{chart}' is invalid: expected 'oci://<registry>/<path>/<chart>' without empty "
                "path segments"
            )
        chart_name = segments[-1]
        if ":" in chart_name or "@" in chart_name:
            raise ValueError(
                f"OCI chart reference '{chart}' contains a tag or digest: set the version in 'chart_version' instead"
            )
    elif not chart.startswith("/"):
        raise ValueError(
            f"Chart reference '{chart}' is neither an OCI reference ('oci://<registry>/<path>/<chart>') nor an "
            "absolute local path to a chart archive or directory"
        )


def parse_entries(entries: Optional[list], entry_class: type, section: str) -> list:
    """Parses the entries of a section of the application registry interface into dataclass instances

    Args:
        entries (list, optional): Entries of the section (None if the section is empty)
        entry_class (type): Dataclass of the entries
        section (str): Name of the section, used in error messages
    Returns:
        list: Parsed entries
    Raises:
        ValueError: If an entry is not a mapping, has no type, or has unknown keys
    """
    allowed_keys = [f.name for f in fields(entry_class)]
    parsed_entries = []
    for index, entry in enumerate(entries or []):
        if not isinstance(entry, dict) or not entry.get("type"):
            raise ValueError(f"Entry {index} of '{section}' must be a mapping with a 'type'")
        if section == "helm_charts" and "chart_name" in entry:
            raise ValueError(
                f"Entry '{entry['type']}' of '{section}' uses 'chart_name', which is no longer supported: set 'chart' "
                "to the chart reference (e.g., 'oci://<registry>/<path>/<chart>') and 'chart_version' to its version"
            )
        unknown_keys = sorted(set(entry) - set(allowed_keys))
        if unknown_keys:
            raise ValueError(f"Entry '{entry['type']}' of '{section}' has unknown keys {unknown_keys} (allowed: {allowed_keys})")
        parsed_entries.append(entry_class(**entry))
    return parsed_entries


@dataclass(slots=True)
class ApplicationRegistryInterface:
    """Helm chart and container image references for application and connection types

    The references are provided by the application registry.

    Attributes:
        helm_charts (list[HelmChartEntry]): Helm charts of the application and connection types
        container_images (list[ContainerImageEntry]): Container images of the application and connection types
    """

    helm_charts: list[HelmChartEntry] = field(default_factory=list)
    container_images: list[ContainerImageEntry] = field(default_factory=list)

    @classmethod
    def from_yaml(cls, application_registry_interface_yaml: str) -> "ApplicationRegistryInterface":
        """Parses the application registry interface YAML (application_registry_interface.yml)

        Args:
            application_registry_interface_yaml (str): Contents of the application_registry_interface.yml file
        Returns:
            ApplicationRegistryInterface: Parsed application registry interface
        Raises:
            ValueError: If the content is invalid, e.g., an entry uses the removed key 'chart_name' or an invalid
                chart reference
        """
        try:
            data = yaml.safe_load(application_registry_interface_yaml) or {}
        except yaml.YAMLError as e:
            raise ValueError(f"The application registry interface is no valid YAML: {e}") from e
        if not isinstance(data, dict):
            raise ValueError("The application registry interface must be a mapping")
        helm_charts = parse_entries(data.get("helm_charts"), HelmChartEntry, "helm_charts")
        for chart in helm_charts:
            if chart.chart is not None:
                validate_chart_reference(chart.chart)
        return cls(
            helm_charts=helm_charts,
            container_images=parse_entries(data.get("container_images"), ContainerImageEntry, "container_images"),
        )

    def has_chart_entry(self, entry_type: str) -> bool:
        """Checks whether the interface specifies the Helm chart of the given application or connection type

        Args:
            entry_type (str): Type of the application or connection
        Returns:
            bool: Whether a Helm chart entry of the type exists
        """
        return any(chart.type == entry_type for chart in self.helm_charts)

    def get_chart_and_version(self, default_chart: Optional[str], entry_type: str) -> tuple[str, Optional[str]]:
        """Gets the Helm chart reference and version for the given application or connection type

        If no version is specified, the latest release is used.

        Args:
            default_chart (str, optional): Default Helm chart reference of the type, used if no matching entry is found
                or no chart is specified. None if the type has no public default chart: then its entry must specify
                the chart.
            entry_type (str): Type of the application or connection
        Returns:
            tuple[str, Optional[str]]: Helm chart reference and version (None for the latest release)
        Raises:
            ValueError: If the type has no default chart and its entry specifies no chart (or there is no entry)
        """
        chart_ref, chart_version = default_chart, None
        for chart in self.helm_charts:
            if chart.type == entry_type:
                chart_ref, chart_version = chart.chart or default_chart, chart.chart_version
                break
        if chart_ref is None:
            raise ValueError(
                f"No chart for type '{entry_type}': it has no public default chart, specify 'chart' in its entry of "
                "'helm_charts' in the application registry interface"
            )
        return chart_ref, chart_version

    def get_container_image_and_pull_policy(self, entry_type: str) -> tuple[Optional[str], Optional[str]]:
        """Gets container image and pull policy for the given application or connection type

        Args:
            entry_type (str): Type of the application or connection
        Returns:
            tuple[Optional[str], Optional[str]]: Container image and pull policy, None if not specified: the chart's
                image then is used, which matches the chart's launch command
        """
        for image_entry in self.container_images:
            if image_entry.type == entry_type:
                return image_entry.image or None, image_entry.image_pull_policy or None
        return None, None
