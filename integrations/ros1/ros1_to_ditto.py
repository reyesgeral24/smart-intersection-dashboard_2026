#!/usr/bin/env python3
"""ROS1 -> MQTT -> Eclipse Ditto, one process per ROSMASTER. No motor commands.

Run on the Jetson with ROS1 sourced. Python 3.6 compatible.
The original ROSMASTER controller and its USB serial ownership are unchanged.
"""
from __future__ import print_function
import argparse
import json
import math
import os
import threading
import time
import uuid
import rospy
from geometry_msgs.msg import Twist
from nav_msgs.msg import Odometry
from sensor_msgs.msg import Imu, JointState
from std_msgs.msg import String
import paho.mqtt.client as mqtt

_lock = threading.Lock()
_state = {}
_seen = {}

def store(group, values):
    """Keep the most recent measurement and its reception time."""
    with _lock:
        _state[group] = values
        _seen[group] = time.time()

def finite(value):
    """Return a finite float or None; never publish invented zero measurements."""
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None

def on_telemetry(msg):
    """Preserve every JSON field the existing ROSMASTER telemetry publisher exposes."""
    try:
        payload = json.loads(msg.data)
        if isinstance(payload, dict):
            store('raw', payload)
    except (ValueError, TypeError):
        rospy.logwarn_throttle(5, 'Invalid /rosmaster/telemetry JSON')

def on_cmd(msg):
    """Record commanded motion, NOT measured speed or steering-wheel angle."""
    store('command', {'linear_mps': finite(msg.linear.x),
                      'angular_radps': finite(msg.angular.z)})

def on_odom(msg):
    """Use odometry only if a real /odom publisher exists; coordinates are local metres."""
    q = msg.pose.pose.orientation
    yaw = math.degrees(math.atan2(2*(q.w*q.z+q.x*q.y), 1-2*(q.y*q.y+q.z*q.z)))
    store('odom', {'t': time.time(), 'x': finite(msg.pose.pose.position.x),
                   'y': finite(msg.pose.pose.position.y),
                   'heading': finite(yaw),
                   'speed': finite(msg.twist.twist.linear.x),
                   'yaw_rate': finite(msg.twist.twist.angular.z)})

def on_imu(msg):
    """Optional ROS1 IMU. Values are only trusted when this topic actually publishes."""
    store('imu', {'angular_velocity_radps': [finite(msg.angular_velocity.x), finite(msg.angular_velocity.y), finite(msg.angular_velocity.z)],
                  'linear_acceleration_mps2': [finite(msg.linear_acceleration.x), finite(msg.linear_acceleration.y), finite(msg.linear_acceleration.z)],
                  'orientation_xyzw': [finite(msg.orientation.x), finite(msg.orientation.y), finite(msg.orientation.z), finite(msg.orientation.w)]})

def on_joint(msg):
    """Optional wheel joints; do not assume joint angles equal raw encoder counts."""
    store('wheel_joints', {'names': list(msg.name), 'position_rad': list(msg.position), 'velocity_radps': list(msg.velocity)})

def message(thing, feature, values):
    """Build the Ditto Protocol feature-update command used by Jace's MQTT integration."""
    return {'topic': 'org.example/{}/things/twin/commands/modify'.format(thing),
            'headers': {'content-type': 'application/json'},
            'path': '/features/{}/properties'.format(feature), 'value': values}

def snapshot(max_age):
    """Exclude stale sensor groups rather than replaying outdated poses as live."""
    now = time.time()
    with _lock:
        return {key: value for key, value in _state.items() if now-_seen[key] <= max_age}

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--robot', required=True, choices=['rosmaster_1', 'rosmaster_2'])
    parser.add_argument('--thing', required=True, choices=['vehicle_ml', 'human_vehicle'])
    parser.add_argument('--mqtt-host', required=True, help='LAN IP of laptop running Mosquitto')
    parser.add_argument('--mqtt-port', type=int, default=1883)
    parser.add_argument('--topic-prefix', default='/rosmaster')
    parser.add_argument('--odom-topic', default='/odom')
    parser.add_argument('--publish-pose', action='store_true', help='Enable after lab frame and clock validation')
    parser.add_argument('--hz', type=float, default=5)
    parser.add_argument('--max-age', type=float, default=1.0)
    args = parser.parse_args()
    if not 0 < args.hz <= 20 or not 0.1 <= args.max_age <= 5:
        parser.error('hz must be (0,20], max-age must be [0.1,5]')
    rospy.init_node('smart_intersection_telemetry_' + args.robot)
    rospy.Subscriber(args.topic_prefix + '/telemetry', String, on_telemetry, queue_size=1)
    rospy.Subscriber(args.topic_prefix + '/cmd_vel', Twist, on_cmd, queue_size=1)
    rospy.Subscriber(args.odom_topic, Odometry, on_odom, queue_size=1)
    rospy.Subscriber('/imu/data', Imu, on_imu, queue_size=1)
    rospy.Subscriber('/joint_states', JointState, on_joint, queue_size=1)
    client = mqtt.Client(client_id='smart-intersection-' + args.robot + '-' + uuid.uuid4().hex[:8])
    client.connect(args.mqtt_host, args.mqtt_port, 30)
    client.loop_start()
    seq = 0
    rate = rospy.Rate(args.hz)
    try:
        while not rospy.is_shutdown():
            groups = snapshot(args.max_age)
            seq += 1
            common = {'robot_id': args.robot, 'sequence': seq, 'timestamp_s': time.time(),
                      'available_sources': sorted(groups.keys()), 'fresh': bool(groups)}
            updates = [('Telemetry', dict(common, **groups))]
            if args.publish_pose and 'odom' in groups:
                odom = groups['odom']
                if all(odom.get(k) is not None for k in ('x','y','heading')):
                    updates.append(('pose', {'x': odom['x'], 'y': odom['y'],
                                             'heading': odom['heading'], 'speed': odom.get('speed'),
                                             't': odom['t'], 'source': 'ros1_odom'}))
            # Future camera integration: publish frame metadata/URLs separately; do NOT
            # put raw images in Ditto Thing JSON. Use a dedicated image/video stream.
            # Future LiDAR integration: publish scan metadata or object detections via
            # a separate topic; avoid storing full point clouds in Ditto properties.
            # IMPORTANT: /cmd_vel.angular.z is yaw rate, NOT steering angle. Do not
            # populate Jace's SteeringAngle feature from it without a validated model.
            for feature, value in updates:
                client.publish('telemetry/' + args.thing,
                               json.dumps(message(args.thing, feature, value), allow_nan=False), qos=0)
            rate.sleep()
    finally:
        client.loop_stop()
        client.disconnect()

if __name__ == '__main__':
    main()
