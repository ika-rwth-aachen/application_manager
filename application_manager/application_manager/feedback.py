# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

from dataclasses import dataclass
from typing import Optional


@dataclass(slots=True)
class ApplicationManagerFeedback:
    """Feedback on a single deployment operation, published as feedback of the DeploymentRequest action

    Attributes:
        message (str): Feedback message, e.g., whether a Helm release was deployed successfully
        operation_succeeded (bool): Whether the operation succeeded
        details (dict, optional): Details of the operation for the evaluation (structured log lines, see
            'evaluation_log'), e.g., the name, generation and resource version of a deployed Custom Resource
    """

    message: str
    operation_succeeded: bool
    details: Optional[dict] = None
