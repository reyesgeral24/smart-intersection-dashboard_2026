#!/usr/bin/env python
# -*- coding: utf-8 -*-
from __future__ import print_function
import json
import os
import sys
import threading
import time
import rospy
from geometry_msgs.msg import Twist
from std_msgs.msg import String
from hardware import Board, NoSerialTelemetry, monotonic, bounded
from protocol import MAX_ANGULAR, MAX_LINEAR


class Driver(object):
    def __init__(self):
        self.board = None
        self.command_lock = threading.Lock()
        self.command = (0.0, 0.0)
        self.command_time = None
        self.motion = bool(rospy.get_param('~enable_motion', False))
        self.max_v = float(rospy.get_param('~max_linear', 0.12))
        self.max_w = float(rospy.get_param('~max_angular', 0.30))
        self.gate = rospy.get_param('~gate', '')
        self.lease = rospy.get_param('~lease', '')
        topic = rospy.get_param('~topic_prefix', '/rosmaster')
        if not 0 < self.max_v <= MAX_LINEAR or not 0 < self.max_w <= MAX_ANGULAR:
            raise ValueError('Test limits must be 0<v<=%g and 0<w<=%g' % (MAX_LINEAR, MAX_ANGULAR))
        self.pub = rospy.Publisher(topic + '/telemetry', String, queue_size=1)
        self.sub = rospy.Subscriber(topic + '/cmd_vel', Twist, self.on_command, queue_size=1)
        self.log_path = rospy.get_param('~log_file', '')
        self.log = open(self.log_path, 'a', 1) if self.log_path else None
        rospy.on_shutdown(self.stop)
        try:
            port = rospy.get_param('~port', '/dev/myserial')
            self.board = Board(port)
            try:
                self.board.wait_ready()
            except NoSerialTelemetry:
                if not self.gate or self.motion or rospy.is_shutdown():
                    raise
                board, self.board = self.board, None
                board.close()
                rospy.logwarn('USB port opened but no data arrived. Retrying once.')
                self.board = Board(port)
                self.board.wait_ready()
            if self.motion:
                self.board.enable_r2()
        except Exception:
            self.stop()
            raise
        rospy.loginfo('READY. Motion enabled: %s. Command topic: /rosmaster/cmd_vel', self.motion)

    def on_command(self, msg):
        try:
            if any(float(x) != 0.0 for x in (msg.linear.y, msg.linear.z, msg.angular.x, msg.angular.y)):
                raise ValueError('Only linear.x and angular.z are supported for this R2 test')
            command = (bounded(msg.linear.x, self.max_v), bounded(msg.angular.z, self.max_w))
        except Exception as exc:
            rospy.logwarn('Rejected command: %s', exc)
            command = (0.0, 0.0)
        with self.command_lock:
            self.command = command
            self.command_time = monotonic()

    def run(self):
        last_publish = 0.0
        started = monotonic()
        try:
            while not rospy.is_shutdown():
                if self.lease and (not os.path.isfile(self.lease)
                                   or not 0 <= time.time() - os.path.getmtime(self.lease) < 1.5):
                    raise RuntimeError('Local supervisor lease expired')
                if self.gate:
                    permitted = os.path.isfile(self.gate)
                    if permitted and not self.motion:
                        self.board.enable_r2()
                        with self.command_lock:
                            self.command_time = None
                    elif self.motion and not permitted:
                        self.board.move(0.0, 0.0)
                    self.motion = permitted
                sample = self.board.snapshot()
                now = monotonic()
                if not sample['ready_for_test']:
                    raise RuntimeError('Telemetry lost or implausible; stopping. Restart after correction.')
                with self.command_lock:
                    fresh_command = self.command_time is not None and now-self.command_time < 0.3
                    command = self.command if fresh_command else (0.0, 0.0)
                if self.motion:
                    self.board.move(*command)
                if now-last_publish >= 0.1:
                    sample.update({'wall_time_s': time.time(), 'uptime_s': now-started,
                                   'motion_enabled': self.motion,
                                   'command_fresh': fresh_command,
                                   'applied_command': list(command) if self.motion else [0.0, 0.0],
                                   'ai_connected': False})
                    payload = json.dumps(sample, allow_nan=False)
                    self.pub.publish(String(data=payload))
                    if self.log:
                        self.log.write(payload+'\n')
                    last_publish = now
                time.sleep(0.05)
        finally:
            self.stop()

    def stop(self):
        if self.board is not None:
            board, self.board = self.board, None
            board.close()
        if self.log is not None:
            self.log.close()
            self.log = None


def main():
    rospy.init_node('rosmaster_new_driver', anonymous=False)
    driver = None
    try:
        driver = Driver()
        driver.run()
        return 0
    except NoSerialTelemetry as exc:
        rospy.logerr('Driver stopped: %s', exc)
        return 2
    except Exception as exc:
        rospy.logerr('Driver stopped: %s', exc)
        return 1
    finally:
        if driver is not None:
            driver.stop()

if __name__ == '__main__':
    sys.exit(main())
