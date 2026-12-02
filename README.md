# Smart Intersection

The Control Center connects to two ROSMASTER R2 Jetsons and supervises robot movement.

## Quick start

### Linux

1. Install CPython 3.10–3.13, `python3-venv`, and OpenSSH Client.
2. Create an SSH key if needed: `ssh-keygen -t ed25519`.
3. On the Jetson console, check its host-key fingerprint:
   `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`.
   Compare this with the fingerprint shown on your first SSH connection.
4. Copy your key and verify key-only login:

```bash
read -r -p "Jetson IP: " JETSON_IP
ssh-copy-id -i ~/.ssh/id_ed25519.pub "jetson@$JETSON_IP"
ssh -T -o BatchMode=yes -o StrictHostKeyChecking=yes \
  -o IdentitiesOnly=yes -i ~/.ssh/id_ed25519 \
  -o ConnectTimeout=4 "jetson@$JETSON_IP" true
```

If the key has a passphrase, run `ssh-add ~/.ssh/id_ed25519` before the test. The last command must succeed without a password prompt. Replace `jetson` if needed.

If SSH reports `bad ownership or modes for directory /home/jetson`, log in to the Jetson and run:

```bash
sudo chown "$(id -un)" "$HOME"
sudo chmod go-w "$HOME"
```

5. From the repository folder, start the dashboard:

```bash
./Start-Dashboard.sh
```

6. Open **Robots** and click **Start**. Use **Change IP and connect** if the Jetson's address changes.

### Windows

1. Install 64-bit CPython 3.12, the `py` launcher, and OpenSSH Client.
2. Run **Start-Dashboard.cmd** from the repository folder.
3. Open **Robots**, click **Start**, and enter the Jetson IP.
4. Verify the host-key fingerprint against the Jetson console, then authenticate with its password.

Key authentication is optional on Windows. To use it, run `ssh-keygen -t ed25519`, load the key with `ssh-add "$env:USERPROFILE\.ssh\id_ed25519"`, and add its `.pub` contents to the Jetson user's `~/.ssh/authorized_keys`.

Both launchers install requirements on first run and reuse the environment afterward. The dashboard is at `http://127.0.0.1:8000`; close it with Ctrl+C. Do not run the Linux launcher with `sudo`.

## First robot connection

Each Jetson needs Ubuntu, ROS1 Melodic, the vendor `Rosmaster_Lib`, Python 3.6+ at `/usr/bin/python3`, and `fuser`, `tar`, and `sha256sum`.

1. On either OS, pair through **Robots**. Linux records the identity in the browser; Windows opens an SSH terminal for authentication.
2. For a preconfigured connection, set `ssh_target` and `machine_id` in `config/robots.json`. Set `ros_overlay` or `serial_device` only if the defaults do not match.
3. Keep both robots stationary. Open **Diagnostics**, then click **Start** on each robot.

Start deploys and verifies the required software. Reconnection after Wi-Fi loss is read-only and requires new verification. Read [Safety and recovery](docs/SAFETY.md) before physical operation; keep a physical stop accessible.

## More information

- [Scenario and geometry guide](docs/SCENARIOS.md)
- [Architecture guide](docs/ARCHITECTURE.md)
