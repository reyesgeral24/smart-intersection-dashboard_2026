#!/usr/bin/env python3
"""Jetson-side session; Python 3.6+, no third-party dependencies."""
import argparse
import collections
import stat
import tempfile
import uuid
import fcntl
import ipaddress
import json
import os
import signal
import subprocess
import sys
import threading
import time
import xmlrpc.client
from pathlib import Path

from protocol import digest, encode, validate

ORIGINAL = str(Path.home() / 'Rosmaster/rosmaster/rosmaster_main.py')


def port_owners(port):
    result = subprocess.run(['fuser', port], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode not in (0, 1) or (result.returncode == 1 and result.stderr.strip()):
        raise RuntimeError('Cannot check USB ownership: ' + result.stderr.decode())
    return [int(x) for x in result.stdout.split()]


def release_original(port, allow):
    owners = port_owners(port)
    if not owners:
        return []
    records = []
    for pid in owners:
        proc = Path('/proc') / str(pid)
        argv = (proc / 'cmdline').read_bytes().rstrip(b'\0').decode().split('\0')
        if (len(argv) != 2 or os.path.basename(argv[0]) != 'python3'
                or argv[1] != ORIGINAL or proc.stat().st_uid != os.getuid()):
            raise RuntimeError('USB owned by another process, PID {}. Inspect it; nothing was stopped.'.format(pid))
        records.append({'pid': pid, 'argv': argv, 'cwd': os.readlink(str(proc / 'cwd'))})
    if not allow:
        raise RuntimeError('Original controller owns USB. Enable takeover_original in config for a stationary robot.')
    record_path = Path.home() / 'rosmaster_original_restore.json'
    try:
        with record_path.open('x') as restore:
            json.dump(records, restore, indent=2)
    except FileExistsError:
        saved = json.loads(record_path.read_text())
        controller = {(tuple(row['argv']), row['cwd']) for row in records}
        if (not isinstance(saved, list) or not saved
                or not all(isinstance(row, dict) and row.get('argv') == records[0]['argv']
                           and isinstance(row.get('cwd'), str) for row in saved)
                or {(tuple(row['argv']), row['cwd']) for row in saved} != controller):
            raise RuntimeError('Existing restore record belongs to a different controller setup.')
    print('Stopping identified original controller; restore data: ' + str(record_path), file=sys.stderr)
    for record in records:
        # Recheck identity immediately before signalling to avoid using a historical PID.
        current = Path('/proc/{}/cmdline'.format(record['pid'])).read_bytes()
        if (current.rstrip(b'\0').decode().split('\0') != record['argv']
                or (Path('/proc') / str(record['pid'])).stat().st_uid != os.getuid()
                or record['pid'] not in port_owners(port)):
            raise RuntimeError('Process changed during takeover; restart after inspection.')
        os.kill(record['pid'], signal.SIGINT)
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
        if not port_owners(port):
            return owners
        time.sleep(0.2)
    raise RuntimeError('USB still occupied or original program restarted itself; refusing to compete.')


def master_ready():
    try:
        import socket
        socket.setdefaulttimeout(1)
        code, _, _ = xmlrpc.client.ServerProxy('http://localhost:11311').getPid('/quickstart')
        return code == 1
    except Exception:
        return False


def serial_device(preferred):
    if preferred:
        candidates = [Path(preferred)]
    else:
        candidates = list(Path('/dev/serial/by-id').glob('*'))
        if not candidates:
            candidates = list(Path('/dev').glob('ttyUSB*')) + list(Path('/dev').glob('ttyACM*'))
    devices = sorted({p.resolve() for p in candidates if p.exists()
                      and stat.S_ISCHR(p.stat().st_mode)})
    if len(devices) != 1:
        raise RuntimeError('Select one verified serial device in robots.json: ' + str(devices))
    return str(devices[0])


def terminate(child):
    if child is None or child.poll() is not None:
        return
    for sig, timeout in ((signal.SIGINT, 2), (signal.SIGTERM, 1), (signal.SIGKILL, 1)):
        try:
            os.killpg(child.pid, sig)
        except ProcessLookupError:
            pass
        try:
            child.wait(timeout=timeout)
            return
        except subprocess.TimeoutExpired:
            continue
    raise RuntimeError('A managed child did not exit')


class Session:
    def __init__(self, args, runtime):
        self.args = args
        self.runtime = runtime
        self.gate = runtime / 'motion'
        self.lease = runtime / 'lease'
        self.topic = '/smart_intersection/s' + uuid.uuid4().hex
        self.children = []
        self.pose_bridge = None
        self.stage = None
        self.stage_deadline = None
        self.stage_end_index = None
        self.active = None
        self.index = 0
        self.armed = False
        self.latest = None
        self.heartbeat = time.monotonic()
        self.commands = collections.deque()
        self.alive = True
        self.store = Path.home() / '.smart-intersection' / args.robot / 'plans'
        self.store.mkdir(parents=True, exist_ok=True)
        self.output_lock = threading.Lock()

    def emit(self, **event):
        with self.output_lock:
            print(json.dumps(event, allow_nan=False), flush=True)

    def read(self):
        try:
            for line in sys.stdin:
                message = json.loads(line)
                if message.get('op') == 'heartbeat':
                    self.heartbeat = time.monotonic()
                elif message.get('op') in ('halt', 'stop', 'shutdown'):
                    self.commands.appendleft(message)
                else:
                    if len(self.commands) > 20:
                        raise RuntimeError('Too many queued commands')
                    self.commands.append(message)
        finally:
            self.alive = False

    def live(self):
        if not self.alive or time.monotonic() - self.heartbeat > 1.5:
            raise RuntimeError('SSH control heartbeat expired')

    def telemetry(self, stream):
        for line in stream:
            try:
                packet = json.loads(line)
            except ValueError:
                continue
            self.latest = (packet, time.monotonic())
            self.emit(kind='telemetry', payload=packet)

    def spawn(self, argv, output=None):
        return subprocess.Popen(argv, stdout=output or sys.stderr, stderr=sys.stderr,
                                stdin=subprocess.DEVNULL, start_new_session=True)

    def boot(self):
        args = self.args
        port = serial_device(args.port)
        self.emit(kind='diagnostics', serial=port, machine_id=args.machine)
        try:
            released = release_original(port, args.takeover)
        except (OSError, RuntimeError) as exc:
            self.emit(kind='usb_check', detail=str(exc))
            raise
        self.emit(kind='usb_check', detail=(
            'Released original controller PID(s): ' + ', '.join(map(str, released))
            if released else 'Port available'))
        if not master_ready():
            core = self.spawn(['roscore'])
            self.children.append(core)
            deadline = time.monotonic() + 15
            while not master_ready():
                self.live()
                if time.monotonic() >= deadline or core.poll() is not None:
                    raise RuntimeError('ROS master failed to start')
                time.sleep(0.2)
        self.live()
        self.lease.touch()
        driver = self.spawn([args.python, '-u', 'ros1_driver.py',
                             '__name:=si_driver_' + self.topic.rsplit('/', 1)[1],
                             '_port:=' + (args.port or port), '_gate:=' + str(self.gate),
                             '_lease:=' + str(self.lease),
                             '_topic_prefix:=' + self.topic,
                             '_max_linear:=' + str(args.linear), '_max_angular:=' + str(args.angular)])
        self.children.append(driver)
        exporter = self.spawn([args.python, '-u', 'telemetry_export.py', args.robot, self.topic],
                              subprocess.PIPE)
        self.children.append(exporter)
        threading.Thread(target=self.telemetry, args=(exporter.stdout,), daemon=True).start()
        self.emit(kind='started')

    def ready(self):
        return bool(self.latest and self.latest[0].get('valid')
                    and time.monotonic() - self.latest[1] < 0.6)

    def disarm(self, cancel=True):
        if self.gate.exists():
            self.gate.unlink()
        if cancel:
            self.armed = False
            self.active = None
            self.index = 0
            child, self.stage = self.stage, None
            terminate(child)

    def plan(self, message):
        plan = message['plan']
        validate(plan, self.args.robot, self.args.linear, self.args.angular)
        return plan, self.store / (plan['scenario'] + '.json')

    def command(self, message):
        op = message['op']
        if op in ('halt', 'stop', 'shutdown'):
            self.disarm()
            if op == 'shutdown':
                self.alive = False
            return {}
        if op == 'stop_pose_bridge':
            terminate(self.pose_bridge)
            self.pose_bridge = None
            self.emit(kind='pose_bridge', state='Stopped')
            return {}
        if op == 'start_pose_bridge':
            if self.pose_bridge and self.pose_bridge.poll() is None:
                return {}
            cfg = message['plan']
            thing = 'vehicle_ml' if self.args.robot == 'rosmaster_1' else 'human_vehicle'
            host, port = cfg.get('host') or 'auto', cfg['port']
            if host == 'auto':
                connection = os.environ.get('SSH_CONNECTION', '').split()
                try:
                    host = str(ipaddress.ip_address(connection[0])) if len(connection) == 4 else None
                except ValueError:
                    host = None
                if not host or ipaddress.ip_address(host).is_loopback:
                    raise RuntimeError('Could not detect the dashboard address from SSH; reconnect the robot')
            if not isinstance(host, str) or type(port) is not int or not 1 <= port <= 65535:
                raise ValueError('Configure a valid MQTT broker address and port')
            argv = [self.args.python, '-u', 'ros1_to_ditto.py', '--robot', self.args.robot,
                    '--thing', thing, '--mqtt-host=' + host, '--mqtt-port=' + str(port),
                    '--topic-prefix=' + self.topic, '--odom-topic=' + cfg.get('odom_topic', '/odom')]
            if cfg.get('pose_validated') is True:
                argv.append('--publish-pose')
            self.pose_bridge = self.spawn(argv)
            self.emit(kind='pose_bridge', state='Started; verify freshness in Ditto')
            return {}
        if op == 'arm':
            if self.active or not self.ready():
                raise RuntimeError('Stop the scenario and wait for valid telemetry before enabling motion')
            self.armed = True
            self.arm_time = time.monotonic()
            return {}
        if op not in ('deploy', 'verify', 'begin', 'next', 'next_after_clearance'):
            raise ValueError('Unknown operation')
        plan, path = self.plan(message)
        sha = digest(plan)
        if op == 'deploy':
            if self.active:
                raise RuntimeError('Stop the active scenario before deployment')
            temporary = path.with_suffix('.tmp')
            temporary.write_bytes(encode(plan))
            os.replace(str(temporary), str(path))
        contents = path.read_bytes()
        if contents != encode(plan):
            raise ValueError('Remote configuration differs from the selected saved revision')
        if op == 'begin':
            if not self.armed or self.active or not self.ready() or not plan['stages']:
                raise RuntimeError('Enable motion and confirm valid telemetry before starting')
            self.active = sha
            self.index = 0
        if op in ('next', 'next_after_clearance'):
            if self.active != sha or not self.armed or self.stage or not self.ready():
                raise RuntimeError('No matching motion-ready stage')
            continuation = (plan['scenario'] == 'unsafe_left_turn'
                            and self.args.robot == 'rosmaster_1' and self.index > 0)
            if continuation != (op == 'next_after_clearance'):
                raise RuntimeError('Unsafe turn stages require confirmed intersection clearance')
            self.live()
            deployed = json.loads(contents.decode('ascii'))
            stages = deployed['stages']
            continuous = (self.args.robot == 'rosmaster_1' and self.index > 0
                          and plan['scenario'] in ('safe_left_turn', 'unsafe_left_turn'))
            continuous |= self.args.robot == 'rosmaster_2' and plan['scenario'] == 'unsafe_left_turn'
            self.stage_end_index = len(stages) if continuous else self.index + 1
            maneuver = stages[self.index:self.stage_end_index]
            self.stage_deadline = time.monotonic() + sum(stage[3] for stage in maneuver) + 4
            self.gate.touch()
            try:
                self.stage = self.spawn([self.args.python, '-u', 'stage.py', self.topic,
                                         json.dumps(maneuver)])
            except Exception:
                self.disarm()
                raise
            self.total = len(deployed['stages'])
        return {'sha256': sha, 'stage_index': self.index}

    def run(self):
        threading.Thread(target=self.read, daemon=True).start()
        try:
            self.boot()
            while self.alive:
                self.live()
                self.lease.touch()
                if self.pose_bridge and self.pose_bridge.poll() is not None:
                    self.emit(kind='pose_bridge', state='Exited with code ' + str(self.pose_bridge.returncode))
                    self.pose_bridge = None
                for child in self.children:
                    code = child.poll()
                    if code is not None:
                        program = child.args[2] if len(child.args) > 2 and child.args[1] == '-u' else child.args[0]
                        if program == 'ros1_driver.py' and code == 2:
                            raise RuntimeError('USB port found, but the motor board sent no data. Check the motor board power and the USB cable to the Jetson, then click Start.')
                        raise RuntimeError('ROS process {} exited (code {})'.format(program, code))
                if self.stage:
                    result = self.stage.poll()
                    if result is not None:
                        self.stage = None
                        self.disarm(cancel=False)
                        self.index = self.stage_end_index
                        end_index = self.index
                        if result or end_index == self.total:
                            self.disarm()
                        self.emit(kind='stage_end', returncode=result, active=bool(self.active),
                                  stage_index=end_index)
                    elif not self.ready() or time.monotonic() > self.stage_deadline:
                        self.disarm()
                        self.emit(kind='aborted', error='Telemetry lost or stage exceeded time limit')
                elif self.armed and (not self.ready() or time.monotonic() - self.arm_time > 120):
                    self.disarm()
                    self.emit(kind='aborted', error='Motion authorization expired or telemetry lost')
                if self.commands:
                    cmd = self.commands.popleft()
                    try:
                        self.emit(kind='reply', request_id=cmd['request_id'], **self.command(cmd))
                    except (OSError, RuntimeError, ValueError, TypeError, KeyError, IndexError) as exc:
                        self.emit(kind='reply', request_id=cmd['request_id'], error=str(exc))
                time.sleep(0.05)
        finally:
            try:
                self.disarm()
            finally:
                for child in [self.pose_bridge] + list(reversed(self.children)):
                    try:
                        terminate(child)
                    except RuntimeError as exc:
                        print(str(exc), file=sys.stderr)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('python')
    parser.add_argument('robot', choices=['rosmaster_1', 'rosmaster_2'])
    parser.add_argument('machine')
    parser.add_argument('port')
    parser.add_argument('linear', type=float)
    parser.add_argument('angular', type=float)
    parser.add_argument('--takeover', action='store_true')
    args = parser.parse_args()
    if Path('/etc/machine-id').read_text().strip() != args.machine:
        raise RuntimeError('Jetson machine identity mismatch')
    home = Path.home() / '.smart-intersection'
    home.mkdir(mode=0o700, exist_ok=True)
    with (home / 'session.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with tempfile.TemporaryDirectory(prefix='si-', dir=str(home)) as temp:
            session = Session(args, Path(temp))
            def stop(signum, frame):
                session.alive = False
            for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                signal.signal(sig, stop)
            session.run()


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print('SESSION ERROR: {}'.format(exc), file=sys.stderr, flush=True)
        sys.exit(1)
