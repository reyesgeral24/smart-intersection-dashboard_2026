"""Lifecycle management for a configured existing Compose project and local CARLA."""
import base64
import concurrent.futures
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request

from integrations.start_control.bridge import Sinks

ROOT = Path(__file__).resolve().parents[2]
UPSTREAM = ROOT / 'vendor_reference' / 'intersection-digital-twin'


class Infrastructure:
    def __init__(self, cfg, robots):
        self.cfg = cfg
        self.robots = robots
        self.services = {}
        self.owned = {}
        self.processes = {}
        self.errors = {}
        self.progress = {}
        self.stop_event = threading.Event()
        self.lock = threading.Lock()

    def compose(self, command, *args):
        result = subprocess.run(command + list(args), capture_output=True, text=True, timeout=120)
        if result.returncode:
            raise RuntimeError(result.stderr.strip()[-600:] or 'Docker Compose failed')
        return result.stdout.strip()

    @staticmethod
    def check_ports(services, baseline):
        for name, service in services.items():
            if name in baseline:
                continue
            for mapping in service.get('ports', []):
                published = str(mapping.get('published', ''))
                if not published.isdecimal() or mapping.get('protocol', 'tcp') != 'tcp':
                    continue
                host = mapping.get('host_ip') or '0.0.0.0'
                family = socket.AF_INET6 if ':' in host else socket.AF_INET
                try:
                    with socket.socket(family, socket.SOCK_STREAM) as probe:
                        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
                            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                        probe.bind((host, int(published)))
                except OSError as exc:
                    raise RuntimeError('Port {}:{} for {} is unavailable. Reuse the running service or update its mapping.'
                                       .format(host, published, name)) from exc

    def start_compose(self):
        seen = set()
        for entry in self.cfg.get('compose_projects', []):
            path = Path(entry['file'])
            if not path.is_absolute():
                path = ROOT / path
            project = entry['project']
            if project in seen:
                raise ValueError('Only one Compose file may manage project ' + project)
            seen.add(project)
            command = ['docker', 'compose', '--project-name', project, '--file', str(path)]
            config = json.loads(self.compose(command, 'config', '--format', 'json'))
            baseline = set(self.compose(command, 'ps', '--services', '--status', 'running').splitlines())
            service_configs = config.get('services') or {}
            if not service_configs:
                raise RuntimeError('No active Compose services')
            self.check_ports(service_configs, baseline)
            existing = self.owned.setdefault(tuple(command), set())
            try:
                self.compose(command, 'up', '-d', '--no-recreate')
            finally:
                running = set(self.compose(command, 'ps', '--services', '--status', 'running').splitlines())
                existing.update((running - baseline) & service_configs.keys())

    def start_process(self, name, argv, cwd):
        if not argv:
            raise ValueError('Configure ' + name + ' command first')
        if name in self.processes and self.processes[name].poll() is None:
            return
        directory = ROOT / 'logs'
        directory.mkdir(exist_ok=True)
        flags = {'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == 'nt' else {'start_new_session': True}
        with (directory / (name + '.log')).open('ab') as log:
            self.processes[name] = subprocess.Popen(argv, cwd=cwd, stdout=log, stderr=log, **flags)

    def action(self, op):
        with self.lock:
            if op == 'start':
                self.start_compose()
            elif op == 'provision_ditto':
                url = self.cfg.get('ditto', {}).get('base_url', 'http://localhost:8080')
                response = subprocess.run([sys.executable, str(ROOT / 'integrations' / 'provision_ditto.py'),
                                           '--url', url], capture_output=True, text=True, timeout=60)
                if response.returncode:
                    raise RuntimeError(response.stderr.strip()[-500:] or 'Ditto provisioning failed')
            elif op == 'start_carla':
                if self.probe('carla', self.cfg.get('carla', {}))['connected']:
                    return
                self.start_process('carla', self.cfg.get('carla', {}).get('server_command'), ROOT)
            elif op == 'start_mirror':
                carla = self.cfg.get('carla', {})
                if not self.probe('carla', carla)['connected']:
                    raise RuntimeError('CARLA API is unavailable')
                if carla.get('pose_validated') is not True:
                    raise RuntimeError('Calibrate and verify Ditto pose input before launching the mirror')
                thing = carla.get('mirror_thing')
                if thing not in ('vehicle_ml', 'human_vehicle'):
                    raise ValueError('Select vehicle_ml or human_vehicle as mirror_thing')
                self.start_process('mirror', [
                    carla.get('python', sys.executable), str(ROOT / 'integrations' / 'carla_mirror.py'),
                    '--host', carla['host'], '--port', str(carla.get('port', 2000)),
                    '--map', carla.get('map', 'Town10HD_Opt'), '--thing', thing,
                    '--ditto', carla.get('ditto_base', 'http://localhost:8080'),
                ], UPSTREAM)
            elif op == 'stop':
                errors = []
                for name in ('mirror', 'carla'):
                    try:
                        self.stop_process(name)
                    except (OSError, RuntimeError) as exc:
                        errors.append(str(exc))
                for command, services in list(self.owned.items())[::-1]:
                    if services:
                        try:
                            self.compose(list(command), 'stop', *sorted(services))
                            services.clear()
                        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                            errors.append(str(exc))
                if errors:
                    raise RuntimeError('; '.join(errors))
            else:
                raise ValueError('Unknown infrastructure action')

    def stop_process(self, name):
        proc = self.processes.get(name)
        if not proc or proc.poll() is not None:
            return
        try:
            if os.name == 'nt':
                proc.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                os.killpg(proc.pid, signal.SIGINT)
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            if os.name == 'nt':
                subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'],
                               capture_output=True, timeout=6, check=True)
            else:
                os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                if os.name != 'nt':
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.kill()
                proc.wait()

    @staticmethod
    def probe(name, cfg):
        if not cfg:
            return {'connected': False, 'detail': 'Not configured'}
        try:
            if name == 'ditto':
                request = urllib.request.Request(cfg['url'])
                if cfg.get('username'):
                    secret = os.environ[cfg.get('password_env', 'DITTO_PASSWORD')]
                    auth = base64.b64encode((cfg['username'] + ':' + secret).encode()).decode()
                    request.add_header('Authorization', 'Basic ' + auth)
                with urllib.request.urlopen(request, timeout=2) as response:
                    if not 200 <= response.status < 300:
                        raise RuntimeError('HTTP ' + str(response.status))
            elif name == 'mqtt':
                with socket.create_connection((cfg['host'], cfg['port']), timeout=2) as sock:
                    import uuid
                    client_id = ('si-probe-' + uuid.uuid4().hex[:10]).encode()
                    payload = bytes.fromhex('00044d51545404020005') + bytes((0, len(client_id))) + client_id
                    sock.sendall(bytes((16, len(payload))) + payload)
                    with sock.makefile('rb') as response:
                        reply = response.read(4)
                    if reply != b'\x20\x02\x00\x00':
                        raise RuntimeError('MQTT CONNECT was rejected')
                    sock.sendall(b'\xe0\x00')
            elif name == 'carla':
                if not cfg.get('host'):
                    return {'connected': False, 'detail': 'Not configured'}
                check = ('import carla,sys; c=carla.Client(sys.argv[1], int(sys.argv[2])); '
                         'c.set_timeout(2); print(c.get_server_version())')
                result = subprocess.run([cfg.get('python', sys.executable), '-c', check,
                                         cfg['host'], str(cfg.get('port', 2000))],
                                        capture_output=True, text=True, timeout=4)
                if result.returncode:
                    raise RuntimeError(result.stderr.strip().splitlines()[-1] if result.stderr else 'CARLA API failed')
                return {'connected': True, 'detail': 'CARLA server ' + result.stdout.strip()}
            return {'connected': True, 'detail': 'Responding'}
        except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            return {'connected': False, 'detail': str(exc)[:250]}

    def monitor(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            while not self.stop_event.is_set():
                probes = {name: pool.submit(self.probe, name, self.cfg.get(name, {}))
                          for name in ('ditto', 'mqtt', 'carla')}
                self.services = {name: task.result() for name, task in probes.items()}
                self.stop_event.wait(3)

    def pipeline(self, robot_id, cfg):
        sink = None
        seen = None
        try:
            while not self.stop_event.is_set():
                try:
                    if sink is None:
                        sink = Sinks(cfg)
                        sink.preflight()
                        self.progress[robot_id] = 'KUKSA signal and Ditto Thing verified'
                    with self.robots[robot_id].lock:
                        telemetry = self.robots[robot_id].telemetry
                    if telemetry:
                        data, received, wall = telemetry
                        valid = data['valid'] and time.monotonic() - received < cfg['stale_after_s']
                        stamp = (data['session_id'], data['sequence'], valid)
                        if stamp != seen:
                            packet = dict(data, valid=valid, telemetry=data['telemetry'] if valid else None,
                                          transport={'received_wall_time_s': wall,
                                                     'max_age_s': cfg['stale_after_s'],
                                                     'cross_machine_latency_verified': False})
                            sink.publish(packet, received)
                            seen = stamp
                            self.progress[robot_id] = ('KUKSA readback and Ditto write verified, sequence '
                                                       + str(data['sequence']) if valid else 'Telemetry stale')
                    elif seen and seen[2]:
                        self.progress[robot_id] = 'Robot disconnected. Last sample expires by timestamp.'
                    self.stop_event.wait(.4)
                except Exception as exc:
                    self.progress[robot_id] = 'Pipeline error: ' + str(exc)[:220]
                    if sink:
                        sink.close()
                        sink = None
                    self.stop_event.wait(3)
        finally:
            if sink:
                sink.close()

    def start_services_at_launch(self):
        try:
            self.action('start')
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
            self.errors['startup'] = str(exc)[:500]

    def start_monitoring(self):
        if self.cfg.get('start_on_launch') is True:
            threading.Thread(target=self.start_services_at_launch, daemon=True).start()
        threading.Thread(target=self.monitor, daemon=True).start()
        signals, features = set(), set()
        for robot, cfg in self.cfg.get('pipelines', {}).items():
            signal_key = (cfg.get('kuksa_host'), cfg.get('kuksa_port'), cfg.get('kuksa_path'))
            feature_key = (cfg.get('ditto_url'), cfg.get('ditto_thing_id'), cfg.get('ditto_feature'))
            if robot not in self.robots or signal_key in signals or feature_key in features:
                self.progress[robot] = 'Select a unique KUKSA signal and Ditto feature per robot'
                continue
            if cfg.get('kuksa_transport') not in ('tls', 'insecure') or (
                    cfg.get('kuksa_transport') == 'tls' and not cfg.get('kuksa_ca_file')):
                self.progress[robot] = 'Configure the KUKSA transport and CA for TLS'
                continue
            signals.add(signal_key)
            features.add(feature_key)
            threading.Thread(target=self.pipeline, args=(robot, cfg), daemon=True).start()

    def status(self):
        return {'services': self.services, 'pipeline': dict(self.progress), 'errors': dict(self.errors),
                'owned_processes': {name: p.poll() is None for name, p in self.processes.items()}}
