######################################################
# Cooperative Trajectory Planning Application
#
# Plans trajectories for requesting vehicles based on input ego data and route
# Includes object detection services processing the pointclouds of stationary sensors at the location
#
# The application runs once per location (e.g., an intersection). Stationary sensors at the
# location (e.g., roadside units) are processed as long as at least one requester (e.g., an
# approaching vehicle) requests the application. Each requester adds its own topics.
######################################################

# ID of the location the application is deployed for (e.g., "intersection")
string location_id

# IDs of entities which request the application (e.g., approaching vehicles).
string[] requester_ids

# Names of incoming EgoData topics (maps to requesters from list "requester_ids" by index)
Topic[] input_ego_data_topics

# Names of incoming Route topics (maps to requesters from list "requester_ids" by index)
Topic[] input_route_topics

# Names of outgoing Trajectory topics (maps to requesters from list "requester_ids" by index)
Topic[] output_trajectory_topics

# Names of incoming Pointcloud topics of stationary sensors at the location (inputs of object detection services)
Topic[] location_pointcloud_topics
