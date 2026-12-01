#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"
overlay=$1
shift
source /opt/ros/melodic/setup.bash >&2
if [ -n "$overlay" ]; then source "$overlay" >&2; fi
export ROS_MASTER_URI=http://localhost:11311
unset ROS_IP ROS_HOSTNAME
for interpreter in python python3; do
    if "$interpreter" -c 'import rospy, serial, geometry_msgs.msg, std_msgs.msg; from Rosmaster_Lib import Rosmaster' >/dev/null 2>&1; then
        exec /usr/bin/python3 -u supervisor.py "$(command -v "$interpreter")" "$@"
    fi
done
echo 'No interpreter can import ROS1 and Rosmaster_Lib in this environment' >&2
exit 1
