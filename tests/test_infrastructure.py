import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from smart_intersection.app import ROOT
from smart_intersection.infrastructure import Infrastructure


class InfrastructureTests(unittest.TestCase):
    def test_compose_reuses_existing_services_and_stops_only_owned(self):
        infra = Infrastructure({'compose_projects': [{'file': 'compose.yml', 'project': 'twin'}]}, {})
        service_config = {'services': {'mqtt': {}, 'ditto': {}}}
        with patch.object(infra, 'compose', side_effect=[json.dumps(service_config), 'mqtt', '',
                                                       'mqtt\nditto', '']) as compose:
            infra.action('start')
            infra.action('stop')
        self.assertEqual(compose.call_args_list[2].args[1:], ('up', '-d', '--no-recreate'))
        self.assertEqual(compose.call_args_list[-1].args[1:], ('stop', 'ditto'))

    def test_port_collision_rejected_before_start(self):
        infra = Infrastructure({'compose_projects': [{'file': 'compose.yml', 'project': 'twin'}]}, {})
        with socket.socket() as other:
            other.bind(('127.0.0.1', 0))
            other.listen()
            port = other.getsockname()[1]
            service_config = {'services': {'mqtt': {'ports': [{'host_ip': '127.0.0.1', 'published': str(port)}]}}}
            with patch.object(infra, 'compose', side_effect=[json.dumps(service_config), '']) as compose:
                with self.assertRaisesRegex(RuntimeError, 'unavailable'):
                    infra.action('start')
            self.assertEqual(compose.call_count, 2)

    def test_mqtt_handshake_distinguishes_accept_and_reject(self):
        for answer, okay in ((b'\x20\x02\x00\x00', True), (b'\x20\x02\x00\x05', False)):
            with self.subTest(okay=okay), socket.socket() as server:
                server.bind(('127.0.0.1', 0))
                server.listen()
                observed = []

                def broker():
                    conn, _ = server.accept()
                    with conn, conn.makefile('rb') as data:
                        control, size = data.read(2)
                        observed.append((control, data.read(size)))
                        conn.sendall(answer)
                        observed.append(data.read(2))

                worker = threading.Thread(target=broker, daemon=True)
                worker.start()
                status = Infrastructure.probe('mqtt', {'host': '127.0.0.1', 'port': server.getsockname()[1]})
                worker.join(timeout=3)
                self.assertFalse(worker.is_alive())
                self.assertEqual(status['connected'], okay)
                self.assertEqual(observed[0][0], 16)
                self.assertIn(b'MQTT', observed[0][1])
                self.assertEqual(observed[1], b'\xe0\x00' if okay else b'')

    def test_vss_adds_signals_without_overwriting_existing_tree(self):
        with tempfile.TemporaryDirectory() as scratch:
            original = Path(scratch) / 'base.json'
            copy = Path(scratch) / 'extended.json'
            data = {'Vehicle': {'children': {'Capstone': {'type': 'branch', 'children': {
                'Existing': {'type': 'sensor', 'datatype': 'int32'}}}}}}
            original.write_text(json.dumps(data))
            cmd = [sys.executable, str(ROOT / 'integrations/start_control/merge_vss.py'),
                   str(original), str(copy)]
            subprocess.run(cmd, check=True, capture_output=True)
            self.assertEqual(json.loads(original.read_text()), data)
            children = json.loads(copy.read_text())['Vehicle']['children']['Capstone']['children']
            self.assertEqual(children['Existing']['datatype'], 'int32')
            self.assertEqual(children['Rosmaster1TelemetryJson']['datatype'], 'string')
            self.assertEqual(children['Rosmaster2TelemetryJson']['datatype'], 'string')
            self.assertNotEqual(subprocess.run(cmd, capture_output=True).returncode, 0)
