#!/usr/bin/env bash
set -eo pipefail
cd "$(dirname "$0")/.."
if [[ $# -ne 2 && $# -ne 4 ]]; then
  echo "Usage: bash scripts/run-jetson.sh SCENARIO ROBOT [--execute SERIAL_PATH]"
  exit 2
fi
scenario=$1
robot=$2
plan=$(python3 scripts/plan.py "$scenario" "$robot")
if [[ $# -eq 2 ]]; then
  printf 'Dry run. Each line is one movement group (label, m/s, rad/s, seconds).\n%s\n' "$plan"
  exit 0
fi
if [[ "$3" != --execute || ! -c "$4" || ! -t 0 ]]; then
  echo "Execution requires --execute, a verified serial device, and an interactive terminal."
  exit 2
fi
port=$4
source /opt/ros/melodic/setup.bash
export ROS_MASTER_URI=http://localhost:11311
unset ROS_IP ROS_HOSTNAME
export PYTHONPATH="$PWD/robot_agents/$robot:$PWD/robot_agents/managed:${PYTHONPATH:-}"
interpreter=
for candidate in python python3; do
  if "$candidate" -c 'import rospy, serial, geometry_msgs.msg, std_msgs.msg; from Rosmaster_Lib import Rosmaster' >/dev/null 2>&1; then
    interpreter=$candidate
    break
  fi
done
[[ -n "$interpreter" ]] || { echo "ROS Melodic or Rosmaster_Lib unavailable"; exit 1; }

driver=
core=
log=$(mktemp)
cleanup() {
  if [[ -n "$driver" ]]; then kill -TERM "$driver" 2>/dev/null || true; wait "$driver" 2>/dev/null || true; fi
  if [[ -n "$core" ]]; then kill -INT "$core" 2>/dev/null || true; wait "$core" 2>/dev/null || true; fi
  rm -f -- "$log"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
if ! timeout 2 rosparam list >/dev/null 2>&1; then
  roscore >/dev/null 2>&1 &
  core=$!
  for i in {1..15}; do
    if timeout 1 rosparam list >/dev/null 2>&1; then break; fi
    sleep 0.2
  done
  timeout 2 rosparam list >/dev/null 2>&1 || { echo "ROS master unavailable"; exit 1; }
fi
topic="/smart_intersection/terminal_$$"
"$interpreter" -u robot_agents/managed/ros1_driver.py "__name:=terminal_driver_$$" "_port:=$port" "_topic_prefix:=$topic" \
  _max_linear:=0.50 _max_angular:=1.50 _enable_motion:=true >"$log" 2>&1 &
driver=$!
for i in {1..100}; do
  if grep -Fq 'READY. Motion enabled: True' "$log"; then break; fi
  if ! kill -0 "$driver" 2>/dev/null; then break; fi
  sleep 0.2
done
if ! grep -Fq 'READY. Motion enabled: True' "$log"; then
  cat "$log"
  exit 1
fi
group_number=0
while IFS= read -r group; do
  printf '%s\n' "$group"
  if [[ "$scenario" == unsafe_left_turn && "$robot" == rosmaster_1 && "$group_number" -gt 0 ]]; then
    echo "Wait until ROSMASTER 2 has finished and is physically clear of the intersection."
  fi
  read -r -p "With the route clear and physical stop accessible, type RUN: " answer </dev/tty
  [[ "$answer" == RUN ]] || exit 1
  "$interpreter" robot_agents/managed/stage.py "$topic" "$group"
  group_number=$((group_number + 1))
done <<< "$plan"
