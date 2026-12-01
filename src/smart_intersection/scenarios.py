"""Atomic local revisions and robot-specific stage plans."""
import json
import math
import os
from pathlib import Path

from robot_agents.managed.protocol import (
    ADJUSTABLE_TURN_SCENARIOS, FORWARD_MAX_DISTANCE_M, FORWARD_TEST_MAX_SPEED_MPS,
    MAX_ANGULAR, MAX_LINEAR,
    MAX_TURN_TIME_ADJUSTMENT, SCENARIOS, digest,
    left_turn_extra_seconds, number, validate,
)

BOUNDS = {
    'linear_speed_mps': (.01, MAX_LINEAR), 'turn_rate_radps': (.05, MAX_ANGULAR),
    'approach_m': (0, FORWARD_MAX_DISTANCE_M), 'entry_m': (0, FORWARD_MAX_DISTANCE_M), 'exit_m': (0, 2 * FORWARD_MAX_DISTANCE_M),
    'turn_degrees': (1, 90), 'car2_speed_mps': (.01, MAX_LINEAR),
    'turn_time_adjustment_s': (-0.20, MAX_TURN_TIME_ADJUSTMENT),
    'forward_speed_mps': (.025, FORWARD_TEST_MAX_SPEED_MPS), 'forward_distance_m': (.05, FORWARD_MAX_DISTANCE_M),
    'car2_segment_a_m': (.01, FORWARD_MAX_DISTANCE_M), 'car2_segment_b_m': (.01, FORWARD_MAX_DISTANCE_M),
}
MEASUREMENTS = ('obstacle_length_m', 'obstacle_width_m')
TEXT = ('obstacle_pad', 'obstacle_notes', 'car2_start_pad')


class Scenarios:
    def __init__(self, root, runtime):
        self.defaults = Path(root) / 'config' / 'scenarios'
        self.runtime = Path(runtime)

    def read(self, scenario, *, demo=False):
        if scenario not in SCENARIOS:
            raise ValueError('Unknown scenario')
        path = self.runtime / (scenario + '.json')
        settings = json.loads((path if not demo and path.exists() else self.defaults / path.name).read_text(encoding='utf-8'))
        if scenario in ADJUSTABLE_TURN_SCENARIOS and 'turn_time_adjustment_s' not in settings:
            settings['turn_time_adjustment_s'] = (
                left_turn_extra_seconds(scenario, settings['robot_id'], 'Curve left',
                                        settings['linear_speed_mps'], settings['turn_rate_radps'])
                if settings['turn_degrees'] == 90 else 0.0
            )
        return settings

    def save(self, scenario, data):
        settings = self.read(scenario)
        allowed = set(BOUNDS) | set(MEASUREMENTS) | set(TEXT)
        forward_fields = {'forward_speed_mps', 'forward_distance_m'}
        allowed = forward_fields if scenario == 'forward_test' else allowed - forward_fields
        if scenario != 'unsafe_left_turn':
            allowed -= {key for key in BOUNDS if key.startswith('car2_')}
        if scenario not in ADJUSTABLE_TURN_SCENARIOS:
            allowed.discard('turn_time_adjustment_s')
        if not isinstance(data, dict) or set(data) - allowed:
            raise ValueError('Unsupported or protected scenario field')
        for key, value in data.items():
            if key in BOUNDS and not number(value, *BOUNDS[key]):
                raise ValueError('Invalid range for ' + key)
            if key in MEASUREMENTS and value is not None and not number(value, .01, 5):
                raise ValueError('Invalid obstacle dimension')
            if key in TEXT and (not isinstance(value, str) or len(value) > 300):
                raise ValueError('Invalid text field')
        settings.update(data)
        for robot, plan in self.build_plans(scenario, settings).items():
            validate(plan, robot, MAX_LINEAR, MAX_ANGULAR)
        self.runtime.mkdir(parents=True, exist_ok=True)
        path = self.runtime / (scenario + '.json')
        pending = path.with_suffix('.tmp')
        pending.write_text(json.dumps(settings, indent=2, allow_nan=False), encoding='utf-8')
        os.replace(pending, path)
        return settings

    def plans(self, scenario):
        return self.build_plans(scenario, self.read(scenario))

    @staticmethod
    def build_plans(scenario, s):
        if scenario == 'forward_test':
            speed = s['forward_speed_mps']
            return {'rosmaster_2': {'robot': 'rosmaster_2', 'scenario': scenario,
                                    'revision': digest(s),
                                    'stages': [['Forward segment ' + label, speed, 0, s['forward_distance_m'] / speed]
                                               for label in ('A', 'B')]}}
        speed = s['linear_speed_mps']
        turn = s['turn_rate_radps']
        stages = []
        if s['approach_m']:
            stages.append(['Approach stop line', speed, 0, s['approach_m'] / speed])
        # Unsafe deploys the full path. The supervisor gates every stage after approach.
        if s['entry_m']:
            stages.append(['Enter intersection', speed, 0, s['entry_m'] / speed])
        turn_seconds = math.radians(s['turn_degrees']) / turn
        if scenario in ADJUSTABLE_TURN_SCENARIOS:
            turn_seconds += s['turn_time_adjustment_s']
        stages.append(['Curve left', speed, turn, turn_seconds])
        if s['exit_m']:
            segments = math.ceil(s['exit_m'] / FORWARD_MAX_DISTANCE_M)
            for index in range(segments):
                label = 'Continue into exit lane'
                if segments > 1:
                    label += ' (' + str(index + 1) + '/' + str(segments) + ')'
                stages.append([label, speed, 0, s['exit_m'] / segments / speed])
        plans = {'rosmaster_1': stages}
        if scenario == 'unsafe_left_turn':
            other_speed = s['car2_speed_mps']
            plans['rosmaster_2'] = [
                ['Oncoming forward A', other_speed, 0, s['car2_segment_a_m'] / other_speed],
                ['Oncoming forward B', other_speed, 0, s['car2_segment_b_m'] / other_speed],
            ]
        elif scenario == 'occluded_left_turn':
            plans['rosmaster_2'] = []
        return {robot: {'robot': robot, 'scenario': scenario,
                        'revision': digest(s), 'stages': stages}
                for robot, stages in plans.items()}

    def check_geometry(self, scenario, settings=None):
        s = self.read(scenario) if settings is None else settings
        if scenario in ('unsafe_left_turn', 'occluded_left_turn') and not s['car2_start_pad'].strip():
            raise ValueError('Measure and record ROSMASTER 2 start position')
        if scenario == 'unsafe_left_turn' and not s['approach_m']:
            raise ValueError('The conflict demonstration requires an approach')
        if scenario == 'occluded_left_turn' and not (
                all(s[key] for key in MEASUREMENTS) and s['obstacle_pad'].strip()):
            raise ValueError('Measure and record the obstruction before running')
