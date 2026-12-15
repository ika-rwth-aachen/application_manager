######################################################
# Collective Perception Application
#
# Performs object detection on incoming pointclouds and fuses object lists with EgoData.
# Previously, referred to as "object detection fusion application".
#
# The application runs once per location (e.g., an intersection). Stationary sensors at the
# location (e.g., roadside units) are fused as long as at least one requester (e.g., an
# approaching vehicle) requests the application. Each requester adds its own inputs.
######################################################

# ID of the location the application is deployed for (e.g., "intersection")
string location_id

# IDs of entities which request the application (e.g., approaching vehicles)
string[] requester_ids

# Names of incoming topics with EgoData of the requesters
Topic[] ego_data_topics

# Names of incoming topics with pointclouds of the requesters
Topic[] pointcloud_topics

# Names of incoming topics with pointclouds of stationary sensors at the location (e.g., roadside units)
Topic[] location_pointcloud_topics
