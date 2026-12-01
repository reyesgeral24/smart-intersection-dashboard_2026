# Smart Intersection

Safe & Smart Digital Twin of an Urban Intersection. The local Control Center connects to two ROSMASTER R2 Jetsons, manages supervised ROS1 Melodic movement stages, relays telemetry into the digital twin, and exports experiment results.

## Start the Windows Control Center

1. Extract this project to a writable folder. Install 64-bit CPython 3.12 with the Windows `py` launcher. Install OpenSSH Client for robot access and Docker Desktop if this computer will manage Compose.
2. Double-click **Start-Dashboard.cmd**. On first launch it creates `.venv-dashboard`, installs the dashboard dependencies, copies the example configuration if needed, and opens [the local Control Center](http://127.0.0.1:8000). Do the first launch with Internet access. Subsequent launches reuse the environment.
3. Open **Robots** to see both independent sessions and **Scenarios** to preview the physical plans. Preview and editing work before connecting any robot.

Linux and macOS development launch from the project root:

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
PYTHONPATH=src:. python -m uvicorn smart_intersection.app:app --host 127.0.0.1 --port 8000
```

Run one backend worker on loopback. Close the server with Ctrl+C for controlled cleanup. Use an isolated lab network for ROS, MQTT and the development Ditto stack.

## Pair the Jetsons once

Each Jetson must already have Ubuntu with ROS1 Melodic, its working ROS environment, the vendor `Rosmaster_Lib`, Python 3.6+ at `/usr/bin/python3`, and `fuser`, `tar`, and `sha256sum`. The active ROS interpreter may be the Jetson's existing Python 2 or 3 environment. The remote shell searches for an interpreter that can import ROS and the board library together.

1. Power up each Jetson and verify its own SSH host-key fingerprint. Configure key authentication with Windows OpenSSH or an SSH agent. Connect to each once interactively to establish trust and run `cat /etc/machine-id` on that Jetson. Record the unique identity for the corresponding robot.
2. Edit `config/robots.json`. Set `ssh_target` to the verified SSH user and stable hostname, such as `jetson@robot-one.local`, and copy that robot's identity into `machine_id`. A DHCP reservation or lab DNS name is another option. Start checks the remote identity before creating any files. If local DNS cannot follow DHCP changes, update that robot's configured target.
3. Set `ros_overlay` to the Jetson's actual absolute workspace `devel/setup.bash` if needed. Leave `serial_device` blank to resolve a single stable `/dev/serial/by-id` device or a single USB/ACM adapter. If multiple devices exist, choose the verified by-id path. Keep the existing conservative command caps until physical calibration.
4. Restart the dashboard. With both robots stationary, press **Diagnostics**, then **Start** on each robot. Watch the SSH connection, serial device, driver output, board voltage and live sequence. Optional `autoconnect: true` starts a read-only session when the dashboard starts.

**Start sends the software automatically.** The dashboard packages the managed driver, ROS bootstrap, supervisor, exporter, bridge and the selected robot's movement script. It transfers and verifies the files under `~/.smart-intersection/<revision>` over SSH. The next Start or Restart installs a new revision when the package changes. A Wi-Fi interruption starts a fresh read-only session when SSH becomes reachable again. Reconnect invalidates verification and discards motion authorization.

USB detection checks for owners. Stop a conflicting service through its normal service manager while the robot is stationary. If commissioning the identified same-user vendor controller from the original package, `takeover_original` is an explicit per-robot option. The supervisor identifies the current command and user before signalling it and writes a restore record. Read [Safety and recovery](docs/SAFETY.md) before using this option.

## Run a supervised scenario

1. In **Scenarios**, select a track configuration. Edit parameters and **Save**. The page shows the per-robot timed stage plan. The Safe and Unsafe demo plans and matching manual stage recipes use 0.50 m/s and 1.50 rad/s for the turn. The example robot profiles permit up to 0.50 m/s and 1.50 rad/s. Before deployment use settings within both robots' validated limits. These are command settings and require physical calibration.
2. **Deploy** to the listed robots, then **Verify**. Plans are written atomically on each Jetson. The dashboard compares exact remote bytes and digest with the selected revision. Changing a field or reconnecting requires another verification before execution. A changed scenario requires redeployment.
3. At the track, confirm clearance with a physical stop accessible. Choose the moving robot, check the operator confirmation and click **Enable Motion**, then **Run**. Confirm again for **Run next stage**. The Jetson reads the deployed plan again and starts only the selected stage. The vehicle is commanded to stop after each stage. Keep the supervising tab in the foreground during the run.
4. Use **Stop Motion** to stop movement and revoke authorization, **Stop Scenario** to cancel the sequence, or **Stop Processes** to close the managed robot session. **Restart** returns to read-only. Use the physical stop whenever the vehicle must be stopped independently of the network.

The [scenario and geometry guide](docs/SCENARIOS.md) covers the approach-and-hold conflict demonstration and the obstacle measurements. The [architecture guide](docs/ARCHITECTURE.md) covers Docker, KUKSA, Mosquitto, Ditto, the optional ROS1 bridge and CARLA.

## Tests

```powershell
.\.venv-dashboard\Scripts\python.exe -m pip install -r requirements-dev.txt -r requirements-pipeline.txt pytest
$env:PYTHONPATH = "$pwd\src;$pwd"
.\.venv-dashboard\Scripts\python.exe -m pytest -q tests robot_agents/managed/tests integrations/start_control/tests
```

Use `PYTHONPATH=src:.` on Linux. The full vendored integration suite is run separately from its directory with its own dependencies. The included Windows CARLA wheel is for CPython 3.10 x64. Hardware, simulator server, and Windows commissioning remain necessary. See the accompanying test report for observed results and the remaining lab checks.
