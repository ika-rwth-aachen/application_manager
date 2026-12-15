######################################################
# RITA ROS Recording On-Demand Application
#
# Triggers Event Detector Bag Recording on sRISUs
######################################################

# profile IDs of sRISU nodes where to trigger the ROS Bag recording: srisu1, srisu2, ...
string[] srisu_profile_ids

# time stamp of event upon which data is to be recorded
uint32 event_time_stamp_sec
uint32 event_time_stamp_nanosec

# type of event upon which data is to be recorded
uint8 event_type
uint8 EVENT_TYPE_UNDEFINED = 0
uint8 EVENT_TYPE_OBJECT_DETECTED = 1

# custom string message
string recording_event_message