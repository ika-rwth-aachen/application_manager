# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

"""Kopf operator for the Custom Resource 'objectdetections'.

The spec of an 'objectdetections' Custom Resource declares the complete desired state of a Point Cloud Object
Detection service, which is shared by its requesters (e.g., via several applications):
  - 'requests': requests by request key, each with the ID of its requester ('requesterId', e.g., an approaching
    vehicle)
  - 'charts': chart of the Point Cloud Object Detection (type 'TYPE_POINT_CLOUD_OBJECT_DETECTION'), with reference
    ('chart') and version ('chartVersion')
  - 'pointCloudObjectDetection': Helm values of the Point Cloud Object Detection
    (chart 'point-cloud-object-detection')

See 'operator_utils' for the reconciliation of the Helm release and the status.
"""

import asyncio

import kopf
from operator_utils import HelmReleaseDefinition, initialize_operator, reconcile_helm_releases, uninstall_helm_releases

GROUP = "ika.rwth-aachen.de"
VERSION = "v1"
PLURAL = "objectdetections"
LOG_PREFIX = "[Object Detection Operator]"

# Helm release of the Custom Resource (named after the Custom Resource)
RELEASE_DEFINITIONS = (
    HelmReleaseDefinition(
        spec_key="pointCloudObjectDetection",
        app_type="TYPE_POINT_CLOUD_OBJECT_DETECTION",
    ),
)


@kopf.on.startup()
async def init(memo: kopf.Memo, **kwargs) -> None:
    """Initializes the operator on startup (configuration, Kubernetes client, Helm API, and Helm chart).

    Args:
        memo (kopf.Memo): A shared memory object for storing data across handlers
        **kwargs: Additional keyword arguments
    """
    await initialize_operator(memo, RELEASE_DEFINITIONS)


@kopf.on.create(GROUP, VERSION, PLURAL)
@kopf.on.update(GROUP, VERSION, PLURAL, field="spec")
async def reconcile_object_detection(memo, spec, status, meta, name, namespace, patch, logger, **kwargs) -> None:
    """Reconciles the Object Detection (Helm release) with the spec of a Custom Resource 'objectdetections'.

    Args:
        memo (kopf.Memo): A shared memory object for storing data across handlers
        spec (Mapping): The spec of the Custom Resource
        status (Mapping): The status of the Custom Resource
        meta (Mapping): The metadata of the Custom Resource
        name (str): The name of the Custom Resource (used as Helm release name)
        namespace (str): The namespace of the Custom Resource (used as namespace of the Helm release)
        patch (kopf.Patch): Patch applied to the Custom Resource after the handler (used to set the status)
        logger (logging.Logger): Logger of the Custom Resource
        **kwargs: Additional keyword arguments
    """
    await reconcile_helm_releases(
        memo,
        RELEASE_DEFINITIONS,
        spec,
        status,
        meta,
        name,
        namespace,
        patch,
        logger,
        LOG_PREFIX,
        plural=PLURAL,
    )


@kopf.on.delete(GROUP, VERSION, PLURAL)
async def delete_object_detection(memo, name, namespace, logger, **kwargs) -> None:
    """Handles the deletion of a Custom Resource 'objectdetections' by uninstalling its Helm release.

    Args:
        memo (kopf.Memo): A shared memory object for storing data across handlers
        name (str): The name of the Custom Resource (used as Helm release name)
        namespace (str): The namespace of the Custom Resource (used as namespace of the Helm release)
        logger (logging.Logger): Logger of the Custom Resource
        **kwargs: Additional keyword arguments
    """
    await uninstall_helm_releases(memo, RELEASE_DEFINITIONS, name, namespace, logger, LOG_PREFIX, plural=PLURAL)


if __name__ == "__main__":
    asyncio.run(kopf.run())
