######################################################
# Pose Point Cloud Database Recording Application
#
# Based on certain analysis rules, this application records point cloud data and
# poses for the purpose of, e.g., collective learning into a database.
######################################################

# Topics to record from
Topic[] topics

# Client base frames used for storing static transforms
string[] base_frames
# IDs of clients referring to the base frames
string[] client_id_base_frames

# Client-specific prefixs of frames found in dynamic transforms
string[] tf_prefix
# IDs of clients referring to the TF prefixs
string[] client_id_tf_prefix

# Names of rules to be analyzed
string[] rules