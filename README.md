# Smart Intersection Dashboard — Linux

This branch provides the Linux launcher and SSH connection workflow for the web dashboard. It supports previewing robot-specific plans and running supervised ROSMASTER scenarios.

## Get the project

Open the [repository](https://github.com/reyesgeral24/smart-intersection-dashboard_2026), select the branch named in this guide, and choose **Code → Download ZIP**. Extract the archive and open the extracted folder.

| Setup | Branch |
| --- | --- |
| Windows dashboard | [`main`](https://github.com/reyesgeral24/smart-intersection-dashboard_2026/tree/main) |
| Linux dashboard | [`feat/linux`](https://github.com/reyesgeral24/smart-intersection-dashboard_2026/tree/feat/linux) |
| Scenarios from the Jetson terminal | [`terminal-scenarios`](https://github.com/reyesgeral24/smart-intersection-dashboard_2026/tree/terminal-scenarios) |

## Start the dashboard

1. Install CPython 3.10–3.13, Python venv support, Bash, GNU coreutils, and OpenSSH Client. Use Internet access on the first run to install dependencies.
2. From the extracted repository folder, run:

   ```bash
   bash Start-Dashboard.sh
   ```

3. Open [the Control Center](http://127.0.0.1:8000) if a browser window does not open automatically. Press **Ctrl+C** in the launcher terminal to shut down the local server. Run the launcher as your normal user.

## Commission the robots

Each Jetson needs its existing ROS1 Melodic environment, `Rosmaster_Lib`, Python 3.6+ at `/usr/bin/python3`, and the `fuser`, `tar`, and `sha256sum` commands. Use the lab network and keep the robots stationary during commissioning.

Verify each Jetson’s address and SSH host-key fingerprint. The launcher creates local copies of the example settings when needed. Use `config/robots.json` for local robot settings. Where multiple USB adapters exist, use the verified motor controller’s stable `/dev/serial/by-path/` path in `serial_device`. Numeric `ttyUSB` names can change after reconnection. Keep local configuration and SSH registration files out of Git.

## Set up Linux SSH access

The Linux dashboard uses noninteractive SSH key authentication. Follow these steps for each Jetson:

1. Create an Ed25519 SSH key if needed with `ssh-keygen -t ed25519`. Check the Jetson host-key fingerprint from a trusted console before accepting it in SSH.
2. Set `JETSON_IP` to the verified Jetson address and copy the public key. Replace `jetson` if the lab uses a different account.

   ```bash
   read -r -p 'Jetson IP: ' JETSON_IP
   ssh-copy-id -i ~/.ssh/id_ed25519.pub "jetson@$JETSON_IP"
   ssh -T -o BatchMode=yes -o StrictHostKeyChecking=yes "jetson@$JETSON_IP" true
   ```

3. If your key has a passphrase, load it into your running SSH agent with `ssh-add ~/.ssh/id_ed25519`. The final SSH command above should exit successfully without a password prompt.
4. In **Robots**, select **Start** or **Change IP and connect** for the intended robot. Wait for **Telemetry Live**.

## Preview and run scenarios

You can open **Scenarios** and inspect the programmed stage plan before connecting the robots. To run a saved plan, connect the required robots, confirm live telemetry, then use **Save → Deploy → Verify**. If you edit the plan, deploy it again and verify it. After reconnecting, verify the deployed plan again before authorizing motion.

- **Safe Left Turn:** ROSMASTER 1 approaches the stop line and holds. After operator confirmation, it executes entry, turn, and exit continuously.
- **Unsafe Left Turn:** With both cards ready and the operator at the track, use **Enable Motion** and **Start both robots**. The dashboard dispatches the opening requests in parallel. ROSMASTER 1 approaches and holds while ROSMASTER 2 crosses from N3 toward S5 continuously. Confirm that ROSMASTER 2 is stopped and clear before releasing ROSMASTER 1 to turn.
- **Forward:** ROSMASTER 2 runs two straight segments with operator confirmation between them. Check the loaded speed and distance before deployment.
- **Occluded Left Turn:** Preview the plan, document the obstacle and confirm the route before a supervised trial. Physical occlusion testing was pending at the end of Capstone I.

Use **Stop Scenario** to cancel the run, **Stop Motion** to revoke motion authorization, and **Stop Processes** to close a robot session. Keep the physical stop accessible during track operation. See [Safety and recovery](docs/SAFETY.md).

## Scope of this branch

The Linux launcher is `Start-Dashboard.sh` and SSH handling is in `src/smart_intersection/ssh.py`. This branch omits the `vendor_reference/` bundle used by the optional CARLA and Ditto infrastructure integrations. Use the Windows `main` guide if reviewing the PDR’s Appendix A and Appendix B. See [scenario geometry](docs/SCENARIOS.md) for the track layout.
