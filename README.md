# Smart Intersection — Jetson Terminal Scenarios

Use this branch to preview and run physical ROSMASTER scenarios directly from the Jetson terminal. The dashboard runs separately on the Windows or Linux branches.

## Get the project

Open the [repository](https://github.com/reyesgeral24/smart-intersection-dashboard_2026), select the branch named in this guide, and choose **Code → Download ZIP**. Extract the archive and open the extracted folder.

| Setup | Branch |
| --- | --- |
| Windows dashboard | [`main`](https://github.com/reyesgeral24/smart-intersection-dashboard_2026/tree/main) |
| Linux dashboard | [`feat/linux`](https://github.com/reyesgeral24/smart-intersection-dashboard_2026/tree/feat/linux) |
| Scenarios from the Jetson terminal | [`terminal-scenarios`](https://github.com/reyesgeral24/smart-intersection-dashboard_2026/tree/terminal-scenarios) |

## Prerequisites and preview

Open an interactive Bash terminal on the Jetson in the extracted repository folder. Preview requires Python 3. Physical execution also requires ROS1 Melodic at `/opt/ros/melodic/setup.bash`, the ROS message packages, `Rosmaster_Lib`, pyserial, and `fuser`.

Preview a plan without enabling motion:

```bash
bash scripts/run-jetson.sh safe_left_turn rosmaster_1
bash scripts/run-jetson.sh unsafe_left_turn rosmaster_1
bash scripts/run-jetson.sh unsafe_left_turn rosmaster_2
bash scripts/run-jetson.sh occluded_left_turn rosmaster_1
bash scripts/run-jetson.sh forward_test rosmaster_2
```

The preview prints one line per movement group with labels, linear speed, turn rate and duration. The branch uses the versioned JSON under `config/scenarios/`. Dashboard settings saved on another computer do not change these files.

## Run a supervised track trial

Stop the managed dashboard session for the selected robot and release its motor controller through the existing controller’s normal shutdown procedure. Verify the correct serial device for that Jetson and keep the physical stop accessible.

Append `--execute` and the verified full serial path from `/dev/serial/by-path/` to a preview command. For example, after assigning the real path to `SERIAL_PATH`:

```bash
bash scripts/run-jetson.sh safe_left_turn rosmaster_1 --execute "$SERIAL_PATH"
```

Type `RUN` at the terminal prompt to authorize each movement group. Use Ctrl+C to cancel the terminal run. Use the physical stop when an immediate stop must be independent of the terminal or network.

| Scenario | Procedure |
| --- | --- |
| Safe | ROSMASTER 1 approaches and holds at the line. Confirm again for the continuous entry, turn and exit. |
| Unsafe | Use one terminal per Jetson. Coordinate the start manually. ROSMASTER 1 holds at the line while ROSMASTER 2 crosses continuously. Visually verify clearance before authorizing ROSMASTER 1’s turn. |
| Occluded | ROSMASTER 1 runs the turn plan. ROSMASTER 2 stays stationary. Document the obstruction and confirm the route before authorizing motion. |
| Forward | ROSMASTER 2 runs two straight segments with operator confirmation between them. |

The runner is `scripts/run-jetson.sh`. The plan builder is `scripts/plan.py`, and versioned scenario settings are under `config/scenarios/`.
