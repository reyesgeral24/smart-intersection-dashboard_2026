# Smart Intersection Dashboard — Windows

The Control Center previews and runs supervised scenarios with two physical ROSMASTER roles. Use this branch for the Windows setup documented in Appendix A and Appendix B of the Preliminary Design Report.

## Get the project

Open the [repository](https://github.com/reyesgeral24/smart-intersection-dashboard_2026), select the branch named in this guide, and choose **Code → Download ZIP**. Extract the archive and open the extracted folder.

| Setup | Branch |
| --- | --- |
| Windows dashboard | [`main`](https://github.com/reyesgeral24/smart-intersection-dashboard_2026/tree/main) |
| Linux dashboard | [`feat/linux`](https://github.com/reyesgeral24/smart-intersection-dashboard_2026/tree/feat/linux) |
| Scenarios from the Jetson terminal | [`terminal-scenarios`](https://github.com/reyesgeral24/smart-intersection-dashboard_2026/tree/terminal-scenarios) |

## Start the dashboard

1. Install 64-bit CPython 3.12 (recommended) with the Windows `py` launcher and enable the Windows OpenSSH Client. Use Internet access on the first run to install Python dependencies.
2. Double-click `Start-Dashboard.cmd`. It creates or reuses `.venv-dashboard` and starts the local server.
3. Open [the Control Center](http://127.0.0.1:8000). Open **Scenarios** to inspect the plans or **Robots** to connect a Jetson.

## Commission the robots

Each Jetson needs its existing ROS1 Melodic environment, `Rosmaster_Lib`, Python 3.6+ at `/usr/bin/python3`, and the `fuser`, `tar`, and `sha256sum` commands. Use the lab network and keep the robots stationary during commissioning.

Verify each Jetson’s address and SSH host-key fingerprint. The launcher creates local copies of the example settings when needed. Use `config/robots.json` for local robot settings. Where multiple USB adapters exist, use the verified motor controller’s stable `/dev/serial/by-path/` path in `serial_device`. Numeric `ttyUSB` names can change after reconnection. Keep local configuration and SSH registration files out of Git.

Open **Robots** and start the assigned card. Use **Change IP and connect** for a new or changed address. Confirm the fingerprint and authenticate in the SSH window when prompted. Wait for **Telemetry Live** before enabling movement. If SSH works but telemetry does not, check the card’s serial status and driver output.

## Preview and run scenarios

You can open **Scenarios** and inspect the programmed stage plan before connecting the robots. To run a saved plan, connect the required robots, confirm live telemetry, then use **Save → Deploy → Verify**. If you edit the plan, deploy it again and verify it. After reconnecting, verify the deployed plan again before authorizing motion.

- **Safe Left Turn:** ROSMASTER 1 approaches the stop line and holds. After operator confirmation, it executes entry, turn, and exit continuously.
- **Unsafe Left Turn:** With both cards ready and the operator at the track, use **Enable Motion** and **Start both robots**. The dashboard dispatches the opening requests in parallel. ROSMASTER 1 approaches and holds while ROSMASTER 2 crosses from N3 toward S5 continuously. Confirm that ROSMASTER 2 is stopped and clear before releasing ROSMASTER 1 to turn.
- **Forward:** ROSMASTER 2 runs two straight segments with operator confirmation between them. Check the loaded speed and distance before deployment.
- **Occluded Left Turn:** Preview the plan, document the obstacle and confirm the route before a supervised trial. Physical occlusion testing was pending at the end of Capstone I.

Use **Stop Scenario** to cancel the run, **Stop Motion** to revoke motion authorization, and **Stop Processes** to close a robot session. Keep the physical stop accessible during track operation. See [Safety and recovery](docs/SAFETY.md).

## Where to find the files

| Path | Purpose |
| --- | --- |
| `Start-Dashboard.cmd` and `scripts/start_dashboard.ps1` | Windows startup and dependency setup |
| `src/smart_intersection/` | API, SSH sessions, scenario planning and web interface |
| `config/scenarios/` | Versioned scenario defaults. Local saves can override them. |
| `robot_agents/managed/` | Driver, supervisor and movement execution on the Jetson |
| `tests/` | Dashboard and supervisory tests |
| `integrations/` and `vendor_reference/` | Optional digital twin integration code and configuration |

The Windows dashboard and scenario preview can start without Docker, CARLA, Ditto, or KUKSA. The optional integrations use files under `vendor_reference/`. Follow the [architecture guide](docs/ARCHITECTURE.md) when commissioning that stack. Keep real service credentials in local configuration.
