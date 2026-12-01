# GitHub Preparation

Keep `config/*.example.json`, the versioned scenario defaults, code, docs and tests. The local configuration, Python environment, Jetson identity, credential values, experiment database and runtime logs are excluded. Review the upstream team's permissions and attribution before publicly republishing the vendor snapshot and its packaged CARLA client. Git history, generated caches and local experiments are outside this deliverable.

## Provenance

| Source | Reused material |
| --- | --- |
| SmartIntersection_Control_Center | FastAPI and static dashboard layout, scenario defaults and docs |
| ROSMASTER_Start_Control_Updated | ROS process supervision, USB ownership checks, telemetry export and KUKSA/Ditto SDK path |
| rosmaster_pair_016 | Per-robot manual recipes and readiness-controlled stage execution |
| rosmaster_ros1 | Vendor hardware adapter, audited Twist driver and regression tests |
| SmartIntersection_Telemetry_Bridge | ROS1 sensor and MQTT/Ditto bridge |
| Intersection-Digital-Twin-2027 | Current attached integration source, Docker stack, CARLA mirror, configuration and simulation tests |

The attached pairing, driver and current integration ZIPs were byte-identical to the corresponding retrieved archives. The older Portfolio Ready and scenario packages were inspected for compatibility with the current Control Center and geometry. The project dashboard and managed adapters use the attached Control Center and current integration sources.
