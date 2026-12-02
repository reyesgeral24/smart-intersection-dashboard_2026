"""OpenSSH transport for managed Jetson sessions. A reconnect starts read-only."""
import hashlib
import io
import json
import os
import queue
import re
import shlex
import subprocess
import tarfile
import threading
import time
import uuid
from pathlib import Path

from robot_agents.managed.protocol import MAX_ANGULAR, MAX_LINEAR, number

ROOT = Path(__file__).resolve().parents[2]
REMOTE_FILES = ('session.sh', 'supervisor.py', 'hardware.py', 'ros1_driver.py',
                'telemetry_export.py', 'stage.py', 'protocol.py', 'restore_original.sh')


def bundle(robot):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode='w') as archive:
        entries = {name: ROOT / 'robot_agents' / 'managed' / name for name in REMOTE_FILES}
        entries['ros1_to_ditto.py'] = ROOT / 'integrations' / 'ros1' / 'ros1_to_ditto.py'
        entries['movement_test.py'] = ROOT / 'robot_agents' / robot / 'movement_test.py'
        manifest = []
        for name, path in entries.items():
            content = path.read_bytes()
            checksum = hashlib.sha256(content).hexdigest()
            manifest.append(checksum + '  ' + name)
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
        checksums = ('\n'.join(manifest) + '\n').encode()
        info = tarfile.TarInfo('MANIFEST.sha256')
        info.size = len(checksums)
        archive.addfile(info, io.BytesIO(checksums))
    return hashlib.sha256(checksums).hexdigest(), stream.getvalue()


