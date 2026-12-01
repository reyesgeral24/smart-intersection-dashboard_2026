"""Interactive Windows OpenSSH with a loopback-only session channel."""
import concurrent.futures
import hmac
import json
import os
import re
import secrets
import shlex
import socket
import subprocess
import threading

ADDRESSES = tuple(f'192.168.0.{n}' for n in range(100, 107))
MACHINE = re.compile('[a-f0-9]{32}')
BOARD_SERIAL = re.compile('[a-z0-9][a-z0-9_-]{3,63}')
REGISTRATION_LOCK = threading.Lock()

# Executed on the Jetson after native SSH authentication.
BOOTSTRAP = """
import json, os, socket, subprocess, sys
port, token, expected, expected_board, size, deploy, session = sys.argv[1:]
with open('/etc/machine-id') as identity:
    machine = identity.read().strip()
if expected and machine != expected:
    sys.exit('Jetson machine identity mismatch')
board = ''
for path in ('/proc/device-tree/serial-number', '/sys/devices/soc0/serial_number'):
    try:
        with open(path, 'rb') as serial:
            candidate = serial.read(65).strip(b'\\x00\\r\\n ').decode('ascii').lower()
        if candidate and set(candidate) != {'0'}:
            board = candidate
            break
    except (OSError, UnicodeError):
        continue
if expected_board and board != expected_board:
    sys.exit('Jetson hardware identity mismatch')
sock = socket.create_connection(('127.0.0.1', int(port)), timeout=8)
sock.settimeout(None)
sock.sendall((json.dumps([token, machine, board]) + '\\n').encode())
remaining = int(size)
if not remaining:
    sys.exit(0)
with subprocess.Popen(['bash', '-c', deploy], stdin=subprocess.PIPE,
                      stdout=sock.fileno(), stderr=sock.fileno()) as installer:
    while remaining:
        chunk = sock.recv(min(65536, remaining))
        if not chunk:
            sys.exit('Deployment cancelled')
        installer.stdin.write(chunk)
        remaining -= len(chunk)
    installer.stdin.close()
    if installer.wait():
        sys.exit('Deployment failed; see the SSH terminal')
for fd in (0, 1, 2):
    os.dup2(sock.fileno(), fd)
os.execl('/bin/bash', 'bash', '-c', session.replace('__SMART_INTERSECTION_MACHINE__', machine, 1))
"""


def host_keys(output):
    keys = set()
    for line in output.splitlines():
        parts = line.split()
        if len(parts) >= 3 and not line.startswith('#') and parts[1].startswith(('ssh-', 'ecdsa-')):
            keys.add(tuple(parts[1:3]))
    return keys


