#!/usr/bin/env python3
"""Write an extended VSS tree with one dedicated string sensor per robot."""
import argparse
import json
from pathlib import Path


def main():
    p = argparse.ArgumentParser()
    p.add_argument('base', help='Current broker VSS JSON exported/copied to this computer')
    p.add_argument('output', help='New JSON file; must not already exist')
    args = p.parse_args()
    tree = json.loads(Path(args.base).read_text(encoding='utf-8'))
    vehicle = tree['Vehicle']
    children = vehicle['children']
    branch = children.setdefault('Capstone', {
        'type': 'branch', 'description': 'Project-specific ROSMASTER telemetry', 'children': {}})
    if branch.get('type') != 'branch' or not isinstance(branch.get('children'), dict):
        raise SystemExit('Vehicle.Capstone exists with an incompatible definition.')
    for name in ('Rosmaster1TelemetryJson', 'Rosmaster2TelemetryJson'):
        child = branch['children'].setdefault(name, {
            'type': 'sensor', 'datatype': 'string',
            'description': 'ROSMASTER envelope with native telemetry, validity, timestamps and sequence'})
        if child.get('type') != 'sensor' or child.get('datatype') != 'string':
            raise SystemExit('An incompatible KUKSA signal already exists: ' + name)
    with open(args.output, 'x', encoding='utf-8') as out:
        json.dump(tree, out, indent=2)
        out.write('\n')
    print('Created ' + args.output + '. Configure the existing broker to load it; input was preserved.')


if __name__ == '__main__':
    main()