class Robot:
    def __init__(self, name, cfg):
        self.name = name
        self.cfg = cfg
        self.terminal = None
        self.ssh_address = ''
        self.usb_check = ''
        self.lock = threading.RLock()
        self.request_lock = threading.Lock()
        self.proc = None
        self.wanted = threading.Event()
        self.thread = None
        self.replies = {}
        self.telemetry = None
        self.serial = ''
        self.pose_bridge = 'Stopped'
        self.state = 'stopped'
        self.detail = ''
        self.armed = False
        self.active = False
        self.stage_index = 0
        self.operator_until = 0
        self.verify_generation = 0
        self.events = []
        self.linear = cfg.get('max_linear_mps', .12)
        self.angular = cfg.get('max_angular_radps', .30)

    def config_valid(self, interactive=False):
        target = self.cfg.get('ssh_target', '')
        machine = self.cfg.get('machine_id', '')
        port = self.cfg.get('serial_device', '')
        overlay = self.cfg.get('ros_overlay', '')
        if not interactive and not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]*@[A-Za-z0-9][A-Za-z0-9_.-]*', target):
            raise ValueError('Set the robot SSH target in config/robots.json')
        if not interactive and not re.fullmatch('[a-f0-9]{32}', machine):
            raise ValueError('Set the verified Jetson machine_id in config/robots.json')
        if port and not re.fullmatch(r'/dev/[A-Za-z0-9_./:+-]+', port):
            raise ValueError('Invalid serial device')
        if overlay and not re.fullmatch(r'/[A-Za-z0-9_/.-]+/setup.bash', overlay):
            raise ValueError('Invalid ROS workspace overlay')
        if not number(self.linear, .01, MAX_LINEAR) or not number(self.angular, .05, MAX_ANGULAR):
            raise ValueError('Invalid robot motion limits')

    def ssh(self):
        return ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
                '-o', 'ConnectTimeout=4', '-o', 'ServerAliveInterval=2',
                '-o', 'ServerAliveCountMax=2', self.cfg['ssh_target']]

    def start(self):
        self.config_valid()
        with self.lock:
            if self.thread and self.thread.is_alive():
                if not self.wanted.is_set():
                    raise RuntimeError('Previous SSH session is stopping')
                return
            self.wanted.set()
            self.thread = threading.Thread(target=self.connect, daemon=True)
            self.thread.start()

    def stop(self):
        self.wanted.clear()
        with self.lock:
            proc = self.proc
            self.armed = self.active = False
            self.verify_generation += 1
            self.state = 'stopping' if proc else 'stopped'
        if proc and proc.stdin:
            try:
                proc.stdin.close()
            except OSError:
                pass
        if self.thread:
            self.thread.join(timeout=6)

    def deployment_command(self, revision, machine):
        base = '"$HOME/.smart-intersection"'
        return (
            'set -e; test "$(cat /etc/machine-id)" = ' + machine +
            ' || { echo "Jetson machine identity mismatch" >&2; exit 1; }; ' +
            'umask 077; mkdir -p ' + base + '; cd ' + base +
            '; if [ -d ' + revision + ' ]; then cat >/dev/null; else '
            'd=$(mktemp -d); trap \'rm -rf "$d"\' EXIT; tar -xf - -C "$d"; '
            '(cd "$d" && sha256sum -c --quiet MANIFEST.sha256); '
            'mv -T "$d" ' + revision + ' || test -d ' + revision +
            '; fi; cd ' + revision +
            '; printf "%s  MANIFEST.sha256\\n" ' + revision +
            ' | sha256sum -c --quiet -; sha256sum -c --quiet MANIFEST.sha256'
        )

    def deploy_code(self):
        revision, payload = bundle(self.name)
        command = self.deployment_command(revision, shlex.quote(self.cfg['machine_id']))
        result = subprocess.run(self.ssh() + [command], input=payload,
                                capture_output=True, timeout=9)
        if result.returncode:
            raise RuntimeError(result.stderr.decode(errors='replace').strip()[-500:] or 'SSH setup failed')
        return revision

    def session_command(self, revision, machine, release=False):
        argv = [self.cfg.get('ros_overlay', ''), self.name, machine,
                self.cfg.get('serial_device', ''), str(self.linear), str(self.angular)]
        if release or self.cfg.get('takeover_original') is True:
            argv.append('--takeover')
        return 'exec bash "$HOME/.smart-intersection/' + revision + '/session.sh" ' + shlex.join(argv)

    def start_interactive(self, address, other_identity, release=False):
        self.config_valid(interactive=True)
        with self.lock:
            if self.thread and self.thread.is_alive():
                raise RuntimeError('An SSH session is already running or stopping')
            self.wanted.set()
            self.state = 'connecting'
            self.serial = ''
            self.usb_check = ''
            self.detail = getattr(
                self.terminal, 'connecting_detail', 'Complete SSH prompts to connect'
            )
            self.thread = threading.Thread(target=self.connect_interactive,
                                           args=(address, other_identity, release), daemon=True)
            self.thread.start()

    def connect_interactive(self, address, other_identity, release):
        try:
            if address:
                with self.lock:
                    self.ssh_address = address
            revision, payload = bundle(self.name)
            marker = '__SMART_INTERSECTION_MACHINE__'
            self.ssh_address, proc = self.terminal.open(
                self.wanted, payload, (self.deployment_command(revision, '"$(cat /etc/machine-id)"'),
                                       self.session_command(revision, marker, release)),
                address, other_identity)
            with self.lock:
                self.proc = proc
            reader = threading.Thread(target=self.read, args=(proc,), daemon=True)
            reader.start()
            try:
                self.heartbeat(proc, reader)
            finally:
                reader.join(timeout=1)
            if self.wanted.is_set() and not self.detail.startswith(('SESSION ERROR:', 'Browser supervision lease expired')):
                code = proc.poll()
                self.detail = 'SSH session closed' if code is None else 'SSH session closed (exit code {})'.format(code)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            if self.wanted.is_set() and not self.detail.startswith('SESSION ERROR:'):
                self.detail = str(exc)
        finally:
            self.wanted.clear()
            self.disconnect()

    def heartbeat(self, proc, reader=None):
        while self.wanted.is_set() and proc.poll() is None and (reader is None or reader.is_alive()):
            if self.active and time.monotonic() > self.operator_until:
                self.detail = 'Browser supervision lease expired'
                break
            self.send({'op': 'heartbeat'})
            time.sleep(.25)

    def connect(self):
        try:
            while self.wanted.is_set():
                self.state = 'connecting'
                try:
                    revision = self.deploy_code()
                    if not self.wanted.is_set():
                        break
                    command = self.session_command(revision, self.cfg['machine_id'])
                    proc = subprocess.Popen(self.ssh() + [command], stdin=subprocess.PIPE,
                                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                            text=True, encoding='utf-8', errors='replace', bufsize=1)
                    with self.lock:
                        self.proc = proc
                    threading.Thread(target=self.read, args=(proc,), daemon=True).start()
                    threading.Thread(target=self.read_errors, args=(proc,), daemon=True).start()
                    self.heartbeat(proc)
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                    self.detail = str(exc)
                finally:
                    self.disconnect()
                for _ in range(12):
                    if not self.wanted.is_set():
                        break
                    time.sleep(.25)
        finally:
            self.state = 'stopped'

    def disconnect(self):
        with self.lock:
            proc, self.proc = self.proc, None
            self.armed = self.active = False
            self.telemetry = None
            self.pose_bridge = 'Stopped'
            self.verify_generation += 1
            self.state = 'reconnecting' if self.wanted.is_set() else 'stopping'
            for reply in self.replies.values():
                try:
                    reply.put_nowait({'error': 'SSH disconnected'})
                except queue.Full:
                    pass
        try:
            if proc:
                self.close_process(proc)
        finally:
            with self.lock:
                if not self.wanted.is_set():
                    self.state = 'stopped'

    @staticmethod
    def close_process(proc):
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()

    def read_errors(self, proc):
        for line in proc.stderr:
            if proc is self.proc and line.strip():
                self.detail = line.strip()[:500]

    def read(self, proc):
        for line in proc.stdout:
            try:
                event = json.loads(line)
            except ValueError:
                if proc is self.proc and line.strip():
                    self.detail = line.strip()[:500]
                continue
            with self.lock:
                if proc is not self.proc:
                    return
                kind = event.get('kind')
                if kind == 'reply':
                    reply = self.replies.pop(event['request_id'], None)
                    if reply:
                        reply.put_nowait(event)
                elif kind == 'telemetry':
                    self.telemetry = (event['payload'], time.monotonic(), time.time())
                elif kind == 'started':
                    self.state = 'connected'
                    self.detail = 'SSH session connected'
                elif kind == 'diagnostics':
                    self.serial = event['serial']
                elif kind == 'usb_check':
                    self.usb_check = event['detail']
                elif kind == 'pose_bridge':
                    self.pose_bridge = event['state']
                elif kind in ('stage_end', 'aborted'):
                    self.events.append(dict(event, received_at=time.time()))
                    self.events = self.events[-20:]
                    self.stage_index = event.get('stage_index', 0)
                    self.active = event.get('active', False)
                    if not self.active:
                        self.armed = False
                    self.detail = event.get('error', 'Stage exited with code ' + str(event.get('returncode')))

    def send(self, message):
        with self.lock:
            if not self.proc or self.proc.poll() is not None:
                raise RuntimeError('SSH session is offline')
            self.proc.stdin.write(json.dumps(message, allow_nan=False) + '\n')
            self.proc.stdin.flush()

    def abort_link(self):
        with self.lock:
            if self.proc and self.proc.stdin:
                try:
                    self.proc.stdin.close()
                except OSError:
                    pass

    def rpc(self, op, plan=None):
        with self.request_lock:
            with self.lock:
                if self.state != 'connected':
                    raise RuntimeError('Robot session is not connected')
                request_id = uuid.uuid4().hex
                reply = self.replies[request_id] = queue.Queue()
            try:
                self.send({'op': op, 'request_id': request_id, 'plan': plan})
                result = reply.get(timeout=4)
                if 'error' in result:
                    raise RuntimeError(result['error'])
                return result
            except (OSError, ValueError, queue.Empty) as exc:
                self.abort_link()
                raise RuntimeError('Jetson did not acknowledge the request. Session is closing.') from exc
            finally:
                with self.lock:
                    self.replies.pop(request_id, None)

    def diagnose(self):
        if self.state == 'connected':
            return self.snapshot()
        if self.terminal:
            if self.terminal.registered():
                self.ssh_address = self.terminal.resolve()
                self.detail = getattr(
                    self.terminal, 'registered_detail',
                    'Known Jetson SSH key found. Use Start to verify the machine and USB.',
                )
            else:
                self.detail = self.terminal.unregistered_detail
            return self.snapshot()
        self.config_valid()
        machine = shlex.quote(self.cfg['machine_id'])
        command = ('test "$(cat /etc/machine-id)" = ' + machine +
                   ' || { echo "Jetson machine identity mismatch" >&2; exit 1; }; '
                   'uname -sr; test -r /opt/ros/melodic/setup.bash && echo "ROS Melodic setup present"; '
                   'for p in /dev/serial/by-id/* /dev/ttyUSB* /dev/ttyACM*; do '
                   '[ -c "$p" ] && ls -l "$p"; done; command -v fuser >/dev/null && echo "fuser present"')
        result = subprocess.run(self.ssh() + [command], capture_output=True,
                                encoding='utf-8', errors='replace', timeout=8)
        self.detail = (result.stdout + result.stderr).strip()[-600:]
        if result.returncode:
            raise RuntimeError(self.detail or 'SSH diagnostics failed')
        return self.snapshot()

    def snapshot(self):
        with self.lock:
            data, received, wall = self.telemetry or ({}, 0, None)
            age = time.monotonic() - received if received else None
            ready = self.state == 'connected' and age is not None and age < 1 and data.get('valid') is True
            return {'id': self.name, 'state': self.state, 'configured': bool(self.cfg.get('ssh_target')),
                    'terminal': self.terminal is not None,
                    'registered': self.terminal.registered() if self.terminal else False,
                    'ssh_address': self.ssh_address, 'usb_check': self.usb_check,
                    'ready': ready, 'armed': self.armed, 'active': self.active,
                    'stage_index': self.stage_index, 'serial': self.serial, 'detail': self.detail,
                    'generation': self.verify_generation, 'pose_bridge': self.pose_bridge, 'telemetry': data.get('telemetry') if ready else None,
                    'sequence': data.get('sequence'), 'received_at': wall, 'age_s': age}
