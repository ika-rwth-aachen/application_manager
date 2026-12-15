######################################################
# Cooperative Perception and Planning Application
#
# Fuses the object lists of the stationary sensors at a location with the CAMs and CPMs of
# the requesting vehicles (object fusion) and plans trajectories for the requesting vehicles
# based on their CAMs and routes and the fused object list (cooperative trajectory planning).
#
# The application runs once per location (e.g., an intersection); all of its services run on
# the node given in the application header (e.g., the edge unit of the location). The object
# lists of the stationary sensors at the location (e.g., roadside units) are fused as long as
# at least one requester (e.g., an approaching vehicle) requests the application. Each
# requester adds its own topics.
######################################################

# ID of the location the application is deployed for (e.g., "intersection")
string location_id

# IDs of entities which request the application (e.g., approaching vehicles, ["vehicle1", "vehicle2"])
string[] requester_ids

# Incoming CAM topics (maps to requesters from list "requester_ids" by index; e.g., "/vehicle1/cam")
Topic[] input_cam_topics

# Incoming CPM topics (maps to requesters from list "requester_ids" by index; e.g., "/vehicle1/cpm")
Topic[] input_cpm_topics

# Incoming Route topics (maps to requesters from list "requester_ids" by index; e.g., "/vehicle1/route")
Topic[] input_route_topics

# Outgoing Trajectory topics (maps to requesters from list "requester_ids" by index; e.g., "/vehicle1/trajectory")
Topic[] output_trajectory_topics

# Incoming ObjectList topics of the stationary sensors at the location (inputs of the object fusion;
# e.g., "/srisu1/perception/point_cloud_object_detection/object_list")
Topic[] location_object_list_topics
