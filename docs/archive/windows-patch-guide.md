# Windows Patch Guide (Historical)

> This guide documents a previously distributed patch. For a new installation or current operating instructions, use the [main README](../../README.md).

1. Close the terminal running `Start-Dashboard.cmd`.
2. Extract the patch into the folder containing `Start-Dashboard.cmd` and allow the listed files to be replaced.
3. Power on the ROSMASTER, connect the laptop to the lab network, reopen the dashboard, and refresh the page.
4. In **Robots**, select **Start** or **Change IP and connect** on the correct card and enter the Jetson's current IP address.
5. In the Windows SSH terminal, verify the Jetson's host fingerprint when prompted. Enter your password if requested and keep the terminal open while using the session.
6. Check **Jetson IP**, **Serial device**, **USB ownership**, and **Telemetry** on the card. Motion starts disabled.
7. If the original controller is using the USB port, keep the robot stationary, select **Release USB**, and click **Start** again. The supervisor checks the process path, user, and port before requesting that it stop. It reports other owners or ambiguous devices and stops startup.

The dashboard keeps SSH registrations in `config/runtime/ssh/`. **Diagnostics** can look for registered Jetsons. **Start** checks the Jetson identity, USB port, and telemetry. OpenSSH handles password prompts in the terminal.

The interactive connection requires Windows OpenSSH with `ssh.exe` and `ssh-keyscan.exe`. Cards with both `ssh_target` and `machine_id` configured use their key-based SSH profile. The Jetson must allow SSH loopback port forwarding so the dashboard can transfer scripts and receive telemetry. Check the SSH window if forwarding fails.

Use the verified serial path in `config/robots.json`. With an empty `serial_device`, the dashboard looks for an identifiable device first, then checks USB and ACM ports.

## Connect by IP

When discovery fails and you know the Jetson's IP, select **Change IP and connect**. A registered card checks the saved SSH fingerprint and Jetson identity before deployment or USB access. If the attempt times out, check the laptop's network and the Jetson's current IP.

## Test Forward on ROSMASTER 2

Restart the dashboard and reconnect ROSMASTER 2 to load the updated supervisor. Go to **Scenarios → Forward · ROSMASTER 2** and review the saved speed and distance per segment for your setup. Use **Deploy → Verify**. With the track clear and the physical stop within reach, confirm clearance and click **Enable Motion** and **Run**. Click **Run next stage** once per segment, confirming when prompted. **Stop Scenario** stops the test from the dashboard.

## Files in the original patch

- `src/smart_intersection/app.py`
- `src/smart_intersection/robots.py`
- `src/smart_intersection/windows_ssh.py`
- `src/smart_intersection/static/app.js`
- `robot_agents/managed/supervisor.py`
- `APPLY_PARCHE.md (original patch filename)`
- `src/smart_intersection/scenarios.py`
- `robot_agents/managed/protocol.py`
- `config/scenarios/forward_test.json`

The original patch was checked against 26 existing tests, a JavaScript syntax check, and a local test of registration, IP changes, and bootstrap communication. Validate Windows SSH, the lab network, and the hardware on the laptop connected to the Jetson.
