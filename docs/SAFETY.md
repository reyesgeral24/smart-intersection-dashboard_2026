# Safety and Recovery

Physical commissioning requires an operator at the track with an independent physical emergency stop. The web stop commands rely on the endpoint, network and driver. Keep the track clear, especially while measuring actual stopping distance.

| Action | Effect |
| --- | --- |
| Start or automatic reconnect | Bring up ROS1 and board telemetry with the motion gate closed |
| Enable Motion | Arm the supervisor after fresh read-only telemetry. The motion gate remains closed |
| Run | Bind the operator session to the verified scenario and robot |
| Run next stage | Check authorization, fresh telemetry and remote revision, then open the gate for one timed stage |
| Stop Motion or Disable Motion | Close the gate, stop the stage and revoke authorization |
| Stop Scenario | Cancel the remaining stages and revoke authorization |
| Stop Processes | End the SSH lease and stop processes owned by that session |
| Browser, SSH or telemetry loss | Expire the related lease and stop the managed stage. Recovery stays read-only |

The supervisor sends zero commands at stage exit and closes the motion gate. The driver requests zero if commands stop arriving for 0.30 s. The Jetson expects SSH heartbeats within 1.5 s and the driver expires the local supervisor lease after 1.5 s. The laptop also expires an active operator lease when the foreground browser stops renewing it. These are software timeouts. Physical braking time, firmware behavior, USB removal and scheduling delays must be measured on both units.

An existing ROS master is reused and left running. Only children started by the session are terminated through its own process groups. For port conflicts, start with **Diagnostics** while stationary and check the actual character device and owning service. The optional original-controller takeover matches the vendor program path, interpreter and same user before signalling the current process, saves `~/rosmaster_original_restore.json`, and refuses a competing or unrecognized owner. After Stop Processes and physically verifying the robot is stationary, restore it on the Jetson with the `restore_original.sh` from the active revision and the verified serial path. Keep robot network interfaces isolated from untrusted access. Retain the original vendor installation for recovery.

The physical command path is separate from digital-twin safety measurements. A predicted TTC, MQTT event, CARLA result or remote ingest cannot authorize R2 motion in this dashboard.
