# Copyright Institute for Automotive Engineering (ika), RWTH Aachen University
# SPDX-License-Identifier: Apache-2.0

from setuptools import find_packages, setup

package_name = "application_manager_examples"

# executables by their entry point '<module>:<function>'
EXECUTABLES = {
    "deploy_collective_perception": "collective_perception:deploy",
    "shutdown_collective_perception": "collective_perception:shutdown",
    "deploy_cooperative_perception_planning": "cooperative_perception_planning:deploy",
    "shutdown_cooperative_perception_planning": "cooperative_perception_planning:shutdown",
    "deploy_cooperative_trajectory_planning": "cooperative_trajectory_planning:deploy",
    "shutdown_cooperative_trajectory_planning": "cooperative_trajectory_planning:shutdown",
    "deploy_ml_model_upgrade": "ml_model_upgrade:deploy",
    "deploy_pose_point_cloud_db_recording": "pose_point_cloud_db_recording:deploy",
    "shutdown_pose_point_cloud_db_recording": "pose_point_cloud_db_recording:shutdown",
    "deploy_rita_perception_on_demand": "rita_perception_on_demand:deploy",
    "shutdown_rita_perception_on_demand": "rita_perception_on_demand:shutdown",
    "trigger_rita_ros_recording_on_demand": "rita_ros_recording_on_demand:trigger",
}

setup(
    name=package_name,
    version="3.0.0",
    packages=find_packages(include=[package_name, f"{package_name}.*"]),
    data_files=[
        ("share/ament_index/resource_index/packages", ["resource/" + package_name]),
        ("share/" + package_name, ["package.xml"]),
    ],
    install_requires=["setuptools"],
    zip_safe=True,
    maintainer="Lukas Zanger",
    maintainer_email="lukas.zanger@rwth-aachen.de",
    description="Action clients sending example deployment and shutdown requests of the applications to the Application Manager",
    license="Apache-2.0",
    tests_require=["pytest"],
    entry_points={
        "console_scripts": [f"{name} = {package_name}.{entry_point}" for name, entry_point in EXECUTABLES.items()],
    },
)
