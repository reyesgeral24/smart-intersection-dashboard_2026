# Physical Scenarios

The lab track uses 24 square pads. Each is 0.60 m on a side. The ROSMASTER footprint is 0.34 m long and 0.19 m wide. ROSMASTER 1 starts centered at S6, facing the intersection. The south edge is 1.80 m from the stop line. The initial robot center is 0.30 m from that edge. Subtract its 0.17 m half-length and 0.05 m of buffer to get a 1.28 m nominal approach.

| Scenario | ROSMASTER 1 | ROSMASTER 2 | Before running |
| --- | --- | --- | --- |
| Safe Left Turn | Approach from S6 and stop at the line, then enter, turn 90° left and exit to W5 continuously | Outside the active route | Confirm the route is clear |
| Unsafe Left Turn | Approach the stop line and hold until the operator confirms that the crossing is clear | Drive from N3 through C3 toward S5, executing both 1.80 m segments continuously | Confirm both robots are ready and the physical stop is accessible |
| Occluded Left Turn | Same timed turn recipe as Safe, with operator confirmation at each stage | Stationary in its measured position | Record the start pad and the obstruction dimensions and position |

For Unsafe Left Turn, Start both robots dispatches the opening requests in parallel. ROSMASTER 1 approaches and holds while ROSMASTER 2 crosses continuously. After ROSMASTER 2 is stopped and physically clear of the intersection, the operator confirms clearance before releasing ROSMASTER 1 to turn. The occluded variant has an intentionally blank obstruction geometry until the team measures it. The UI has no automatic occlusion-based movement authorization.

The curve combines forward velocity with yaw rate. The nominal radius is speed divided by yaw rate, capped at 0.333 m to preserve the supplied route geometry. Segment time uses commanded values. Encoder feedback, tire slip compensation and closed-loop stopping at the line require separate physical validation. Each movement stage is limited to 25 seconds. Session authorization expires while waiting and ends when the run finishes.

Source recipes and manual entry points were retained in `robot_agents/rosmaster_1/movement_test.py` and `robot_agents/rosmaster_2/movement_test.py`. In dashboard mode, the supervisor supplies the verified stage and uses the matching script's ROS publishing and telemetry checks. The standalone manual recipes are reference commands for the original lab setup. Run only one robot-control stack per Jetson.

Scenario files under `config/scenarios` are the versioned defaults. The dashboard saves edits under `config/runtime/scenarios`. Deploy writes a canonical JSON file per robot under `~/.smart-intersection/<robot>/plans`. The remote bytes are compared during Verify, Run and each stage. Saving or reconnecting invalidates the dashboard's verification. A partial deployment never authorizes a run.
