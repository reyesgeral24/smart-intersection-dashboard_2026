"""Shared configuration envelope and physical command bounds (Python 3.6+)."""
import hashlib
import json
import math
import re

# Upper bounds shared by the dashboard, supervisor and hardware driver.
MAX_LINEAR = 0.50
MAX_ANGULAR = 1.50
FORWARD_TEST_MAX_SPEED_MPS = MAX_LINEAR
ROBOTS = ('rosmaster_1', 'rosmaster_2')
FORWARD_MAX_DISTANCE_M = 2.0
SCENARIOS = ('safe_left_turn', 'unsafe_left_turn', 'occluded_left_turn', 'forward_test')
LEFT_TURN_EXTRA_SECONDS = 0.10
MAX_TURN_TIME_ADJUSTMENT = 0.50
ADJUSTABLE_TURN_SCENARIOS = ('safe_left_turn', 'unsafe_left_turn')


def left_turn_extra_seconds(scenario, robot, label, speed, turn):
    if (scenario in ADJUSTABLE_TURN_SCENARIOS and robot == ROBOTS[0]
            and label == 'Curve left' and speed == 0.50 and turn == 1.50):
        return LEFT_TURN_EXTRA_SECONDS
    return 0.0


def encode(plan):
    return json.dumps(plan, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('ascii')


def digest(plan):
    return hashlib.sha256(encode(plan)).hexdigest()


def number(value, low, high):
    return type(value) in (int, float) and low <= value <= high


def validate(plan, robot, linear, angular):
    if (set(plan) != {'robot', 'scenario', 'revision', 'stages'}
            or plan['robot'] != robot or plan['scenario'] not in SCENARIOS
            or not re.fullmatch('[a-f0-9]{64}', plan['revision'])):
        raise ValueError('Plan identity mismatch')
    stages = plan['stages']
    if not isinstance(stages, list) or len(stages) > 5:
        raise ValueError('Invalid stages')
    if plan['scenario'] == 'forward_test':
        if robot != ROBOTS[1] or len(stages) != 2:
            raise ValueError('Forward test requires two ROSMASTER 2 stages')
    if robot == ROBOTS[1] and plan['scenario'] not in ('unsafe_left_turn', 'forward_test') and stages:
        raise ValueError('Robot 2 is stationary in this scenario')
    if robot == ROBOTS[0] and plan['scenario'] == 'unsafe_left_turn':
        # The first stage must be the straight approach. The supervisor
        # requires a distinct clearance command to execute later stages.
        if not stages or stages[0][0] != 'Approach stop line' or stages[0][2] != 0:
            raise ValueError('Conflict scenario requires a straight approach to the stop line')
    for label, speed, turn, duration in stages:
        if not isinstance(label, str) or not label or len(label) > 80:
            raise ValueError('Invalid stage label')
        if not (number(speed, 0.01, linear) and number(turn, 0, angular)
                and number(duration, 0.001, 25)):
            raise ValueError('Stage outside configured driver limits or duration cap')
        if turn == 0 and speed * duration > FORWARD_MAX_DISTANCE_M + 1e-9:
            raise ValueError('Straight stage exceeds the 2 m distance limit')
        if plan['scenario'] == 'forward_test' and speed > FORWARD_TEST_MAX_SPEED_MPS:
            raise ValueError('Forward test exceeds its speed limit')
        if robot == ROBOTS[1] and turn:
            raise ValueError('Robot 2 can only drive straight')
        if turn and speed / turn > 1.0 / 3.0 + 1e-9:
            raise ValueError('Turn radius exceeds nominal 0.333 m lab geometry')
        if turn:
            adjustable = (plan['scenario'] in ADJUSTABLE_TURN_SCENARIOS
                          and robot == ROBOTS[0] and label == 'Curve left')
            extra = MAX_TURN_TIME_ADJUSTMENT if adjustable else 0.0
            if duration > math.pi / (2 * turn) + extra + 1e-9:
                raise ValueError('Turn exceeds the allowed duration')
