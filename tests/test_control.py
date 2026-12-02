import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from robot_agents.managed import protocol
from smart_intersection.app import ROOT, create_app
from smart_intersection.results import proximity
from smart_intersection.robots import Robot, bundle
from smart_intersection.scenarios import Scenarios
from smart_intersection.ssh import PosixSSH


class FakeRobot(Robot):
    def __init__(self, name, cfg):
        super().__init__(name, cfg)
        self.remote = {}
        self.operations = []

    def start(self):
        self.state = 'connected'
        self.telemetry = ({'valid': True, 'telemetry': {}}, time.monotonic(), time.time())

    def rpc(self, op, plan=None):
        self.operations.append(op)
        if op in ('arm', 'halt', 'stop'):
            return {}
        key = plan['scenario']
        if op == 'deploy':
            self.remote[key] = protocol.encode(plan)
        if self.remote.get(key) != protocol.encode(plan):
            raise RuntimeError('Remote configuration differs')
        return {'sha256': protocol.digest(plan), 'stage_index': 0}


class ControlTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.robots = {}

        def factory(name, cfg):
            robot = FakeRobot(name, cfg)
            self.robots[name] = robot
            return robot

        self.client = TestClient(create_app(ROOT, Path(directory.name), factory))
        self.headers = {'x-control-token': self.client.get('/api/control/session').json()['token']}
        self.robot = self.robots['rosmaster_1']
        self.scenario = 'safe_left_turn'
        self.base = '/api/control/scenarios/' + self.scenario

    def action(self, operation, **data):
        return self.client.post(self.base + '/' + operation, json=data, headers=self.headers)

    def robot_action(self, operation, robot='rosmaster_1', **data):
        return self.client.post(f'/api/robots/{robot}/{operation}', json=data, headers=self.headers)

    def save(self, **data):
        return self.client.put(self.base, json=data, headers=self.headers)

    def configure(self):
        self.assertEqual(self.robot_action('start').status_code, 200)
        self.assertEqual(self.save(linear_speed_mps=.10, turn_rate_radps=.30).status_code, 200)
        self.assertEqual(self.action('deploy').status_code, 200)
        self.assertEqual(self.action('verify').status_code, 200)

    def test_fresh_install_and_access_guard(self):
        status = self.client.get('/api/status').json()
        self.assertTrue(all(robot['state'] == 'stopped' for robot in status['robots']))
        self.assertFalse(self.client.get('/api/health').json()['automatic_movement'])
        self.assertEqual(self.client.post('/api/robots/rosmaster_1/start', json={}).status_code, 403)
        self.assertEqual(self.client.get('/api/status', headers={'host': 'invalid.example'}).status_code, 400)

    def test_saved_values_reach_correct_robot_and_require_operator(self):
        self.configure()
        actual = json.loads(self.robot.remote[self.scenario])
        self.assertEqual(actual['robot'], 'rosmaster_1')
        self.assertEqual(actual['stages'][0][1], .10)
        self.assertAlmostEqual(actual['stages'][0][3], 12.8)
        self.assertFalse(self.robots['rosmaster_2'].remote)
        self.assertEqual(self.action('begin', robot=self.robot.name).status_code, 409)
        self.assertEqual(self.robot_action('enable_motion', authorized=True).status_code, 200)
        data = self.action('begin', robot=self.robot.name, authorized=True)
        self.assertEqual(data.status_code, 200)
        key = data.json()['operator_key']
        self.assertNotIn('next', self.robot.operations)
        self.assertEqual(self.action('next', robot=self.robot.name, authorized=True, operator_key='bad').status_code, 409)
        self.assertEqual(self.action('next', robot=self.robot.name, authorized=True, operator_key=key).status_code, 200)
        self.assertEqual(self.robot_action('stop_scenario').status_code, 200)
        self.assertIn('stage_started', self.client.get('/api/results.csv').text)

    def test_save_and_reconnect_invalidate_remote_verification(self):
        self.configure()
        self.robot.verify_generation += 1
        self.assertEqual(self.action('begin', robot=self.robot.name, authorized=True).status_code, 409)
        self.assertEqual(self.action('verify').status_code, 200)
        self.assertEqual(self.save(approach_m=1.1).status_code, 200)
        self.assertEqual(self.action('verify').status_code, 409)
        self.assertFalse(self.client.get(self.base).json()['verified'][self.robot.name])

    def test_tamper_blocks_begin_and_next(self):
        self.configure()
        self.robot_action('enable_motion', authorized=True)
        self.robot.remote[self.scenario] = b'different'
        self.assertEqual(self.action('begin', robot=self.robot.name, authorized=True).status_code, 409)
        self.action('deploy')
        self.action('verify')
        run = self.action('begin', robot=self.robot.name, authorized=True)
        self.assertEqual(run.status_code, 200)
        self.robot.remote[self.scenario] = b'different'
        next_stage = self.action('next', robot=self.robot.name, authorized=True,
                                 operator_key=run.json()['operator_key'])
        self.assertEqual(next_stage.status_code, 409)

    def test_limits_and_geometry(self):
        self.assertEqual(self.save(linear_speed_mps=True).status_code, 422)
        self.assertEqual(self.save(approach_m=2.01).status_code, 422)
        self.assertEqual(self.save(linear_speed_mps=.10, turn_rate_radps=.20).status_code, 422)
        self.assertEqual(self.save(linear_speed_mps=.01).status_code, 422)
        self.robot_action('start')
        self.assertEqual(self.action('deploy').status_code, 422)
        for name in ('occluded_left_turn', 'unsafe_left_turn'):
            self.assertIn('Measure', self.client.get('/api/control/scenarios/' + name).json()['geometry_error'])

    def test_stale_telemetry_blocks_start(self):
        self.configure()
        self.robot.telemetry = ({'valid': True}, time.monotonic()-2, time.time()-2)
        self.assertEqual(self.action('begin', robot=self.robot.name, authorized=True).status_code, 409)

    def test_unsafe_requires_robot_one_to_approach_first(self):
        self.scenario = 'unsafe_left_turn'
        self.base = '/api/control/scenarios/' + self.scenario
        self.robot_action('start')
        self.robot_action('start', 'rosmaster_2')
        self.assertEqual(self.save(linear_speed_mps=.10, car2_speed_mps=.10,
                                   car2_start_pad='Measured oncoming origin').status_code, 200)
        self.assertEqual(self.action('deploy').status_code, 200)
        self.assertEqual(self.action('verify').status_code, 200)
        self.robot_action('enable_motion', 'rosmaster_2', authorized=True)
        response = self.action('begin', robot='rosmaster_2', authorized=True)
        self.assertIn('approach', response.json()['detail'])
        self.assertEqual(len(json.loads(self.robot.remote[self.scenario])['stages']), 1)
        self.assertEqual(len(json.loads(self.robots['rosmaster_2'].remote[self.scenario])['stages']), 2)

    def test_advisory_track_log(self):
        with patch.dict(os.environ, {'SI_INGEST_TOKEN': 'test-secret'}):
            def submit(robot, **overrides):
                track = dict(source='simulation', timestamp=time.time(), frame='lab',
                             x=0, y=0, vx=1, vy=0, radius=.1,
                             synchronized_clock=True, **overrides)
                return self.client.post('/api/ai/tracks/' + robot, json=track,
                                        headers={'x-ingest-token': 'test-secret'})
            self.assertEqual(submit('rosmaster_1').json()['status'], 'waiting_for_paired_tracks')
            metrics = submit('rosmaster_2').json()
            self.assertTrue(metrics['risk'])
            self.assertEqual(metrics['source'], 'simulation')
            self.assertEqual(submit('rosmaster_2', occluded=True).json()['status'], 'unavailable')
            log = self.client.get('/api/results.csv').text
            for name in ('track_latency', 'risk_assessment', 'occlusion_observed'):
                self.assertIn(name, log)


