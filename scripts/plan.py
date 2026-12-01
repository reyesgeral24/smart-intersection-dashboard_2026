"""Print validated movement groups from the versioned scenario JSON."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.smart_intersection.scenarios import Scenarios
from robot_agents.managed.protocol import MAX_ANGULAR, MAX_LINEAR, SCENARIOS, validate


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("scenario", choices=sorted(SCENARIOS))
    parser.add_argument("robot", choices=("rosmaster_1", "rosmaster_2"))
    args = parser.parse_args()
    scenarios = Scenarios(ROOT, ROOT / "config" / "scenarios")
    plan = scenarios.plans(args.scenario).get(args.robot)
    if not plan or not plan["stages"]:
        parser.error("This robot has no movement in the selected scenario.")
    validate(plan, args.robot, MAX_LINEAR, MAX_ANGULAR)
    stages = plan["stages"]
    if args.robot == "rosmaster_1" and stages[0][0] == "Approach stop line":
        groups = [stages[:1], stages[1:]]
    elif args.scenario == "forward_test":
        groups = [[stage] for stage in stages]
    else:
        groups = [stages]
    for group in groups:
        print(json.dumps(group))


if __name__ == "__main__":
    main()
