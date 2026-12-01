import concurrent.futures
import io
import json
import os
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import grpc
from kuksa.val.v1 import types_pb2, val_pb2, val_pb2_grpc

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bridge import Latest, Sinks, remote_command, validate_config


class TestVAL(val_pb2_grpc.VALServicer):
    def __init__(self):
        self.value = None
        self.mismatch = False
        self.reject = False

    def Get(self, req, context):
        rows = []
        for entry in req.entries:
            row = types_pb2.DataEntry(path=entry.path, metadata=types_pb2.Metadata(
                data_type=types_pb2.DATA_TYPE_STRING, entry_type=types_pb2.ENTRY_TYPE_SENSOR))
            if self.value is not None:
                row.value.string = 'different' if self.mismatch else self.value
            rows.append(row)
        return val_pb2.GetResponse(entries=rows)

    def Set(self, req, context):
        if self.reject:
            context.abort(grpc.StatusCode.PERMISSION_DENIED, 'write denied')
        for update in req.updates:
            self.value = update.entry.value.string
        return val_pb2.SetResponse()


class Handler(BaseHTTPRequestHandler):
    writes = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"thingId":"org.eclipse.ditto:cart01"}')

    def do_PUT(self):
        data = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.writes.append((self.path, data))
        self.send_response(204)
        self.end_headers()


class PipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.val = TestVAL()
        cls.server = grpc.server(concurrent.futures.ThreadPoolExecutor(max_workers=2))
        val_pb2_grpc.add_VALServicer_to_server(cls.val, cls.server)
        cls.port = cls.server.add_insecure_port('127.0.0.1:0')
        cls.server.start()
        cls.http = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=cls.http.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.stop(0).wait()
        cls.http.shutdown()
        cls.http.server_close()

    def setUp(self):
        self.cfg = json.loads((Path(__file__).resolve().parents[1] / 'config.example.json').read_text())
        self.cfg.update(kuksa_port=self.port, ditto_url='http://127.0.0.1:{}'.format(self.http.server_port))
        os.environ['DITTO_PASSWORD'] = 'test-only'
        self.val.value = None
        self.val.mismatch = self.val.reject = False
        Handler.writes.clear()
        self.sinks = Sinks(self.cfg)
        self.sinks.preflight()

    def tearDown(self):
        self.sinks.close()

    def sample(self):
        return {'schema': 'rosmaster.telemetry.v1', 'session_id': 'test',
                'sequence': 1, 'valid': True, 'telemetry': {'battery_v': 12.2}}

    def test_real_sdk_grpc_to_http_roundtrip(self):
        payload = self.sample()
        self.sinks.publish(payload, time.monotonic())
        self.assertEqual(json.loads(self.val.value), payload)
        self.assertEqual(Handler.writes[0][1], {'properties': payload})
        self.assertTrue(Handler.writes[0][0].endswith('/features/rosmasterTelemetry'))

    def test_no_ditto_write_if_kuksa_readback_differs(self):
        self.val.mismatch = True
        with self.assertRaises(RuntimeError):
            self.sinks.publish(self.sample(), time.monotonic())
        self.assertEqual(Handler.writes, [])

    def test_no_ditto_write_if_broker_rejects(self):
        self.val.reject = True
        with self.assertRaises(Exception):
            self.sinks.publish(self.sample(), time.monotonic())
        self.assertEqual(Handler.writes, [])

    def test_expired_sample_not_forwarded_as_valid(self):
        with self.assertRaises(RuntimeError):
            self.sinks.publish(self.sample(), time.monotonic() - 3)
        self.assertEqual(Handler.writes, [])

    def test_expiry_nulls_telemetry(self):
        latest = Latest()
        latest.item = (self.sample(), time.monotonic() - 3, time.time() - 3)
        data, _ = latest.snapshot(2)
        self.assertFalse(data['valid'])
        self.assertIsNone(data['telemetry'])

    def test_ssh_loss_invalidates_current_sample(self):
        latest = Latest()
        latest.item = (self.sample(), time.monotonic(), time.time())
        data, _ = latest.snapshot(2, eof=True)
        self.assertFalse(data['valid'])
        self.assertIsNone(data['telemetry'])

    def test_invalid_source_does_not_become_valid(self):
        latest = Latest()
        value = dict(self.sample(), valid=False)
        latest.item = (value, time.monotonic(), time.time())
        self.assertFalse(latest.snapshot(2)[0]['valid'])

    def test_command_validation_rejects_shell_injection(self):
        cfg = dict(self.cfg, ssh_target='jetson@host;touch /tmp/bad')
        with self.assertRaises(ValueError):
            validate_config(cfg)
        validate_config(self.cfg)
        self.assertIn('--port /dev/ttyUSB2', remote_command(self.cfg))

    def test_motion_requires_explicit_option(self):
        self.assertNotIn('--enable-motion', remote_command(self.cfg))
        self.assertIn('--enable-motion', remote_command(self.cfg, enable_motion=True))


if __name__ == '__main__':
    unittest.main()
