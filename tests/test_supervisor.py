import contextlib
import importlib.util
from pathlib import Path
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch

from robot_agents.managed import protocol
from smart_intersection.app import ROOT
from smart_intersection.scenarios import Scenarios

spec = importlib.util.spec_from_file_location('si_supervisor', ROOT / 'robot_agents/managed/supervisor.py')
supervisor = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules, {'protocol': protocol}):
    spec.loader.exec_module(supervisor)


class SupervisorTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        runtime = Path(self.directory.name)
        args = types.SimpleNamespace(robot='rosmaster_1', linear=.16, angular=.48, python='test')
        with patch.object(supervisor.Path, 'home', return_value=runtime):
            self.session = supervisor.Session(args, runtime)
        self.session.latest = ({'valid': True}, time.monotonic())
        self.plan = Scenarios(ROOT, runtime).plans('safe_left_turn')['rosmaster_1']

    def cmd(self, op, plan=None):
        return self.session.command({'op': op, 'plan': plan if plan is not None else self.plan})

    def test_no_stage_until_arm_begin_and_next(self):
        self.cmd('deploy')
        with self.assertRaises(RuntimeError):
            self.cmd('begin')
        self.cmd('arm')
        self.cmd('begin')
        self.assertFalse(self.session.gate.exists())
        with patch.object(self.session, 'spawn', return_value=object()) as spawn:
            self.cmd('next')
            self.assertTrue(self.session.gate.exists())
            self.assertIn('Approach stop line', spawn.call_args.args[0][-1])
        with patch.object(supervisor, 'terminate') as stop:
            self.cmd('halt')
            self.assertEqual(stop.call_count, 1)
        self.assertFalse(self.session.gate.exists())
        self.assertFalse(self.session.armed)

    def test_remote_identity_revision_and_stale_telemetry(self):
        with self.assertRaises(ValueError):
            self.cmd('deploy', dict(self.plan, robot='rosmaster_2'))
        self.cmd('deploy')
        self.assertEqual(self.cmd('verify')['sha256'], protocol.digest(self.plan))
        path = self.session.store / 'safe_left_turn.json'
        path.write_bytes(path.read_bytes() + b' ')
        with self.assertRaises(ValueError):
            self.cmd('verify')
        self.session.latest = ({'valid': True}, time.monotonic()-1)
        with self.assertRaises(RuntimeError):
            self.cmd('arm')
        self.session.heartbeat -= 2
        with self.assertRaisesRegex(RuntimeError, 'heartbeat expired'):
            self.session.live()
