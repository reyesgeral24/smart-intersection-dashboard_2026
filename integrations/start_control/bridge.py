#!/usr/bin/env python3
"""Laptop bridge: SSH/ROS1 -> KUKSA readback -> dedicated Ditto feature."""
import argparse
import json
import logging
import math
import os
import re
import shlex
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import quote

LOG = logging.getLogger('rosmaster')


def validate_config(cfg):
    if not re.fullmatch(r'[A-Za-z0-9_.-]+@[A-Za-z0-9_.-]+', cfg['ssh_target']):
        raise ValueError('Invalid ssh_target')
    if not re.fullmatch(r'/[A-Za-z0-9_/.-]+', cfg['remote_scripts']):
        raise ValueError('Invalid remote_scripts')
    if not re.fullmatch(r'/dev/[A-Za-z0-9_/.-]+', cfg['serial_port']):
        raise ValueError('Invalid serial_port')
    stale = cfg['stale_after_s']
    if not isinstance(stale, (int, float)) or not math.isfinite(stale) or not 0.5 <= stale <= 10:
        raise ValueError('stale_after_s must be 0.5 to 10 seconds')
    if cfg['kuksa_transport'] not in ('insecure', 'tls'):
        raise ValueError('Unknown KUKSA transport')
    if cfg['kuksa_transport'] == 'tls' and not cfg.get('kuksa_ca_file'):
        raise ValueError('TLS requires kuksa_ca_file; no insecure fallback')


def remote_command(cfg, enable_motion=False):
    parts = ['bash', cfg['remote_scripts'] + '/automation/robot_session.sh',
             '--port', cfg['serial_port']]
    if cfg.get('takeover_original'):
        parts.append('--takeover-original')
    if enable_motion:
        parts.append('--enable-motion')
    return ' '.join(shlex.quote(x) for x in parts)


class Latest:
    def __init__(self):
        self.lock = threading.Lock()
        self.item = None
        self.eof = threading.Event()

    def read(self, stream):
        try:
            for line in stream:
                try:
                    data = json.loads(line)
                    if (isinstance(data, dict) and data.get('schema') == 'rosmaster.telemetry.v1'
                            and isinstance(data.get('session_id'), str)
                            and isinstance(data.get('sequence'), int)
                            and isinstance(data.get('valid'), bool)):
                        with self.lock:
                            self.item = (data, time.monotonic(), time.time())
                    else:
                        LOG.warning('Ignored unexpected SSH output')
                except (ValueError, TypeError):
                    LOG.warning('Ignored non-JSON SSH output')
        finally:
            self.eof.set()

    def snapshot(self, stale_after, eof=False):
        with self.lock:
            item = self.item
        if item is None:
            return None
        data, received, received_wall = item
        age = time.monotonic() - received
        out = dict(data)
        out['valid'] = bool(data['valid'] and age <= stale_after and not eof)
        if not out['valid']:
            out['telemetry'] = None
        out['transport'] = {'received_wall_time_s': received_wall,
                            'message_age_s': age, 'max_age_s': stale_after,
                            'valid_until_wall_time_s': received_wall + stale_after,
                            'ssh_connected': not eof,
                            'cross_machine_latency_verified': False}
        return out, received


