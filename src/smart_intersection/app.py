"""Local Smart Intersection control API."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
import hmac
import json
import math
import os
from pathlib import Path
import secrets
import subprocess
import threading
import time
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from robot_agents.managed.protocol import ROBOTS, SCENARIOS, digest, validate
from .infrastructure import Infrastructure
from .results import Results, proximity
from .robots import Robot
from .ssh import PosixSSH, WindowsSSH
from .scenarios import BOUNDS, Scenarios

ROOT = Path(__file__).resolve().parents[2]
WEB = Path(__file__).resolve().parent


class Telemetry(BaseModel):
    robot_id: str = Field(default='rosmaster-1', min_length=1, max_length=64)
    timestamp: float | None = None
    speed_mps: float | None = None
    x_m: float | None = None
    y_m: float | None = None
    yaw_deg: float | None = None
    steering_deg: float | None = None
    encoder_left: float | None = None
    encoder_right: float | None = None
    source: str = 'bridge'
    raw: dict[str, Any] = Field(default_factory=dict)
    model_config = ConfigDict(allow_inf_nan=False)


class Track(BaseModel):
    source: Literal['simulation', 'calibrated_lab']
    timestamp: float = Field(ge=0)
    frame: str = Field(min_length=1, max_length=80)
    x: float = Field(ge=-100000, le=100000)
    y: float = Field(ge=-100000, le=100000)
    vx: float = Field(ge=-100, le=100)
    vy: float = Field(ge=-100, le=100)
    radius: float = Field(gt=0, le=10)
    occluded: bool | None = None
    synchronized_clock: bool = False
    model_config = ConfigDict(allow_inf_nan=False)


def config(root, name):
    path = root / 'config' / (name + '.json')
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}


def create_app(root=ROOT, runtime=None, robot_factory=Robot):
    local = config(root, 'local')
    robot_config = config(root, 'robots')
    robots = {name: robot_factory(name, robot_config.get(name, {})) for name in ROBOTS}
    infrastructure = Infrastructure(local.get('infrastructure', {}), robots)
    runtime = runtime or root / 'config' / 'runtime'
    if robot_factory is Robot:
        for robot in robots.values():
            if os.name == 'nt':
                if not (robot.cfg.get('ssh_target') and robot.cfg.get('machine_id')):
                    robot.terminal = WindowsSSH(robot.name, runtime / 'ssh')
            else:
                robot.terminal = PosixSSH(
                    robot.name, runtime / 'ssh',
                    robot.cfg.get('ssh_target', ''),
                    robot.cfg.get('machine_id', ''),
                )
                robot.ssh_address = robot.terminal.resolve()
    scenarios = Scenarios(root, runtime / 'scenarios')
    results = Results(runtime / 'results.sqlite3')
    control_token = secrets.token_urlsafe(32)
    lock = threading.RLock()
    verified = {}
    observed = {}
    tracks = {}
    assessment = {}
    minimums = {}
    session = {}
    completed = {}

    def monitor_run():
        while not infrastructure.stop_event.wait(.25):
            if not lock.acquire(blocking=False):
                continue
            try:
                if session:
                    robot = robots[session.get('phase_robot', session['robot'])]
                    participants = scenarios.plans(session['scenario'])
                    if 'participants' in session:
                        if (time.monotonic() > session['lease_until']
                                or any(not robots[name].snapshot()['ready'] for name in participants)):
                            cancel_unsafe('supervision_or_telemetry_lost')
                    elif robot.active and any(not robots[name].snapshot()['ready'] for name in participants):
                        robot.abort_link()
                    record_events()
            finally:
                lock.release()

    def start_robot(robot):
        device = robot.cfg.get('machine_id')
        if device and any(r is not robot and r.cfg.get('machine_id') == device for r in robots.values()):
            raise ValueError('Each ROSMASTER needs a distinct Jetson identity')
        robot.start()

    @asynccontextmanager
    async def lifespan(_app):
        infrastructure.start_monitoring()
        threading.Thread(target=monitor_run, daemon=True).start()
        for robot in robots.values():
            if robot.cfg.get('autoconnect') is True:
                try:
                    start_robot(robot)
                except (ValueError, RuntimeError) as exc:
                    robot.detail = str(exc)
        yield
        for robot in robots.values():
            robot.stop()
        infrastructure.stop_event.set()
        if infrastructure.owned or infrastructure.processes:
            infrastructure.action('stop')

    app = FastAPI(title='Smart Intersection', version='1.0', lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=['localhost', '127.0.0.1', '[::1]', 'testserver'])
    app.mount('/static', StaticFiles(directory=WEB / 'static'), name='static')

    def operator(request):
        if not hmac.compare_digest(request.headers.get('x-control-token', ''), control_token):
            raise HTTPException(403, 'Open the local Control Center first')

    def ingest_allowed(request):
        token = os.environ.get('SI_INGEST_TOKEN') or local.get('ingest_token')
        if not token or not hmac.compare_digest(request.headers.get('x-ingest-token', ''), token):
            raise HTTPException(401, 'Configure SI_INGEST_TOKEN and send x-ingest-token')

    def robot_for(name):
        if name not in robots:
            raise HTTPException(404, 'Unknown ROSMASTER')
        return robots[name]

    def cancel_unsafe(reason):
        # Request a stop on both transports even if one robot fails to reply.
        active_robot = session['phase_robot']
        ordered = [active_robot] + [name for name in session['participants'] if name != active_robot]
        for name in ordered:
            robot = robots[name]
            try:
                robot.rpc('halt')
            except (RuntimeError, OSError):
                robot.abort_link()
            finally:
                robot.active = robot.armed = False
                robot.operator_until = 0
        run_id = session['run_id']
        session.clear()
        results.record(reason, 'unsafe_left_turn', {'run_id': run_id})

    def record_events():
        if not session:
            return
        opening = session.get('opening_stages')
        if opening:
            for name in tuple(opening):
                robot = robots[name]
                with robot.lock:
                    pending, robot.events = robot.events, []
                holding = name == ROBOTS[0]
                end_index = 1 if holding else 2
                for event in pending:
                    results.record(event['kind'], session['scenario'],
                                   dict(event, robot=name, run_id=session['run_id']))
                    if (event['kind'] != 'stage_end' or event.get('returncode') != 0
                            or event.get('stage_index') != end_index or event.get('active') != holding):
                        cancel_unsafe('unsafe_opening_stage_failed')
                        return
                    opening.remove(name)
                if name in opening and not robot.active:
                    cancel_unsafe('unsafe_opening_session_lost')
                    return
            if not robots[ROBOTS[0]].active:
                cancel_unsafe('waiting_robot_session_lost')
                return
            if not opening:
                session.pop('opening_stages')
                session.update(phase_robot=ROBOTS[0], stage_in_progress=False, clearance_required=True)
            return
        robot = robots[session.get('phase_robot', session['robot'])]
        with robot.lock:
            pending, robot.events = robot.events, []
        if 'participants' in session:
            if robot.name == ROBOTS[1] and not robots[ROBOTS[0]].active:
                cancel_unsafe('waiting_robot_session_lost')
                return
            for event in pending:
                results.record(event['kind'], session['scenario'],
                               dict(event, robot=robot.name, run_id=session['run_id']))
                if event['kind'] == 'aborted' or event.get('returncode') != 0:
                    cancel_unsafe('unsafe_stage_failed')
                    return
                session['stage_in_progress'] = False
                if robot.name == ROBOTS[0] and not session.get('forward_started'):
                    if event.get('active') and event.get('stage_index') == 1:
                        # The local supervisor has dropped the motor gate at the stop line.
                        session['phase_robot'] = ROBOTS[1]
                        return
                elif not event.get('active'):
                    if robot.name == ROBOTS[1]:
                        session.update(phase_robot=ROBOTS[0], clearance_required=True)
                    else:
                        session.clear()
                    return
            if not robot.active and (robot.name == ROBOTS[0] or session.get('forward_started')):
                cancel_unsafe('unsafe_session_lost')
            return

        for event in pending:
            results.record(event['kind'], session['scenario'], dict(event, robot=robot.name,
                                                                  run_id=session['run_id']))
            if event.get('returncode') == 0 and not event.get('active'):
                completed[(session['scenario'], robot.name)] = (session['sha256'], robot.verify_generation)
        if not robot.active:
            if not pending:
                results.record('session_lost_or_stopped', session['scenario'],
                               {'robot': robot.name, 'run_id': session['run_id']})
            session.clear()

    def has_verification(name, plan):
        robot = robots[name]
        return verified.get((plan['scenario'], name)) == (digest(plan), robot.verify_generation)

    def check_run(scenario, name):
        plans = scenarios.plans(scenario)
        if name not in plans or not plans[name]['stages']:
            raise ValueError('This robot has no movement stages in the selected scenario')
        scenarios.check_geometry(scenario)
        for participant, plan in plans.items():
            other = robots[participant]
            if not other.snapshot()['ready'] or not has_verification(participant, plan):
                raise RuntimeError('Deploy and verify current plans on every required robot with fresh telemetry')
            if participant != name and other.snapshot()['armed']:
                raise RuntimeError('Disarm the other robot before running')
            # Confirm the remote bytes again immediately before authorizing execution.
            if other.rpc('verify', plan)['sha256'] != digest(plan):
                raise RuntimeError('Remote revision mismatch')
        if scenario == 'unsafe_left_turn' and name == 'rosmaster_2':
            first = robots['rosmaster_1']
            if completed.get((scenario, 'rosmaster_1')) != (digest(plans[first.name]), first.verify_generation):
                raise RuntimeError('Complete ROSMASTER 1 approach and hold at the stop line first')
        return plans[name]

    @app.exception_handler(ValueError)
    async def invalid(_request, exc):
        return Response(json.dumps({'detail': str(exc)}), status_code=422, media_type='application/json')

    @app.exception_handler(RuntimeError)
    @app.exception_handler(subprocess.SubprocessError)
    @app.exception_handler(OSError)
    async def rejected(_request, exc):
        return Response(json.dumps({'detail': str(exc)}), status_code=409, media_type='application/json')

    @app.get('/')
    def index():
        return FileResponse(WEB / 'static' / 'index.html')

    @app.get('/api/control/session')
    def browser_session():
        return {'token': control_token}

    @app.get('/api/health')
    def health():
        return {'ok': True, 'automatic_movement': False, 'unsafe_parallel_start': True}

    @app.post('/api/telemetry')
    def ingest(t: Telemetry, request: Request):
        ingest_allowed(request)
        item = t.model_dump()
        item['received_at'] = time.time()
        try:
            json.dumps(item, allow_nan=False)
        except ValueError:
            raise ValueError('Telemetry must contain finite JSON values')
        with lock:
            observed[t.robot_id] = item
            if len(observed) > 50:
                observed.pop(next(iter(observed)))
        return {'ok': True, 'robot_id': t.robot_id}

    @app.get('/api/status')
    def status():
        with lock:
            record_events()
            return {'robots': [r.snapshot() for r in robots.values()],
                    'external_telemetry': [v for v in observed.values() if time.time()-v['received_at'] < 5],
                    'infrastructure': infrastructure.status(),
                    'run': {k: v for k, v in session.items()
                            if k not in ('operator_key', 'lease_until', 'plan_hashes')}}

    @app.get('/api/control/scenarios')
    def list_scenarios():
        with lock:
            return {name: scenarios.read(name) for name in SCENARIOS}

    @app.get('/api/control/scenarios/{scenario}')
    def scenario_details(scenario: str, demo: bool = False):
        with lock:
            settings = scenarios.read(scenario, demo=demo)
            plans = scenarios.build_plans(scenario, settings)
            geometry_error = None
            try:
                scenarios.check_geometry(scenario, settings)
            except ValueError as exc:
                geometry_error = str(exc)
            return {'settings': settings, 'plans': plans, 'bounds': BOUNDS,
                    'geometry_error': geometry_error,
                    'verified': {name: not demo and has_verification(name, plan) for name, plan in plans.items()}}

    @app.put('/api/control/scenarios/{scenario}')
    def save(scenario: str, payload: dict[str, Any], request: Request):
        operator(request)
        with lock:
            record_events()
            if session:
                raise RuntimeError('Stop the active scenario before saving')
            settings = scenarios.save(scenario, payload)
            for name in robots:
                verified.pop((scenario, name), None)
                completed.pop((scenario, name), None)
            results.record('save', scenario, {'revision': digest(settings)})
            return settings

    @app.post('/api/robots/{name}/{op}')
    def robot_action(name: str, op: str, payload: dict[str, Any], request: Request):
        operator(request)
        robot = robot_for(name)
        # Close the transport immediately if a stop cannot wait for an in-flight request.
        if op in ('stop_processes', 'restart'):
            robot.stop()
        elif op in ('stop_motion', 'stop_scenario', 'disable_motion'):
            if not lock.acquire(blocking=False):
                participants = session.get('participants', ())
                for participant in participants if name in participants else (name,):
                    robots[participant].abort_link()
            else:
                lock.release()
        with lock:
            if (name in session.get('participants', ())
                    and op in ('stop_motion', 'stop_scenario', 'disable_motion', 'stop_processes', 'restart')):
                cancel_unsafe(op)
                if op not in ('stop_processes', 'restart'):
                    return robot.snapshot()
            record_events()
            if op in ('start', 'restart'):
                if robot.state == 'stopped' and not (robot.thread and robot.thread.is_alive()):
                    profile = config(root, 'robots').get(name, {})
                    robot.cfg['serial_device'] = profile.get('serial_device', '')
                if robot.terminal:
                    other = next(r for r in robots.values() if r is not robot)

                    def other_identity():
                        return other.terminal.identity() if other.terminal else (other.cfg.get('machine_id'), '')

                    robot.start_interactive(payload.get('address'), other_identity,
                                            payload.get('release_original') is True)
                else:
                    start_robot(robot)
            elif op in ('stop_motion', 'stop_scenario', 'disable_motion'):
                if robot.state == 'connected':
                    robot.rpc('halt' if op != 'stop_scenario' else 'stop')
                else:
                    robot.abort_link()
                robot.active = robot.armed = False
                if session.get('robot') == name:
                    results.record(op, session['scenario'], {'robot': name, 'run_id': session['run_id']})
                    session.clear()
            elif op == 'enable_motion':
                if payload.get('authorized') is not True or session or any(
                        r.armed for r in robots.values() if r is not robot):
                    raise RuntimeError('Confirm supervision and disarm any other robot')
                robot.rpc('arm')
                robot.armed = True
            elif op == 'start_pose_bridge':
                bridge = robot.cfg.get('mqtt_pose') or {}
                mqtt = local.get('infrastructure', {}).get('mqtt', {})
                robot.rpc(op, {'port': mqtt.get('port', 1883), **bridge})
            elif op == 'stop_pose_bridge':
                robot.rpc(op)
            elif op == 'diagnostics':
                return robot.diagnose()
            elif op != 'stop_processes':
                raise ValueError('Unknown robot action')
            results.record(op, None, {'robot': name, 'state': robot.state})
            return robot.snapshot()

    @app.post('/api/control/scenarios/{scenario}/{op}')
    def scenario_action(scenario: str, op: str, payload: dict[str, Any], request: Request):
        operator(request)
        with lock:
            record_events()
            plans = scenarios.plans(scenario)
            if op in ('deploy', 'verify'):
                if session:
                    raise RuntimeError('Stop the active scenario first')
                for name, plan in plans.items():
                    robot = robots[name]
                    validate(plan, name, robot.linear, robot.angular)
                    if robot.state != 'connected':
                        raise RuntimeError('Connect every required robot before deployment or verification')
                for name, plan in plans.items():
                    robot = robots[name]
                    started = time.monotonic()
                    generation = robot.verify_generation
                    verified.pop((scenario, name), None)
                    result = robot.rpc(op, plan)
                    if result['sha256'] != digest(plan) or robot.verify_generation != generation:
                        raise RuntimeError('Remote verification failed')
                    if op == 'verify':
                        verified[(scenario, name)] = (result['sha256'], generation)
                    results.record(op, scenario, {'robot': name, 'sha256': result['sha256'],
                                                  'request_rtt_ms': (time.monotonic()-started)*1000})
                return {'ok': True}
            name = payload.get('robot')
            if not isinstance(name, str):
                raise ValueError('Select a robot')
            robot = robot_for(name)
            if op == 'begin':
                if session or payload.get('authorized') is not True:
                    raise RuntimeError('Confirm operator supervision and track clearance')
                if scenario == 'unsafe_left_turn' and name != ROBOTS[0]:
                    raise RuntimeError('Select ROSMASTER 1 for the approach and the coordinated run')
                plan = check_run(scenario, name)
                with robot.lock:
                    robot.events.clear()
                robot.rpc('begin', plan)
                robot.operator_until = time.monotonic() + 4
                robot.active = True
                robot.stage_index = 0
                completed.pop((scenario, name), None)
                session.update(scenario=scenario, robot=name, run_id=secrets.token_hex(8),
                               sha256=digest(plan), operator_key=secrets.token_urlsafe(24))
                if scenario == 'unsafe_left_turn':
                    session.update(
                        participants=list(plans),
                        phase_robot=name,
                        plan_hashes={participant: digest(p) for participant, p in plans.items()},
                        stage_in_progress=False,
                        lease_until=robot.operator_until,
                    )
                results.record('run_authorized', scenario, {k: v for k, v in session.items() if k != 'operator_key'})
                return {'operator_key': session['operator_key']}
            if (session.get('scenario') != scenario or session.get('robot') != name
                    or payload.get('operator_key') != session.get('operator_key')):
                raise RuntimeError('No matching operator session')
            if 'participants' in session:
                if time.monotonic() > session['lease_until']:
                    cancel_unsafe('operator_lease_expired')
                    raise RuntimeError('Operator supervision expired')
                robot = robots[session['phase_robot']]
                if op == 'heartbeat':
                    session['lease_until'] = time.monotonic() + 4
                    for participant in session['participants']:
                        robots[participant].operator_until = session['lease_until']
                    return {'ok': True}
                if op == 'next':
                    if payload.get('authorized') is not True:
                        raise RuntimeError('Confirm track clearance before each stage')
                    if session['stage_in_progress']:
                        raise RuntimeError('Wait for the current stage to finish')
                    needs_clearance = session.get('clearance_required', False)
                    if needs_clearance and payload.get('crossing_clear') is not True:
                        raise RuntimeError('Confirm ROSMASTER 2 has cleared the intersection')
                    try:
                        for participant, plan in plans.items():
                            other = robots[participant]
                            if (digest(plan) != session['plan_hashes'][participant]
                                    or not other.snapshot()['ready']
                                    or not has_verification(participant, plan)):
                                raise RuntimeError('Both robots need current verification and fresh telemetry')
                            if other.rpc('verify', plan)['sha256'] != digest(plan):
                                raise RuntimeError('Remote revision mismatch')
                        plan = plans[robot.name]
                        if not session.get('forward_started'):
                            first, second = (robots[name] for name in ROBOTS)
                            settings = scenarios.read(scenario)
                            _, lead_speed, lead_turn, lead_time = plans[first.name]['stages'][0]
                            _, other_speed, other_turn, other_time = plans[second.name]['stages'][0]
                            if (settings['car2_start_pad'].strip().upper() != 'N3'
                                    or lead_turn or other_turn or lead_speed * lead_time > 1.28 + 1e-9
                                    or other_speed * other_time > 1.80 + 1e-9):
                                raise RuntimeError('Simultaneous start requires S6 and N3 with straight '
                                                   'first stages of at most 1.28 m and 1.80 m')
                            with second.lock:
                                second.events.clear()
                            second.rpc('arm')
                            second.armed = True
                            second.rpc('begin', plans[second.name])
                            second.operator_until = session['lease_until']
                            second.active = True
                            second.stage_index = 0
                            if time.monotonic() > session['lease_until']:
                                raise RuntimeError('Operator supervision expired')
                            session.update(forward_started=True, stage_in_progress=True,
                                           opening_stages=list(ROBOTS))
                            with ThreadPoolExecutor(max_workers=2) as pool:
                                starts = {name: pool.submit(robots[name].rpc, 'next', plans[name])
                                          for name in ROBOTS}
                                for name, start in starts.items():
                                    response = start.result()
                                    results.record('stage_started', scenario, {
                                        'robot': name, 'run_id': session['run_id'],
                                        'stage_index': response['stage_index'],
                                    })
                            return {'ok': True, 'robots': list(ROBOTS)}
                        if time.monotonic() > session['lease_until']:
                            raise RuntimeError('Operator supervision expired')
                        first = robots[ROBOTS[0]]
                        second = robots[ROBOTS[1]]
                        if not first.active:
                            raise RuntimeError('ROSMASTER 1 lost its motion session')
                        returning = robot.name == ROBOTS[0] and session.get('forward_started')
                        if returning and (second.active or second.armed):
                            raise RuntimeError('ROSMASTER 2 must be stopped before the left turn')
                        response = robot.rpc('next_after_clearance' if returning else 'next', plan)
                        session['stage_in_progress'] = True
                        if needs_clearance:
                            session['clearance_required'] = False
                            results.record('crossing_clearance_confirmed', scenario, {
                                'robot': robot.name, 'run_id': session['run_id'],
                            })
                    except (RuntimeError, OSError, ValueError):
                        cancel_unsafe('unsafe_stage_start_failed')
                        raise
                    results.record('stage_started', scenario, {
                        'robot': robot.name, 'run_id': session['run_id'],
                        'stage_index': response['stage_index'],
                    })
                    return {'ok': True, 'robot': robot.name}
            if op == 'heartbeat':
                robot.operator_until = time.monotonic() + 4
                return {'ok': True}
            if op == 'next':
                if payload.get('authorized') is not True:
                    raise RuntimeError('Confirm track clearance before each stage')
                plan = plans[name]
                if digest(plan) != session['sha256']:
                    raise RuntimeError('Scenario changed. Stop, redeploy and verify.')
                if any(not robots[other].snapshot()['ready'] for other in plans):
                    raise RuntimeError('Required telemetry is stale')
                for other, participant_plan in plans.items():
                    if other != name and robots[other].rpc('verify', participant_plan)['sha256'] != digest(participant_plan):
                        raise RuntimeError('Participant configuration changed')
                robot.operator_until = time.monotonic() + 4
                response = robot.rpc('next', plan)
                results.record('stage_started', scenario, {'robot': name, 'run_id': session['run_id'],
                                                           'stage_index': response['stage_index']})
                return {'ok': True}
            raise ValueError('Unknown scenario action')

    @app.post('/api/infrastructure/{op}')
    def infra_action(op: str, request: Request):
        operator(request)
        infrastructure.action(op)
        return infrastructure.status()

    @app.post('/api/ai/tracks/{name}')
    def track(name: str, sample: Track, request: Request):
        ingest_allowed(request)
        robot_for(name)
        now = time.time()
        if not -0.25 <= now - sample.timestamp <= 2:
            raise ValueError('Track timestamp is outside the observation window')
        with lock:
            previous = tracks.get(name)
            if previous and previous['source'] == sample.source and previous['timestamp'] >= sample.timestamp:
                raise ValueError('Track timestamp must advance')
            row = sample.model_dump()
            tracks[name] = row
            scenario = session.get('scenario')
            run = session.get('run_id')
            if sample.occluded is not None and (
                    not previous or previous['occluded'] != sample.occluded or previous['source'] != sample.source):
                results.record('occlusion_observed', scenario,
                               {'robot': name, 'source': sample.source, 'occluded': sample.occluded, 'run_id': run})
            if sample.synchronized_clock and now >= sample.timestamp:
                results.record('track_latency', scenario, {'robot': name, 'latency_ms': (now-sample.timestamp)*1000,
                                                           'source': sample.source, 'run_id': run})
            if not all(key in tracks and now-tracks[key]['timestamp'] <= 2
                       and tracks[key]['source'] == sample.source for key in ROBOTS):
                assessment.clear()
                return {'status': 'waiting_for_paired_tracks'}
            metrics = proximity(*(tracks[key] for key in ROBOTS))
            if metrics is None or any(tracks[key]['occluded'] is True for key in ROBOTS):
                assessment.clear()
                return {'status': 'unavailable'}
            key = (run, sample.source, sample.frame)
            if len(minimums) > 500 and key not in minimums:
                minimums.pop(next(iter(minimums)))
            minimums[key] = min(metrics['separation_m'], minimums.get(key, math.inf))
            metrics.update(source=sample.source, minimum_distance_m=minimums[key], run_id=run,
                           observed_at=now)
            assessment.update(metrics)
            results.record('risk_assessment', scenario, metrics)
            return dict(assessment)

    @app.get('/api/ai/assessment')
    def ai_assessment():
        with lock:
            fresh = assessment and time.time() - assessment['observed_at'] <= 2
            return {'status': 'advisory' if fresh else 'waiting_for_calibrated_tracks',
                    'metrics': dict(assessment) if fresh else None,
                    'occlusion': 'Source observations only',
                    'automatic_braking': False}

    @app.get('/api/results.csv')
    def export():
        return Response(results.export(), media_type='text/csv',
                        headers={'Content-Disposition': 'attachment; filename=intersection-results.csv'})

    return app


app = create_app()
