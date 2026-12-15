######################################################
# Machine Learning Model Upgrade On-Demand Application
#
# Deploys, upgrades and unloads models of ML-based ITS services on demand,
# based on the specified upgrade strategy.
######################################################

# Type of the ML-based ITS service for which the model is being deployed/upgraded/unloaded
uint8 ml_its_service_type
uint8 TYPE_POINT_CLOUD_OBJECT_DETECTION = 0

# The strategy used for the upgrade process
uint8 upgrade_strategy
uint8 STRATEGY_DYNAMIC_RECONFIGURATION = 0
uint8 STRATEGY_SHADOW_MODE = 1

# Whether to uninstall the deployment of the specified upgrade strategy instead of
# deploying/upgrading or unloading a model. Takes precedence over triton_based/unload
# Currently only implemented for SHADOW_MODE; has no effect otherwise.
bool uninstall_upgrade_strategy

# Name of the model, as registered in the MLflow model registry
string model_name

# Version of the model, either a specific semantic version or "latest" to use the newest
# compatible version
string model_version

# Additional tags a model version must match to be considered compatible, on top of the
# built-in GPU compatibility tags (gpu_product, compute_capability, optimization_scope)
ModelTag[] model_tags

# Deployment targets as Kubernetes resource names: if triton_based is true,
# the Kubernetes service name of the Triton server should be used
string[] ml_model_deployment_targets

# Whether the ITS service is Triton based; if true, models are (un)deployed via the Triton
# Inference Server, otherwise via a custom (non-Triton) deployment
bool triton_based

# Whether to unload the model instead of deploying/upgrading it,
# only applicable if triton_based is true
bool unload