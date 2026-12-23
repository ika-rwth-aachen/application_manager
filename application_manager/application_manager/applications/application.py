# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

from typing import Optional

from application_manager.application_registry_interface import ApplicationRegistryInterface


class BaseApplication:
    """Base class of the applications and ITS services: holds and sets up the attributes common to all of them

    Attributes:
        termination_grace_period_seconds (int): Termination grace period in seconds
        label_tag (str): Value of the label 'tag' of the deployed resources
        application_registry_interface (ApplicationRegistryInterface): Application registry interface content
        image_pull_secret (str, optional): Name of the Kubernetes secret used for pulling container images from the
            application registry
    """

    def __init__(self) -> None:
        """Initializes the application with common attributes"""
        self.termination_grace_period_seconds = 1
        self.label_tag = "application-manager"
        self.application_registry_interface = ApplicationRegistryInterface()
        self.image_pull_secret: Optional[str] = None

    def setup(
        self,
        application_registry_interface: Optional[ApplicationRegistryInterface] = None,
        image_pull_secret: Optional[str] = None,
    ) -> None:
        """Sets up attributes common to all applications

        Args:
            application_registry_interface (ApplicationRegistryInterface, optional): Application registry
                interface content. Defaults to the previously set (or empty) registry if None.
            image_pull_secret (str, optional): Name of the Kubernetes secret used for pulling container
                images from the application registry. Defaults to the previously set (or None) secret if None.
        """
        if application_registry_interface is not None:
            self.application_registry_interface = application_registry_interface
        if image_pull_secret is not None:
            self.image_pull_secret = image_pull_secret
