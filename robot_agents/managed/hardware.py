#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Shared hardware access. Compatible with Python 2.7 and Python 3."""
from __future__ import print_function
import ctypes
import fcntl
import math
import os
import subprocess
import threading
import time


if hasattr(time, 'monotonic'):
    monotonic = time.monotonic
else:
    class Timespec(ctypes.Structure):
        _fields_ = [('tv_sec', ctypes.c_long), ('tv_nsec', ctypes.c_long)]
    _clock = ctypes.CDLL('librt.so.1', use_errno=True).clock_gettime
    def monotonic():
        ts = Timespec()
        if _clock(1, ctypes.byref(ts)) != 0:
            raise OSError(ctypes.get_errno(), 'clock_gettime failed')
        return ts.tv_sec + ts.tv_nsec / 1e9


def finite(value):
    return not (math.isnan(float(value)) or math.isinf(float(value)))


def bounded(value, limit):
    if not finite(value):
        raise ValueError('Non-finite velocity rejected')
    return max(-limit, min(limit, float(value)))


class SerialTap(object):
    """Record serial byte activity; this is NOT a per-sensor packet timestamp."""
    def __init__(self, serial_port):
        self.port = serial_port
        self.last_rx = None
        self.rx_bytes = 0
    def read(self, *args, **kwargs):
        data = self.port.read(*args, **kwargs)
        if data:
            self.rx_bytes += len(data)
            self.last_rx = monotonic()
        return data
    def __getattr__(self, name):
        return getattr(self.port, name)


class NoSerialTelemetry(RuntimeError):
    pass


class Board(object):
    def __init__(self, port):
        from Rosmaster_Lib import Rosmaster
        port_stat = os.stat(port)
        key = str(port_stat.st_rdev)
        lock_path = '/tmp/rosmaster_ros1_' + key + '.lock'
        self.lock = open(lock_path, 'a+')
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except IOError:
            raise RuntimeError('Another process from this package owns the port')
        try:
            proc = subprocess.Popen(['fuser', port], stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE)
            out, err = proc.communicate()
        except OSError:
            raise RuntimeError('fuser is required to check for another port owner')
        if out.strip():
            raise RuntimeError('Port already in use (PIDs): ' + out.decode().strip())
        if proc.returncode not in (0, 1):
            raise RuntimeError('Could not check port owners: ' + err.decode().strip())
        self.robot = Rosmaster(car_type=5, com=port)
        required = ['create_receive_threading', 'set_auto_report_state',
                    'set_car_motion', 'set_car_type', 'get_battery_voltage',
                    'get_accelerometer_data', 'get_gyroscope_data', 'get_motion_data']
        missing = [name for name in required if not callable(getattr(self.robot, name, None))]
        if missing:
            raise RuntimeError('Missing library functions: ' + ', '.join(missing))
        raw_serial = getattr(self.robot, 'ser', None)
        if raw_serial is None or not hasattr(raw_serial, 'read'):
            raise RuntimeError('Library does not expose ser.read; needs an adapter')
        self.tap = SerialTap(raw_serial)
        self.robot.ser = self.tap
        self.write_lock = threading.RLock()
        self.robot.create_receive_threading()
        # Request temporary sensor reporting; never write flash/PID/firmware.
        self.robot.set_auto_report_state(True, forever=False)
        self.motion_active = False

    def snapshot(self):
        acc = [float(x) for x in self.robot.get_accelerometer_data()]
        gyro = [float(x) for x in self.robot.get_gyroscope_data()]
        motion = [float(x) for x in self.robot.get_motion_data()]
        voltage = float(self.robot.get_battery_voltage())
        if len(acc) != 3 or len(gyro) != 3 or len(motion) != 3:
            raise RuntimeError('Unexpected library getter shape; expected triples')
        age = None if self.tap.last_rx is None else monotonic() - self.tap.last_rx
        values = acc + gyro + motion + [voltage]
        sane = all(finite(x) for x in values) and voltage > 0 and sum(x*x for x in acc) > 1e-8
        recent = age is not None and age < 0.75
        return {'battery_v': voltage, 'accel_native': acc, 'gyro_native': gyro,
                'motion_native': motion, 'serial_age_s': age,
                'serial_rx_bytes': self.tap.rx_bytes,
                'plausible': bool(sane), 'serial_recent': bool(recent),
                'ready_for_test': bool(sane and recent),
                'units': 'getter-native; IMU scales not calibrated',
                'freshness_scope': 'serial byte activity, not individual sensor frames'}

    def wait_ready(self, seconds=8.0):
        started = monotonic()
        deadline = started + seconds
        report_retried = False
        count = 0
        last = None
        while monotonic() < deadline:
            last = self.snapshot()
            count = count + 1 if last['ready_for_test'] else 0
            if count >= 3:
                return last
            if not report_retried and not last['serial_rx_bytes'] and monotonic() >= started + seconds / 2:
                self.robot.set_auto_report_state(True, forever=False)
                report_retried = True
            time.sleep(0.1)
        if last is not None and not last['serial_rx_bytes']:
            raise NoSerialTelemetry('USB port opened but the motor board sent no data')
        raise RuntimeError('No plausible recent telemetry within 8 seconds. Last sample: ' + str(last))

    def enable_r2(self):
        with self.write_lock:
            self.robot.set_car_type(5)
            self.motion_active = True
            self.robot.set_car_motion(0.0, 0.0, 0.0)

    def move(self, linear, angular):
        with self.write_lock:
            self.robot.set_car_motion(linear, 0.0, angular)

    def close(self):
        if self.motion_active:
            for unused in range(3):
                try:
                    self.move(0.0, 0.0)
                    time.sleep(0.03)
                except Exception:
                    break
        try:
            self.tap.port.close()
        finally:
            self.lock.close()