class Sinks:
    def __init__(self, cfg):
        import requests
        from kuksa_client.grpc import VSSClient
        self.cfg = cfg
        token = os.environ.get(cfg.get('kuksa_token_env', 'KUKSA_TOKEN'))
        ca = Path(cfg['kuksa_ca_file']) if cfg['kuksa_transport'] == 'tls' else None
        self.client = VSSClient(cfg['kuksa_host'], int(cfg['kuksa_port']), token=token,
                                root_certificates=ca, ensure_startup_connection=False)
        self.http = requests.Session()
        self.http.auth = (cfg['ditto_user'], os.environ[cfg['ditto_password_env']])
        self.thing_url = cfg['ditto_url'].rstrip('/') + '/api/2/things/' + quote(cfg['ditto_thing_id'], safe='')
        self.feature_url = self.thing_url + '/features/' + quote(cfg['ditto_feature'], safe='')
        self.client.connect()

    def preflight(self):
        from kuksa_client.grpc import DataType
        path = self.cfg['kuksa_path']
        meta = self.client.get_metadata([path], timeout=3)
        if path not in meta or meta[path].data_type != DataType.STRING:
            raise RuntimeError('Register a dedicated STRING sensor at ' + path + '; see README.')
        response = self.http.get(self.thing_url, timeout=3)
        response.raise_for_status()
        # Do not silently create a Thing with an unknown policy or overwrite existing features.

    def publish(self, payload, source_received=None):
        from kuksa_client.grpc import Datapoint
        path = self.cfg['kuksa_path']
        encoded = json.dumps(payload, allow_nan=False, sort_keys=True, separators=(',', ':'))
        self.client.set_current_values({path: Datapoint(encoded)}, timeout=3)
        dp = self.client.get_current_values([path], timeout=3).get(path)
        if dp is None or dp.value != encoded:
            raise RuntimeError('KUKSA readback mismatch; refusing to send a different sample to Ditto.')
        if (payload['valid'] and source_received is not None
                and time.monotonic() - source_received > self.cfg['stale_after_s']):
            raise RuntimeError('Sample expired during KUKSA transfer; waiting for current data.')
        # The value written to Ditto is decoded from KUKSA, not a bypass from ROS.
        response = self.http.put(self.feature_url,
                                 json={'properties': json.loads(dp.value)}, timeout=3)
        response.raise_for_status()

    def close(self):
        self.client.disconnect()
        self.http.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', default='config.json')
    parser.add_argument('--robot-only', action='store_true')
    parser.add_argument('--enable-motion', action='store_true')
    args = parser.parse_args()
    cfg = json.loads(Path(args.config).read_text())
    validate_config(cfg)
    if not args.robot_only and not os.environ.get(cfg['ditto_password_env']):
        raise RuntimeError('Set the Ditto password environment variable, or use Start.ps1.')
    sinks = None if args.robot_only else Sinks(cfg)
    proc = None
    latest = Latest()
    last = None
    log_dir = Path(__file__).resolve().parent / 'logs'
    log_dir.mkdir(exist_ok=True)
    log_path = log_dir / ('telemetry_' + time.strftime('%Y%m%d_%H%M%S') + '_' + bridge_session[:8] + '.jsonl')
    log_file = log_path.open('x', encoding='utf-8', buffering=1)
    try:
        if sinks:
            sinks.preflight()
            LOG.info('KUKSA signal and Ditto Thing verified; starting robot session.')
        else:
            LOG.info('Starting robot and ROS1 only; pipeline forwarding is disabled.')
        LOG.info('Motion enabled: %s. Local telemetry log: %s', args.enable_motion, log_path)
        # No remote TTY: closing SSH delivers EOF to the session-monitor in robot_session.sh.
        proc = subprocess.Popen(['ssh', '-T', '-o', 'ServerAliveInterval=5',
                                 '-o', 'ServerAliveCountMax=2',
                                 cfg['ssh_target'], remote_command(cfg, args.enable_motion)],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
        threading.Thread(target=latest.read, args=(proc.stdout,), daemon=True).start()
        last_log = 0
        while True:
            eof = latest.eof.is_set()
            snapshot = latest.snapshot(cfg['stale_after_s'], eof=eof)
            if snapshot:
                payload, received = snapshot
                # A laptop bridge session ID also invalidates values left by a prior run.
                payload['bridge_session_id'] = bridge_session
                if last is None or (payload['session_id'], payload['sequence']) != (last['session_id'], last['sequence']):
                    log_file.write(json.dumps(payload, allow_nan=False) + '\n')
                last = payload
                try:
                    if sinks:
                        sinks.publish(payload, received)
                    if time.monotonic() - last_log > 5:
                        if sinks:
                            LOG.info('KUKSA -> Ditto updated: seq=%s valid=%s', payload['sequence'], payload['valid'])
                        else:
                            telemetry = payload.get('telemetry') or {}
                            LOG.info('ROS1 data: valid=%s battery_v=%s motion_enabled=%s',
                                     payload['valid'], telemetry.get('battery_v'), telemetry.get('motion_enabled'))
                        last_log = time.monotonic()
                except Exception as exc:
                    LOG.error('Pipeline write failed (%s); retrying with newest data.', type(exc).__name__)
                    # Channel reconnect is automatic in gRPC. Never replay a backlog.
                    time.sleep(1)
            if eof:
                code = proc.wait(timeout=3)
                raise RuntimeError('SSH/robot session ended (code {}).'.format(code))
            time.sleep(0.2)
    finally:
        if proc is not None and proc.poll() is None:
            # Closing SSH input allows the remote monitor to stop owned components.
            try:
                proc.stdin.close()
            except OSError:
                pass
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
        if last is not None and sinks:
            last = dict(last, valid=False, telemetry=None, stopped=True)
            try:
                sinks.publish(last)
            except Exception:
                LOG.warning('Could not publish final invalid state; consumers must enforce expiry.')
        if sinks:
            sinks.close()
        log_file.close()


bridge_session = str(uuid.uuid4())
if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(levelname)s: %(message)s')
    try:
        main()
    except KeyboardInterrupt:
        LOG.info('Stopped.')
    except Exception as exc:
        LOG.error('%s: %s', type(exc).__name__, exc)
        sys.exit(1)