def scan(address):
    try:
        result = subprocess.run(['ssh-keyscan', '-T', '2', address], capture_output=True,
                                text=True, timeout=5, creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        return set()
    return host_keys(result.stdout)


class TerminalSession:
    def __init__(self, process, channel):
        self.process = process
        self.channel = channel
        self.stdin = channel.makefile('w', encoding='utf-8', newline='\n', buffering=1)
        self.stdout = channel.makefile('r', encoding='utf-8', errors='replace')

    def poll(self):
        return self.process.poll()

    def wait(self, timeout=None):
        try:
            self.channel.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        code = self.process.wait(timeout=timeout)
        try:
            self.channel.shutdown(socket.SHUT_RD)
        except OSError:
            pass
        self.channel.close()
        self.stdout.close()
        return code

    def terminate(self):
        self.process.terminate()

    def kill(self):
        self.process.kill()


class WindowsSSH:
    def __init__(self, name, directory):
        self.name = name
        self.directory = directory
        self.alias = 'smart-intersection-' + name
        self.known_hosts = directory / (name + '.known_hosts')
        self.registration = directory / (name + '.json')

    def registered(self):
        return self.registration.is_file() and self.known_hosts.is_file()

    def identity(self):
        if self.registered():
            saved = json.loads(self.registration.read_text(encoding='utf-8'))
            return saved['machine_id'], saved.get('board_serial', '')
        return None, ''

    def resolve(self):
        trusted = host_keys(self.known_hosts.read_text(encoding='utf-8'))
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(ADDRESSES)) as pool:
            available = list(pool.map(scan, ADDRESSES))
        matches = [address for address, keys in zip(ADDRESSES, available) if trusted & keys]
        if len(matches) != 1:
            raise RuntimeError('Automatic discovery found ' + str(len(matches)) +
                               ' matching Jetsons in .100–.106. Use Start with IP and confirm the robot address.')
        return matches[0]

    def open(self, wanted, payload, commands, address=None, other_identity=None):
        self.directory.mkdir(parents=True, exist_ok=True)
        registered = self.registered()
        if registered:
            expected, expected_board = self.identity()
            if not MACHINE.fullmatch(expected) or (expected_board and not BOARD_SERIAL.fullmatch(expected_board)):
                raise ValueError('Invalid saved Jetson identity')
            if address is None:
                address = self.resolve()
        else:
            expected, expected_board = '', ''
        if address not in ADDRESSES:
            raise ValueError('Select the Jetson IP between 192.168.0.100 and 192.168.0.106')
        token = secrets.token_hex(32)
        host_file = (self.known_hosts if registered else
                     self.directory / (self.name + '-' + token[:12] + '.known_hosts'))
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            listener.settimeout(.25)
            port = listener.getsockname()[1]
            deploy, session = commands
            command = shlex.join(['python3', '-c', BOOTSTRAP, str(port), token, expected, expected_board,
                                  str(len(payload)), deploy, session])
            ssh = ['ssh.exe', '-T', '-o', 'BatchMode=no',
                   '-o', 'ServerAliveInterval=2', '-o', 'ServerAliveCountMax=2',
                   '-o', 'ExitOnForwardFailure=yes', '-o', 'CheckHostIP=no',
                   '-o', 'HostKeyAlias=' + self.alias,
                   '-o', 'UserKnownHostsFile="' + host_file.as_posix() + '"',
                   '-o', 'GlobalKnownHostsFile=NUL',
                   '-o', 'StrictHostKeyChecking=' + ('yes' if registered else 'ask'),
                   '-R', f'127.0.0.1:{port}:127.0.0.1:{port}',
                   f'jetson@{address}', command]
            if not wanted.is_set():
                raise RuntimeError('SSH cancelled')
            process = subprocess.Popen(ssh, creationflags=subprocess.CREATE_NEW_CONSOLE)
            channel = None
            handed_off = False
            try:
                while wanted.is_set() and process.poll() is None:
                    try:
                        channel, _ = listener.accept()
                    except socket.timeout:
                        continue
                    channel.settimeout(2)
                    with channel.makefile('rb') as header:
                        result = json.loads(header.readline(256))
                    if (not isinstance(result, list) or len(result) != 3
                            or not all(isinstance(item, str) for item in result)
                            or not hmac.compare_digest(result[0], token)
                            or not MACHINE.fullmatch(result[1])
                            or (expected and result[1] != expected)):
                        raise RuntimeError('Could not authenticate Jetson session')
                    machine, board = result[1:]
                    if board and not BOARD_SERIAL.fullmatch(board):
                        raise RuntimeError('Jetson provided an invalid hardware serial')
                    if expected_board and board != expected_board:
                        raise RuntimeError('Jetson hardware identity mismatch')
                    with REGISTRATION_LOCK:
                        identity = other_identity() if callable(other_identity) else other_identity
                        other_machine, other_board = identity or (None, '')
                        if board and other_board:
                            if board == other_board:
                                raise RuntimeError('This Jetson is already registered on the other robot card')
                        elif machine == other_machine:
                            raise RuntimeError('Duplicate Ubuntu ID. Reconnect the registered robot using its IP first, '
                                               'then retry this robot. Both Jetsons must expose distinct hardware serials.')
                        if not registered or (board and not expected_board):
                            temporary = self.registration.with_suffix('.tmp')
                            temporary.write_text(json.dumps({'machine_id': machine, 'board_serial': board}), encoding='utf-8')
                            if not registered:
                                os.replace(host_file, self.known_hosts)
                            os.replace(temporary, self.registration)
                    channel.settimeout(8)
                    channel.sendall(payload)
                    channel.settimeout(None)
                    if payload:
                        session_link = TerminalSession(process, channel)
                        handed_off = True
                        return address, session_link
                    return address, None
                if not wanted.is_set():
                    raise RuntimeError('SSH connection cancelled')
                raise RuntimeError('OpenSSH exited before opening a session at ' + address + '. Check the robot network and the SSH window.')
            finally:
                if not registered:
                    host_file.unlink(missing_ok=True)
                if not handed_off:
                    if channel is not None:
                        channel.close()
                    if process.poll() is None:
                        process.terminate()
                        process.wait(timeout=3)
