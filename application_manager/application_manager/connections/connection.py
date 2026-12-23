# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

from typing import Optional

from application_manager.application_registry_interface import ApplicationRegistryInterface
from application_manager.utils import multiple_replace
from application_manager_interfaces.msg import Connection


class BaseConnection:
    """Base class of the Connections: holds and sets up the attributes common to all connection types

    Like the ITS services, a connection type is instantiated once by the Application Manager node, which loads its
    parameters once and sets it up for each Connection of a DeploymentRequest before generating its resources.

    Attributes:
        termination_grace_period_seconds (int): Termination grace period in seconds
        label_tag (str): Value of the label 'tag' of the deployed resources
        application_registry_interface (ApplicationRegistryInterface): Application registry interface content
        connection (Connection, optional): Connection from application_manager_interfaces the connection type is set
            up for
        connection_id (str): ID of the Connection with '_' and '/' replaced by '-', used in the names of its resources
    """

    def __init__(self) -> None:
        """Initializes the connection type with common attributes"""
        self.termination_grace_period_seconds = 1
        self.label_tag = "application-manager"
        self.application_registry_interface = ApplicationRegistryInterface()
        self.connection: Optional[Connection] = None
        self.connection_id = ""

    def setup(
        self,
        connection: Connection,
        application_registry_interface: Optional[ApplicationRegistryInterface] = None,
    ) -> None:
        """Sets up the attributes common to all connection types for a Connection

        Args:
            connection (Connection): Connection from application_manager_interfaces
            application_registry_interface (ApplicationRegistryInterface, optional): Application registry interface
                content. Defaults to the previously set (or empty) registry if None.
        """
        self.connection = connection
        self.connection_id = multiple_replace(connection.id, {"_": "-", "/": "-"})
        if application_registry_interface is not None:
            self.application_registry_interface = application_registry_interface
