"""Create missing upstream policy, Things and MQTT connection without releasing a gate."""
import argparse
import json
import os
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from base64 import b64encode

CONFIG = Path(__file__).resolve().parents[1] / 'vendor_reference/intersection-digital-twin/config'


def ensure(api, kind, name, payload, user, password):
    url = f'{api}/{kind}/{name}'
    credentials = b64encode(f'{user}:{password}'.encode()).decode()
    headers = {'Authorization': 'Basic ' + credentials}
    try:
        with urlopen(Request(url, headers=headers), timeout=5):
            print(kind, name, 'exists')
            return
    except HTTPError as exc:
        if exc.code != 404:
            raise
    headers.update({'Content-Type': 'application/json', 'If-None-Match': '*'})
    with urlopen(Request(url, data=json.dumps(payload).encode(), headers=headers, method='PUT'), timeout=5):
        print(kind, name, 'created')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', default='http://localhost:8080')
    args = parser.parse_args()
    api = args.url.rstrip('/') + '/api/2'
    user = os.environ.get('DITTO_USER', 'ditto')
    password = os.environ.get('DITTO_PASSWORD', '')
    for kind, source in [('policies', 'ditto_policies.json'), ('things', 'ditto_entities.json'),
                         ('connections', 'ditto_connections.json')]:
        data = json.loads((CONFIG / source).read_text(encoding='utf-8'))
        if kind == 'connections':
            data = {entry['id']: entry for entry in data}
        for name, payload in data.items():
            # A new physical entity starts with the upstream safety gate latched.
            gate = payload.get('features', {}).get('SafetyGate', {}).get('properties')
            if gate is not None:
                gate.update(emergency_brake=True, reason='Awaiting supervised commissioning')
            auth = ((os.environ.get('DITTO_DEVOPS_USER', 'devops'), os.environ['DITTO_DEVOPS_PASSWORD'])
                    if kind == 'connections' else (user, password))
            ensure(api, kind, name, payload, *auth)


if __name__ == '__main__':
    main()
