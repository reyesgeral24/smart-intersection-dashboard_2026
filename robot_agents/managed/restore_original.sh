#!/usr/bin/env bash
set -e
# With the robot stationary and the managed session stopped, supply its verified serial path.
exec /usr/bin/python3 - "$@" <<'PY'
import fcntl
import json
import os
import subprocess
import sys
from pathlib import Path

if len(sys.argv) != 2 or not sys.argv[1].startswith('/dev/'):
    raise SystemExit('Usage: bash restore_original.sh /dev/serial/by-id/DEVICE')
home = Path.home()
lock = (home / '.smart-intersection' / 'session.lock').open('a')
fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
port = os.path.realpath(sys.argv[1])
if not os.path.exists(port):
    raise SystemExit('The selected serial device is unavailable.')
check = subprocess.run(['fuser', port], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
if check.returncode != 1 or check.stdout.strip() or check.stderr.strip():
    raise SystemExit('Serial ownership check failed or the device is occupied.')
record = home / 'rosmaster_original_restore.json'
rows = json.loads(record.read_text())
expected = str(home / 'Rosmaster/rosmaster/rosmaster_main.py')
if len(rows) != 1 or len(rows[0]['argv']) != 2 or rows[0]['argv'][1] != expected:
    raise SystemExit('Unexpected restore record.')
child = subprocess.Popen(['python3', expected], cwd=rows[0]['cwd'])
try:
    code = child.wait()
finally:
    if child.poll() is None:
        child.terminate()
        child.wait(timeout=5)
if code == 0:
    record.unlink()
raise SystemExit(code)
PY
