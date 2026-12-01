"""Execute a stage or a continuous maneuver with the ROS1 command loop."""
from __future__ import print_function
import json
import sys
import time
import rospy
from hardware import monotonic
from movement_test import Test


def main():
    topic, stages = sys.argv[1], json.loads(sys.argv[2])
    rospy.init_node('smart_intersection_stage', anonymous=True)
    node = Test(topic)
    try:
        deadline = monotonic() + 3
        while not rospy.is_shutdown() and (not node.ready() or not node.pub.get_num_connections()):
            if monotonic() >= deadline:
                raise RuntimeError('Driver did not report fresh motion-ready telemetry')
            time.sleep(0.05)
        if len(stages) == 1:
            node.segment(*stages[0][1:])
        else:
            node.continuous(stages)
    finally:
        node.stop()


if __name__ == '__main__':
    main()
