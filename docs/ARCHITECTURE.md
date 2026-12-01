# Architecture and Integration

```mermaid
flowchart TD
  Browser["Local Control Center"] --> API["FastAPI"]
  API --> SSH["Two independent SSH sessions"]
  SSH --> ROS["ROS1 supervisor and driver"]
  ROS --> API
  API --> Broker["KUKSA write and readback"]
  Broker --> Ditto["Eclipse Ditto"]
  ROS --> MQTT["Optional ROS1 MQTT bridge"]
  MQTT --> Ditto
  Ditto --> CARLA["CARLA mirror with calibrated pose"]
  API --> DB["SQLite events and CSV"]
```

## Existing stack

Use **Infrastructure** to probe Ditto with HTTP, Mosquitto with a real MQTT connection handshake and CARLA with a version RPC. Per-robot KUKSA checks require the configured signal metadata and a reachable Ditto Thing. During transfer the relay matches KUKSA readback before writing the dedicated Ditto feature.

Configure existing Docker Compose projects under `config/local.json → infrastructure.compose_projects`. Each entry has `project` and `file`. Use the original project name and file of an already installed stack. Add the existing KUKSA Compose project separately if it has its own identity. Leave the list empty when the services are operated elsewhere. Use **Start configured services** or opt into `start_on_launch`.

The project includes the supplied Compose, Mosquitto and nginx files in `vendor_reference/intersection-digital-twin/docker`. For an isolated fresh deployment, the Ditto/MQTT entry can use project `intersection-digital-twin-2027` and file `vendor_reference/intersection-digital-twin/docker/docker-compose.yml`. This is the existing stack definition. Its development gateway and broker configuration are intended for a trusted lab network. Confirm available ports and keep a single stack. The dashboard checks local TCP bindings before launch, uses `--no-recreate`, and tracks the newly started services so shutdown leaves previously running services and volumes in place. Select locally managed Compose only for the dashboard's local Docker context.

Once Ditto responds, **Provision Ditto** uses the existing repository policy, Thing and MQTT connection definitions to create missing entries. Set `DITTO_DEVOPS_PASSWORD` in the launcher environment. Set `DITTO_DEVOPS_USER`, `DITTO_USER`, and `DITTO_PASSWORD` if your deployment requires them. Existing Things and their safety gates are preserved. A newly created physical gate starts latched. If the existing Ditto base differs from localhost, set `infrastructure.ditto.base_url` and `url` to its root and Thing list respectively. The MQTT check reports CONNECT status and accepts the upstream lab listener configuration. For authenticated production middleware, use its own configured health endpoint or tooling.

## Managed ROS1 → KUKSA → Ditto

Install the optional laptop dependencies while online:

```powershell
.\.venv-dashboard\Scripts\python.exe -m pip install -r requirements-pipeline.txt
```

Register separate string sensors in the **existing** KUKSA VSS tree, one per robot. Extend the active tree with:

```powershell
.\.venv-dashboard\Scripts\python.exe integrations/start_control/merge_vss.py current_vss.json extended_vss.json
```

Use the existing broker's VSS settings to load the resulting file. Configure `infrastructure.pipelines.rosmaster_1` and `infrastructure.pipelines.rosmaster_2`. Example for the first robot:

```json
{
  "kuksa_host": "127.0.0.1",
  "kuksa_port": 55555,
  "kuksa_path": "Vehicle.Capstone.Rosmaster1TelemetryJson",
  "kuksa_transport": "insecure",
  "ditto_url": "http://localhost:8080",
  "ditto_thing_id": "org.example:vehicle_ml",
  "ditto_feature": "rosmasterTelemetry",
  "ditto_user": "ditto",
  "ditto_password_env": "DITTO_PASSWORD",
  "stale_after_s": 2.0
}
```

Use `Vehicle.Capstone.Rosmaster2TelemetryJson` and `org.example:human_vehicle` for robot 2. For TLS configure `kuksa_transport: "tls"`, `kuksa_ca_file` and the token in `KUKSA_TOKEN` if required. The pipeline includes a session ID, sequence, native telemetry and timing fields. Receiver time indicates freshness. Clock calibration is required for one-way latency and raw motion values are not a measured trajectory.

## ROS1 → Mosquitto → Ditto → CARLA

The optional telemetry bridge is sent to each Jetson with the normal managed bundle. Add the MQTT broker LAN hostname/address and port to the robot's `mqtt_pose` object. Example:

```json
{
  "host": "lab-broker.local",
  "port": 1883,
  "odom_topic": "/odom",
  "pose_validated": false
}
```

Verify that the ROS interpreter on the Jetson also has Paho MQTT and can resolve the broker. On the original Python 3.6 environment use a compatible Paho release, such as 1.6.1. Click **Start MQTT Bridge** in the robot card after connecting. The bridge uses the session's private ROS topic prefix and the team's MQTT/Ditto contract. Check the advancing `Telemetry` feature in Ditto. Bring your own odometry publisher and mount, frame and clock calibration. Set `pose_validated` only after verifying the measurement. The bridge then publishes a separate fresh `pose` feature. Leave the KUKSA relay on its dedicated `rosmasterTelemetry` feature so the two paths never write the same property.

For CARLA set `infrastructure.carla.host`, `port`, `python` (the interpreter with version-matched CARLA, NumPy, Pygame and Requests), `map`, and optionally `server_command` as an argument array pointing to your installed CARLA server executable. An already running server is reused. Set `mirror_thing` to `vehicle_ml` or `human_vehicle` and `pose_validated: true` after checking the actual pose and frame. The dashboard starts the reused mirror through an adapter that requires the upstream pose timestamp and disables its command-derived fallback. The simulator world and clock must be supplied by CARLA or the upstream scenario runner. The Control Center itself displays a static track schematic and verified connection status. The upstream Pygame window renders the mirror.

## Results and AI Safety

`POST /api/ai/tracks/{robot}` accepts calibrated points and velocities in a common SI frame or separately labelled simulation data. Send `X-Ingest-Token` with `SI_INGEST_TOKEN` from the launch environment. Input includes `source`, `frame`, a UNIX `timestamp`, `x`, `y`, `vx`, `vy`, and footprint `radius`. Optional `occluded` is an observation supplied by the source. Use `synchronized_clock` only after checking clock synchronization. Unpaired, stale, occluded or frame-mismatched data gives no TTC. Accepted synchronized timestamps yield estimated one-way latency. Deployment and verification record round-trip timing independently.

Implemented analytics are constant-velocity circle-overlap TTC, current clearance, minimum sampled clearance and a 2 s advisory risk flag. Occlusion transitions are logged from the tracker. Camera/LiDAR fusion, automatic occlusion detection, validated R2 odometry and automatic physical safety response are pending. The export includes lifecycle actions, configuration revisions, stage results, advisory predictions and latency. Open **AI Safety → Export experiment log**.
