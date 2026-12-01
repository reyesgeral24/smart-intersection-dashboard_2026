import importlib
import os
import math
import sys
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

class Twist:
    def __init__(self):
        self.linear=types.SimpleNamespace(x=0.,y=0.,z=0.)
        self.angular=types.SimpleNamespace(x=0.,y=0.,z=0.)
class String:
    def __init__(self,data=''): self.data=data
class Pub:
    def __init__(self,*args,**kwargs): self.messages=[]
    def publish(self,msg): self.messages.append(msg)

rospy=types.ModuleType('rospy')
rospy.Publisher=Pub
rospy.Subscriber=lambda *a,**k: None
rospy.on_shutdown=lambda f: None
rospy.loginfo=lambda *a: None
rospy.logwarn=lambda *a: None
rospy.logerr=lambda *a: None
for name,cls in [('geometry_msgs',Twist),('std_msgs',String)]:
    pkg=types.ModuleType(name); mod=types.ModuleType(name+'.msg')
    setattr(mod,cls.__name__,cls); pkg.msg=mod
    sys.modules[name]=pkg; sys.modules[name+'.msg']=mod
sys.modules['rospy']=rospy
driver=importlib.import_module('ros1_driver')
from hardware import SerialTap, bounded

class FakeBoard:
    latest=None
    def __init__(self,port):
        FakeBoard.latest=self; self.moves=[]; self.closed=False; self.enabled=False
    def wait_ready(self): return {}
    def enable_r2(self): self.enabled=True
    def snapshot(self): return {'ready_for_test':True}
    def move(self,*cmd): self.moves.append(cmd)
    def close(self): self.closed=True

class DriverTests(unittest.TestCase):
    def make(self,motion=False,board=FakeBoard):
        params={'~enable_motion':motion}
        rospy.get_param=lambda key,default=None:params.get(key,default)
        self.board_patch=patch.object(driver,'Board',board)
        self.board_patch.start(); self.addCleanup(self.board_patch.stop)
        return driver.Driver()

    def run_ticks(self,d,n):
        clock=[0.0]; ticks=[0]
        def sleep(dt): clock[0]+=dt; ticks[0]+=1
        with patch.object(driver,'monotonic',lambda:clock[0]), \
             patch.object(driver.time,'sleep',sleep), \
             patch.object(rospy,'is_shutdown',lambda:ticks[0]>=n,create=True):
            d.run()

    def test_read_only_never_sends_motion(self):
        d=self.make(False); board=d.board
        m=Twist(); m.linear.x=.1
        d.on_command(m)
        self.run_ticks(d,3)
        self.assertEqual(board.moves,[])
        self.assertFalse(board.enabled)
        self.assertTrue(board.closed)

    def test_stale_commands_become_zero(self):
        d=self.make(True); board=d.board
        d.command=(.08,.2); d.command_time=0.
        self.run_ticks(d,9)
        self.assertIn((.08,.2),board.moves)
        self.assertEqual(board.moves[-1],(0.,0.))
        self.assertTrue(board.closed)

    def test_nan_command_rejected_and_stopped(self):
        d=self.make(True)
        m=Twist(); m.linear.x=math.nan
        d.on_command(m)
        self.assertEqual(d.command,(0.,0.))
        d.stop()

    def test_limits_and_unsupported_axes(self):
        d=self.make(True)
        m=Twist(); m.linear.x=10; m.angular.z=-5
        d.on_command(m)
        self.assertEqual(d.command,(.12,-.3))
        m.linear.y=.1
        d.on_command(m)
        self.assertEqual(d.command,(0.,0.))
        d.stop()

    def test_invalid_telemetry_aborts_without_motion(self):
        class Invalid(FakeBoard):
            def snapshot(self): return {'ready_for_test':False}
        d=self.make(True,Invalid); board=d.board
        with self.assertRaisesRegex(RuntimeError,'Telemetry lost'):
            self.run_ticks(d,3)
        self.assertTrue(board.closed)
        self.assertEqual(board.moves,[])

    def test_startup_failure_closes_port(self):
        class Missing(FakeBoard):
            def wait_ready(self): raise RuntimeError('no hardware data')
        rospy.get_param=lambda key,default=None:default
        with patch.object(driver,'Board',Missing):
            with self.assertRaisesRegex(RuntimeError,'no hardware data'):
                driver.Driver()
        self.assertTrue(FakeBoard.latest.closed)
        self.assertFalse(FakeBoard.latest.enabled)

    def test_serial_tap_only_counts_actual_bytes(self):
        serial=types.SimpleNamespace(read=lambda n:b'abc')
        tap=SerialTap(serial)
        self.assertIsNone(tap.last_rx)
        self.assertEqual(tap.read(3),b'abc')
        self.assertEqual(tap.rx_bytes,3)
        stamp=tap.last_rx
        serial.read=lambda n:b''
        tap.read(3)
        self.assertEqual(tap.last_rx,stamp)

if __name__=='__main__': unittest.main(verbosity=2)
