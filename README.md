# Smart Intersection terminal scenarios

Run the lab scenarios from the Jetson terminal using the same versioned recipes as the dashboard. Prerequisites are Python 3, ROS Melodic, the ROS message packages, Rosmaster_Lib, pyserial and fuser.

## Preview

From the package directory, run:

```bash
bash scripts/run-jetson.sh safe_left_turn rosmaster_1
bash scripts/run-jetson.sh unsafe_left_turn rosmaster_1
bash scripts/run-jetson.sh unsafe_left_turn rosmaster_2
bash scripts/run-jetson.sh occluded_left_turn rosmaster_1
bash scripts/run-jetson.sh forward_test rosmaster_2
```

## Execute on the lab track

Stop the dashboard session for the robot and release its motor board from any other controller. Append `--execute` and the verified device path from `/dev/serial/by-path/` to the required preview command. Type `RUN` to authorize each movement group. Keep the physical stop accessible.

- **Safe:** ROSMASTER 1 approaches from S6, holds at the line for confirmation, then completes the turn and exit continuously.
- **Unsafe:** Use a separate terminal on each Jetson. ROSMASTER 1 holds at the line and ROSMASTER 2 traverses N3 to S5 as one movement group. Confirm ROSMASTER 2 is physically clear before releasing ROSMASTER 1 to turn. Coordination is manual.
- **Occluded:** ROSMASTER 1 carries out the turn. ROSMASTER 2 stays stationary. Measure the obstruction and confirm the route is clear before releasing the turn.
- **Forward:** ROSMASTER 2 moves through two straight segments, with confirmation between them.