class PosixSSHTests(unittest.TestCase):
    def test_failed_connection_keeps_the_attempted_address_and_ssh_error(self):
        class FailedTransport:
            def open(self, *_args):
                raise RuntimeError('OpenSSH exited before session: Connection timed out')

        robot = Robot('rosmaster_1', {})
        robot.terminal = FailedTransport()
        robot.wanted.set()

        robot.connect_interactive('192.168.0.100', None, False)

        self.assertEqual(robot.ssh_address, '192.168.0.100')
        self.assertIn('Connection timed out', robot.detail)

    def test_registration_restores_address_and_identity(self):
        with tempfile.TemporaryDirectory() as temp:
            transport = PosixSSH(
                'rosmaster_1', Path(temp), 'jetson@192.168.0.100', ''
            )
            self.assertEqual(transport.resolve(), '192.168.0.100')
            self.assertEqual(transport.identity(), (None, ''))

            transport._save_registration('a' * 32, 'board-serial', '192.168.0.105')

            self.assertTrue(transport.registered())
            self.assertEqual(transport.resolve(), '192.168.0.105')
            self.assertEqual(transport.identity(), ('a' * 32, 'board-serial'))

    def test_rejects_ssh_options_in_address_before_network_access(self):
        with tempfile.TemporaryDirectory() as temp:
            transport = PosixSSH('rosmaster_1', Path(temp))
            with patch('smart_intersection.ssh.socket.socket') as create_socket:
                for address in ('-oProxyCommand=malicious', '192.168.0.999'):
                    with self.subTest(address=address), self.assertRaisesRegex(
                            ValueError, 'valid Jetson SSH username'):
                        transport.open(
                            threading.Event(), b'payload', ('deploy', 'session'),
                            address=address,
                        )
                create_socket.assert_not_called()

    def test_pairing_uses_strict_host_keys_and_registers_remote_identity(self):
        class Channel:
            def __init__(self):
                self.sent = b''

            def settimeout(self, _timeout):
                pass

            def makefile(self, mode, **_kwargs):
                if mode == 'rb':
                    return io.BytesIO(json.dumps(['c' * 64, 'a' * 32, 'board-serial']).encode() + b'\n')
                return io.StringIO()

            def sendall(self, payload):
                self.sent += payload

            def close(self):
                pass

        class Listener:
            def __init__(self):
                self.channel = Channel()

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                pass

            def bind(self, _address):
                pass

            def listen(self):
                pass

            def settimeout(self, _timeout):
                pass

            def getsockname(self):
                return ('127.0.0.1', 12345)

            def accept(self):
                return self.channel, ('127.0.0.1', 54321)

        class Process:
            stderr = ()

            def poll(self):
                return None

        with tempfile.TemporaryDirectory() as temp:
            transport = PosixSSH('rosmaster_1', Path(temp), 'jetson@192.168.0.100')
            listener = Listener()
            process = Process()
            with patch('smart_intersection.ssh.socket.socket', return_value=listener), \
                    patch('smart_intersection.ssh.subprocess.Popen', return_value=process) as popen, \
                    patch('smart_intersection.ssh.secrets.token_hex', return_value='c' * 64):
                wanted = threading.Event()
                wanted.set()
                address, session = transport.open(
                    wanted, b'package', ('deploy', 'session')
                )

            arguments = popen.call_args.args[0]
            self.assertEqual(address, '192.168.0.100')
            self.assertIsNotNone(session)
            self.assertIn('BatchMode=yes', arguments)
            self.assertIn('StrictHostKeyChecking=yes', arguments)
            self.assertEqual(arguments[-2], 'jetson@192.168.0.100')
            self.assertEqual(listener.channel.sent, b'package')
            self.assertEqual(transport.identity(), ('a' * 32, 'board-serial'))

    @unittest.skipUnless(os.name == 'posix', 'POSIX OpenSSH pairing')
    def test_linux_status_exposes_pairing_and_start_uses_browser_address(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch('smart_intersection.app.config', return_value={}):
                app = create_app(ROOT, Path(temp))
                with patch.object(Robot, 'start_interactive') as start:
                    with TestClient(app) as client:
                        token = client.get('/api/control/session').json()['token']
                        robots = client.get('/api/status').json()['robots']
                        self.assertTrue(robots[0]['terminal'])
                        self.assertFalse(robots[0]['registered'])
                        response = client.post(
                            '/api/robots/rosmaster_1/start',
                            json={'address': '192.168.0.100'},
                            headers={'x-control-token': token},
                        )
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(start.call_args.args[0], '192.168.0.100')


class PackageTests(unittest.TestCase):
    def test_independent_bundles_preserve_pair(self):
        revisions = set()
        for robot in protocol.ROBOTS:
            revision, payload = bundle(robot)
            revisions.add(revision)
            with tarfile.open(fileobj=io.BytesIO(payload)) as tgz:
                source = tgz.extractfile('movement_test.py').read()
                self.assertIn(b'S6' if robot == protocol.ROBOTS[0] else b'segment A', source)
                self.assertIn('MANIFEST.sha256', tgz.getnames())
        self.assertEqual(len(revisions), 2)

    @unittest.skipUnless(os.name == 'posix' and Path('/etc/machine-id').exists(), 'Linux shell deployment')
    def test_shell_upload_update_and_wrong_machine(self):
        with tempfile.TemporaryDirectory() as scratch:
            home = Path(scratch)
            robot = Robot('rosmaster_1', {'machine_id': Path('/etc/machine-id').read_text().strip()})
            shell = home / 'ssh-test'
            shell.write_text(
                '#!/usr/bin/env python3\n'
                'import os, shlex, sys\n'
                'base = chr(34) + "$HOME/.smart-intersection" + chr(34)\n'
                'command = sys.argv[-1].replace(base, shlex.quote(os.environ["SI_TEST_REMOTE"]))\n'
                'os.execvp("bash", ["bash", "-c", command])\n'
            )
            shell.chmod(0o700)
            remote_dir = str(home / '.smart-intersection')
            with patch.dict(os.environ, {'SI_TEST_REMOTE': remote_dir}), patch.object(robot, 'ssh', lambda: [str(shell)]):
                first = robot.deploy_code()
                remote = home / '.smart-intersection' / first
                self.assertTrue((remote / 'stage.py').is_file())
                self.assertEqual(first, robot.deploy_code())
                (remote / 'stage.py').write_text('corrupted')
                with self.assertRaises(RuntimeError):
                    robot.deploy_code()
                robot.name = 'rosmaster_2'
                updated = robot.deploy_code()
                self.assertNotEqual(first, updated)
                self.assertTrue((home / '.smart-intersection' / updated / 'stage.py').is_file())
                robot.cfg['machine_id'] = '0' * 32
                with self.assertRaisesRegex(RuntimeError, 'identity mismatch'):
                    robot.deploy_code()

    def test_ttc_alignment_and_no_collision(self):
        a = dict(frame='lab', timestamp=0, x=0, y=0, vx=1, vy=0, radius=.1)
        b = dict(a, x=1, vx=0)
        self.assertAlmostEqual(proximity(a, b)['ttc_s'], .8)
        self.assertAlmostEqual(proximity(a, dict(b, timestamp=.1))['ttc_s'], .7)
        self.assertIsNone(proximity(a, dict(b, y=1))['ttc_s'])
        self.assertIsNone(proximity(a, dict(b, frame='other')))
