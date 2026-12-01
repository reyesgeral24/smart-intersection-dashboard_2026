#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Run a manually confirmed ROS1 movement test on the lab track.

Car 2 starts centered on N3, facing S5, and moves straight through C3
in two manually confirmed 1.80 m segments.

The robot stops after each segment and waits for the operator before
starting the next one. Distances and angle are nominal targets based on
commanded velocities and elapsed time. Telemetry checks driver readiness.
There is no position feedback, obstacle detection, or AI authorization.
"""
from __future__ import print_function

import argparse
import json
import math
import sys
import threading
import time

import rospy
from geometry_msgs.msg import Twist
from std_msgs.msg import String

from hardware import monotonic


# Commands use meters per second and radians per second.
# Straight duration = distance / speed.
LINEAR_SPEED = 0.50
SEGMENT_M = 1.80

SCENARIOS = {
    'forward': (
        ('Forward segment A (1.80 m)', LINEAR_SPEED, 0.0, SEGMENT_M / LINEAR_SPEED),
        ('Forward segment B (1.80 m)', LINEAR_SPEED, 0.0, SEGMENT_M / LINEAR_SPEED),
    ),
}


class Test(object):
    def __init__(self, topic='/rosmaster'):
        self.lock = threading.Lock()
        self.latest = None
        self.received = None
        # Publish velocity commands and listen for driver status.
        self.pub = rospy.Publisher(topic + '/cmd_vel', Twist, queue_size=1)
        self.sub = rospy.Subscriber(
            topic + '/telemetry', String, self.telemetry, queue_size=1
        )
        rospy.on_shutdown(self.stop)

    def telemetry(self, msg):
        # Ignore malformed telemetry and timestamp valid JSON objects on receipt.
        try:
            sample = json.loads(msg.data)
        except (ValueError, TypeError):
            return
        if not isinstance(sample, dict):
            return
        with self.lock:
            self.latest, self.received = sample, monotonic()

    def ready(self):
        # Require recent status and explicit permission from the driver to move.
        with self.lock:
            return (
                self.received is not None
                and monotonic() - self.received < 0.5
                and self.latest.get('serial_recent') is True
                and self.latest.get('ready_for_test') is True
                and self.latest.get('motion_enabled') is True
            )

    def stop(self):
        # Send three zero-velocity commands to request a stop.
        for unused in range(3):
            self.pub.publish(Twist())
            time.sleep(0.03)

    def segment(self, v, w, duration, stop_after=True):
        print('Segment: v=%s m/s, w=%s rad/s, duration=%s s' % (v, w, duration))
        deadline = monotonic() + duration
        # Refresh the command about every 50 ms and abort if driver status is lost.
        while monotonic() < deadline and not rospy.is_shutdown():
            if not self.ready() or self.pub.get_num_connections() < 1:
                raise RuntimeError('Recent valid driver telemetry lost; sequence aborted')
            cmd = Twist()
            cmd.linear.x, cmd.angular.z = v, w
            self.pub.publish(cmd)
            time.sleep(0.05)
        if rospy.is_shutdown():
            raise RuntimeError('ROS shutting down')
        if stop_after:
            self.stop()

    def continuous(self, stages):
        for _, speed, turn, duration in stages:
            self.segment(speed, turn, duration, stop_after=False)


def main():
    parser = argparse.ArgumentParser(description='Bounded manual test, not an AI safety supervisor')
    parser.add_argument('--scenario', choices=['forward'], default='forward')
    parser.add_argument('--execute', action='store_true')
    args = parser.parse_args()
    stages = SCENARIOS[args.scenario]
    print('CAR 2: N3 to S5 in two 1.80 m forward segments, with manual stop/confirmation between them.')

    # Dry run prints the plan and exits before creating a ROS node.
    if not args.execute:
        print('DRY RUN. Motors will not move.')
        for label, speed, turn_rate, duration in stages:
            print('{}: {:.2f} m/s, {:.2f} rad/s, {:.2f} s'
                  .format(label, speed, turn_rate, duration))
        return 0

    rospy.init_node('rosmaster_manual_test', anonymous=True)
    node = Test()
    try:
        # Give the driver up to five seconds to report ready and connect.
        deadline = monotonic() + 5
        while not rospy.is_shutdown() and (not node.ready() or node.pub.get_num_connections() < 1):
            if monotonic() > deadline:
                raise RuntimeError('No recent telemetry with motion enabled; no movement sent')
            time.sleep(0.05)

        # Support the input functions used by Python 2 and Python 3.
        try:
            read_input = raw_input
        except NameError:
            read_input = input

        # Ask the operator before every movement stage.
        for label, speed, turn_rate, duration in stages:
            print('{} ({:.2f} s). Check the track and keep the physical stop accessible.'
                  .format(label, duration))
            if read_input('Press ENTER to continue or Ctrl+C to cancel: ').strip():
                print('Cancelled.')
                return 1
            node.segment(speed, turn_rate, duration)
        print('Sequence completed; stop commands sent.')
        return 0
    except (KeyboardInterrupt, EOFError):
        print('Cancelled; stop commands sent.')
        return 1
    except Exception as exc:
        print('ABORT: '+str(exc), file=sys.stderr)
        return 1
    finally:
        # Request a stop after completion, cancellation, or an error.
        node.stop()


if __name__ == '__main__':
    sys.exit(main())
