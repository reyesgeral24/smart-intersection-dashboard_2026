#!/usr/bin/env python
from __future__ import print_function
import json
import os
import sys
import threading
import time
import uuid
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from hardware import monotonic
import rospy
from std_msgs.msg import String

lock = threading.Lock()
latest = None
received = None


def accept(msg):
    global latest, received
    try:
        value = json.loads(msg.data)
        if not isinstance(value, dict):
            return
        with lock:
            latest, received = value, monotonic()
    except (ValueError, TypeError):
        pass


def main():
    rospy.init_node('rosmaster_pipeline_export', disable_signals=False)
    rospy.Subscriber(sys.argv[2] + '/telemetry', String, accept, queue_size=1)
    session = str(uuid.uuid4())
    seq = 0
    while not rospy.is_shutdown():
        with lock:
            data, when = latest, received
        age = None if when is None else monotonic() - when
        valid = bool(data and age < 1.0 and data.get('serial_recent') is True
                     and data.get('ready_for_test') is True)
        seq += 1
        payload = {'schema': 'rosmaster.telemetry.v1', 'vehicle_id': sys.argv[1],
                   'session_id': session, 'sequence': seq,
                   'source_wall_time_s': data.get('wall_time_s') if data else None,
                   'export_wall_time_s': time.time(), 'ros_message_age_s': age,
                   'valid': valid, 'telemetry': data if valid else None,
                   'quality': {'pose_available': False, 'velocity_verified': False,
                               'imu_units_verified': False,
                               'freshness_scope': 'serial activity, not individual sensor frames'}}
        print(json.dumps(payload, allow_nan=False, separators=(',', ':')))
        sys.stdout.flush()
        time.sleep(0.2)


if __name__ == '__main__':
    try:
        main()
    except rospy.ROSInterruptException:
        pass
