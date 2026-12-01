#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Run a manually confirmed ROS1 movement test on the lab track.

The left-turn scenario starts with the robot centered on pad S6, facing
the intersection. Each pad is 0.60 m square and the robot is 0.34 m long
by 0.19 m wide. The stop line is 1.80 m from the south edge. Starting
0.30 m from that edge and keeping the front 0.05 m short of the line
gives a center-to-center approach of 1.80 - 0.30 - 0.17 - 0.05 = 1.28 m.

The left-turn route stops at the line and at W5, with operator
confirmation before crossing. Distances and angle are nominal targets based on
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
from protocol import LEFT_TURN_EXTRA_SECONDS


# Commands use meters per second and radians per second.
# Straight duration = distance / speed. Turn duration = angle / turn rate.
LINEAR_SPEED = 0.50
TURN_RATE = 1.50
CALIBRATION_SPEED = 0.16
CALIBRATION_TURN_RATE = 0.48
CALIBRATION_EXTRA_SECONDS = 0.33
APPROACH_M = 1.28
TURN_RADIUS_M = LINEAR_SPEED / TURN_RATE
ENTRY_M = 2.70 - TURN_RADIUS_M - (0.30 + APPROACH_M)
EXIT_SEGMENT_M = (0.90 - TURN_RADIUS_M + 1.50) / 2

SCENARIOS = {
    'forward': (('Short forward test', LINEAR_SPEED, 0.0, 1.0),),
    'left_turn': (
        ('Approach the stop line', LINEAR_SPEED, 0.0, APPROACH_M / LINEAR_SPEED),
        ('Enter the intersection', LINEAR_SPEED, 0.0, ENTRY_M / LINEAR_SPEED),
        # Combine forward motion with a positive yaw rate for a left arc.
        ('Curve left', LINEAR_SPEED, TURN_RATE, math.pi / (2 * TURN_RATE) + LEFT_TURN_EXTRA_SECONDS),
        # End centered on W5, with a stop between exit segments.
        ('Continue into the exit lane (1/2)', LINEAR_SPEED, 0.0, EXIT_SEGMENT_M / LINEAR_SPEED),
        ('Continue into the exit lane (2/2)', LINEAR_SPEED, 0.0, EXIT_SEGMENT_M / LINEAR_SPEED),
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
            time.sleep(min(0.05, max(0.0, deadline - monotonic())))
        if rospy.is_shutdown():
            raise RuntimeError('ROS shutting down')
        if stop_after:
            self.stop()

    def continuous(self, stages):
        for label, speed, turn_rate, duration in stages:
            self.segment(speed, turn_rate, duration, stop_after=False)


def main():
    parser = argparse.ArgumentParser(description='Bounded manual test, not an AI safety supervisor')
    parser.add_argument('--scenario', choices=['forward','left_turn'], default='forward')
    parser.add_argument('--execute', action='store_true')
    parser.add_argument('--curve-only', action='store_true', help='Test only the turn from a safe manually positioned start')
    parser.add_argument('--extra-turn-seconds', type=float,
                        help='Add 0 to 0.50 seconds to the slow isolated turn (default: 0.33)')
    args = parser.parse_args()
    stages = SCENARIOS[args.scenario]
    extra = args.extra_turn_seconds
    if extra is not None and (not args.curve_only or not 0 <= extra <= 0.50):
        parser.error('--extra-turn-seconds requires --curve-only and a value from 0 to 0.50')
    if args.curve_only:
        if args.scenario != 'left_turn':
            parser.error('--curve-only requires --scenario left_turn')
        nominal_time = math.pi / (2 * CALIBRATION_TURN_RATE)
        duration = nominal_time + (CALIBRATION_EXTRA_SECONDS if extra is None else extra)
        speed = CALIBRATION_SPEED * nominal_time / duration
        stages = (('Isolated left turn calibration', speed, CALIBRATION_TURN_RATE, duration),)
    if args.scenario == 'left_turn':
        print('Place robot at S6 for full sequence; for --curve-only manually position it safely.')
        print('Timed targets: %.3f m approach, %.3f m entry, 90-degree turn, %.3f m exit to W5.'
              % (APPROACH_M, ENTRY_M, 2 * EXIT_SEGMENT_M))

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

        maneuvers = (stages[:1], stages[1:]) if args.scenario == 'left_turn' and not args.curve_only else (stages,)
        for maneuver in maneuvers:
            print('{} ({:.2f} s). Check the track and keep the physical stop accessible.'
                  .format(' / '.join(stage[0] for stage in maneuver), sum(stage[3] for stage in maneuver)))
            if read_input('Press ENTER to continue or Ctrl+C to cancel: ').strip():
                print('Cancelled.')
                return 1
            node.continuous(maneuver)
            node.stop()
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
