"""Launch the supplied mirror with configured endpoints and timestamp-checked pose."""
import argparse
import math
import os
from pathlib import Path
import signal
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'vendor_reference' / 'intersection-digital-twin' / 'scripts'))
import ditto_carla_agent as upstream


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', required=True)
    parser.add_argument('--port', type=int, default=2000)
    parser.add_argument('--map', default='Town10HD_Opt')
    parser.add_argument('--ditto', default='http://localhost:8080')
    parser.add_argument('--thing', required=True)
    args = parser.parse_args()
    upstream.CARLA_HOST = args.host
    upstream.CARLA_PORT = args.port
    upstream.CARLA_MAP = args.map
    upstream.DITTO_BASE = args.ditto.rstrip('/') + '/api/2/things/'
    upstream.DITTO_AUTH = (os.environ.get('DITTO_USER', 'ditto'), os.environ.get('DITTO_PASSWORD', ''))
    upstream.DEAD_RECKON = False
    original = upstream.parse_pose

    def fresh_pose(thing):
        value = thing.get('features', {}).get('pose', {}).get('properties', {})
        stamp = value.get('t')
        if not isinstance(stamp, (int, float)) or not math.isfinite(stamp) or not -.25 <= time.time()-stamp <= 2:
            return {}, ['fresh pose timestamp']
        return original(thing)

    upstream.parse_pose = fresh_pose
    for key in ('SIGBREAK', 'SIGTERM'):
        if hasattr(signal, key):
            signal.signal(getattr(signal, key), upstream._raise_keyboard_interrupt)
    try:
        upstream.DigitalTwinAgent(args.thing).run()
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
