"""Experiment audit trail and advisory methods for calibrated tracks."""
import csv
import io
import json
import math
import sqlite3
import time


def proximity(a, b):
    """Constant-velocity circle overlap. Positions and velocities share one SI frame."""
    if a['frame'] != b['frame'] or abs(a['timestamp'] - b['timestamp']) > .25:
        return None
    aligned_at = max(a['timestamp'], b['timestamp'])
    pos_a = [a[k] + a[v] * (aligned_at-a['timestamp']) for k, v in [('x','vx'),('y','vy')]]
    pos_b = [b[k] + b[v] * (aligned_at-b['timestamp']) for k, v in [('x','vx'),('y','vy')]]
    x, y = (pos_b[0]-pos_a[0], pos_b[1]-pos_a[1])
    vx, vy = b['vx']-a['vx'], b['vy']-a['vy']
    radius = a['radius']+b['radius']
    offset = x*x+y*y-radius*radius
    speed_sq = vx*vx+vy*vy
    dot = x*vx+y*vy
    ttc = None
    if offset <= 0:
        ttc = 0.0
    elif speed_sq > 1e-9 and dot < 0:
        discriminant = dot*dot-speed_sq*offset
        if discriminant >= 0:
            ttc = (-dot-math.sqrt(discriminant))/speed_sq
    return {'ttc_s': ttc, 'separation_m': max(0.0, math.hypot(x, y)-radius),
            'risk': ttc is not None and ttc <= 2.0, 'alignment_time': aligned_at}


class Results:
    def __init__(self, path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, at REAL, kind TEXT, scenario TEXT, data TEXT)')

    def connect(self):
        return sqlite3.connect(self.path, timeout=5)

    def record(self, kind, scenario, data):
        with self.connect() as db:
            db.execute('INSERT INTO events (at,kind,scenario,data) VALUES (?,?,?,?)',
                       (time.time(), kind, scenario, json.dumps(data, allow_nan=False)))

    def export(self):
        stream = io.StringIO()
        writer = csv.writer(stream)
        writer.writerow(('id', 'timestamp_s', 'event', 'scenario', 'data_json'))
        with self.connect() as db:
            writer.writerows(db.execute('SELECT * FROM events ORDER BY id'))
        return stream.getvalue()
