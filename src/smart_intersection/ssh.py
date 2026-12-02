"""Interactive OpenSSH transports with a loopback-only session channel."""
import concurrent.futures
import hmac
import ipaddress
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
    connecting_detail = 'Complete any SSH prompts in the Windows terminal'
    registered_detail = 'Known Jetson SSH key found. Use Start to verify the machine and USB.'
    unregistered_detail = 'Use Start and enter the current Jetson IP. The SSH terminal verifies the host.'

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


class PosixSSH:
    """Key-based OpenSSH pairing for Linux and macOS."""

    connecting_detail = 'Connecting with the configured SSH key and verified host key'
    registered_detail = 'Known Jetson identity found. Use Start to connect and check USB.'
    username_pattern = re.compile(r'[A-Za-z_][A-Za-z0-9_.-]*\$?')
    host_pattern = re.compile(
        r'(?=.{1,253}\Z)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)'
        r'(?:\.(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?))*\.?'
    )
    unregistered_detail = (
        'Enter the Jetson IP, verify its SSH host key on this computer, then connect again.'
    )

    def __init__(self, name, directory, target='', machine_id=''):
        self.name = name
        self.directory = directory
        self.registration = directory / (name + '.json')
        self.configured_machine = machine_id
        self.username = 'jetson'
        self.default_address = ''
        if isinstance(target, str) and target:
            if '@' in target:
                self.username, self.default_address = target.split('@', 1)
            else:
                self.default_address = target

    def registered(self):
        return self.registration.is_file()

    def identity(self):
        if self.registered():
            saved = json.loads(self.registration.read_text(encoding='utf-8'))
            return saved.get('machine_id'), saved.get('board_serial', '')
        return self.configured_machine or None, ''

    def resolve(self):
        if self.registered():
            saved = json.loads(self.registration.read_text(encoding='utf-8'))
            return saved.get('address', self.default_address)
        return self.default_address

    def _save_registration(self, machine, board, address):
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.directory, 0o700)
        temporary = self.registration.with_suffix('.tmp')
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, 'w', encoding='utf-8') as registration:
            json.dump({'machine_id': machine, 'board_serial': board,
                       'address': address, 'username': self.username}, registration)
            registration.write('\n')
        os.replace(temporary, self.registration)

    @classmethod
    def valid_address(cls, address):
        if not isinstance(address, str):
            return False
        try:
            ipaddress.IPv4Address(address)
            return True
        except ValueError:
            if re.fullmatch(r'[0-9.]+', address):
                return False
            return cls.host_pattern.fullmatch(address) is not None

    def open(self, wanted, payload, commands, address=None, other_identity=None):
        if address is None:
            address = self.resolve()
        if (not self.username_pattern.fullmatch(self.username)
                or not self.valid_address(address)):
            raise ValueError('Enter a valid Jetson SSH username and IP address or hostname')
        expected, expected_board = self.identity()
        if expected and (not isinstance(expected, str) or not MACHINE.fullmatch(expected)):
            raise ValueError('Invalid configured Jetson machine_id')
        if expected_board and (
                not isinstance(expected_board, str) or not BOARD_SERIAL.fullmatch(expected_board)):
            raise ValueError('Invalid saved Jetson hardware identity')

        token = secrets.token_hex(32)
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            listener.settimeout(.25)
            port = listener.getsockname()[1]
            deploy, session = commands
            command = shlex.join([
                'python3', '-c', BOOTSTRAP, str(port), token, expected or '',
                expected_board, str(len(payload)), deploy, session,
            ])
            ssh = [
                'ssh', '-T', '-o', 'BatchMode=yes',
                '-o', 'StrictHostKeyChecking=yes',
                '-o', 'ConnectTimeout=6',
                '-o', 'ServerAliveInterval=2',
                '-o', 'ServerAliveCountMax=2',
                '-o', 'ExitOnForwardFailure=yes',
                '-R', f'127.0.0.1:{port}:127.0.0.1:{port}',
                f'{self.username}@{address}', command,
            ]
            if not wanted.is_set():
                raise RuntimeError('SSH cancelled')
            process = subprocess.Popen(
                ssh, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='replace',
            )
            ssh_errors = []

            def read_errors():
                for line in process.stderr:
                    if line.strip():
                        ssh_errors.append(line.strip()[-500:])
                        del ssh_errors[:-4]

            error_reader = threading.Thread(target=read_errors, daemon=True)
            error_reader.start()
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
                            raise RuntimeError(
                                'Duplicate Ubuntu ID. Both Jetsons must expose distinct hardware serials.'
                            )
                        self._save_registration(machine, board, address)
                    channel.settimeout(8)
                    channel.sendall(payload)
                    channel.settimeout(None)
                    if payload:
                        handed_off = True
                        return address, TerminalSession(process, channel)
                    return address, None
                if not wanted.is_set():
                    raise RuntimeError('SSH connection cancelled')
                error_reader.join(timeout=.2)
                detail = '; '.join(ssh_errors)
                message = 'OpenSSH exited before opening a session at ' + address
                if detail:
                    message += ': ' + detail
                else:
                    message += '. Verify the host key and SSH key access.'
                raise RuntimeError(message)
            finally:
                if not handed_off:
                    if channel is not None:
                        channel.close()
                    if process.poll() is None:
                        process.terminate()
                        try:
                            process.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait()
