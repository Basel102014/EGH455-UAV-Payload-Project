# UAV Payload for Target Detection and Air Quality Monitoring

An integrated Raspberry Pi 5 payload combining environmental sensing, onboard computer vision, a local LCD and a browser-based ground control station.

Developed by **QUT EGH455 Group 20** for a simulated industrial inspection scenario, the project brings together embedded hardware, concurrent Python software and systems engineering. The software acquires environmental data, identifies valve states, reads analogue pressure gauges and estimates position relative to ArUco markers, then presents the results through a shared dashboard.

This repository contains the team's payload software and a packaged detection model. UAV flight control and navigation are outside its scope. It is an engineering prototype; the implementation and validation limits are described below.

## Project overview

The project explores how a compact UAV payload can collect environmental and visual information during a simulated industrial inspection. A Raspberry Pi 5 coordinates the sensors, camera processing, local display and network interface, allowing an operator to view the payload's outputs from a laptop or smartphone on the same network.

The system is organised into four subsystem areas: air quality monitoring, target acquisition and image processing, web visualisation, and the enclosure and sampling mechanism. Systems engineering activities support requirements allocation, interface definition, integration and verification across these areas.

The software integrates the sensing, vision and web paths. The sampling mechanism remains disabled in the reviewed version, and full physical and flight validation requires separate test evidence.

## Integrated capabilities

| Area | Current implementation |
| --- | --- |
| Environmental monitoring | Temperature, humidity, atmospheric pressure, ambient light, proximity, three gas-channel resistances and Raspberry Pi CPU temperature. |
| Gas-equivalent estimates | Session baseline capture and log-log sensitivity-curve fits, with warmup, invalid-input and fitted-range status handling. |
| Target detection | OAK-D Lite detection pipeline using a packaged RVC2 neural-network archive for `Open`, `Closed` and `Gauge` classes, with repeated-frame confirmation. |
| Gauge analysis | Image-based analogue gauge reading, filtered pressure estimates and a latched below-threshold signal. Gauge processing runs in a separate worker. |
| ArUco analysis | Marker identification and relative-position estimates using camera intrinsics, with temporal confirmation. |
| Ground control station | Live environmental charts, annotated camera frames, target information, browser speech alerts, historical logs and remote LCD selection. |
| Local display | A 160 x 80 Enviro+ LCD showing the payload IP address or a camera view alongside Pi and environmental temperatures. |
| Persistent records | SQLite sensor, detection and system logs, plus vision JSONL records and confirmed-target images. |
| Sampling mechanism | Servo-control code is retained as commented reference code; actuation is disabled in the current entry point. |

## Architecture

The payload runs as **one Python process with multiple threads**. Each subsystem owns its hardware and exchanges data through the lock-protected objects in [`shared/state.py`](shared/state.py). This lets the LCD and dashboard consume sensor and camera outputs without opening the same devices independently.

```mermaid
flowchart TD
    MAIN[main.py - lifecycle and startup]
    ENV[Enviro+ sensors] --> AQS[AQS sensor worker]
    CAM[OAK-D Lite - on-device detection] --> IPS[IPS camera worker]
    IPS <--> ANALYSIS[Gauge worker and ArUco analysis]
    AQS --> STATE[shared.state - AQS and TAIP data]
    IPS --> STATE
    STATE --> LCD[AQS display worker]
    LCD --> DISPLAY[Enviro+ LCD]
    STATE --> BRIDGE[Web bridge]
    BRIDGE --> WEB[Flask and Socket.IO]
    WEB --> DB[(SQLite logs)]
    WEB <--> BROWSER[Ground control station browser]
    WEB -->|LCD page request| STATE
    IPS --> LOGS[Vision logs and target images]
    MAIN -.-> AQS
    MAIN -.-> IPS
    MAIN -.-> LCD
    MAIN -.-> WEB
```

The web bridge reads shared state and calls the server's ingestion functions directly. Annotated JPEG frames are sent to the browser over Socket.IO. HTTP ingestion endpoints are also available for the standalone dashboard demo.

The shared state lives in memory, so the integrated dashboard must run in the same process as AQS and IPS. The current deployment entry point is [`web/deploy/payload.service`](web/deploy/payload.service), which starts `main.py`. The older standalone Gunicorn configuration does not provide this shared-state integration.

### Air quality monitoring

The AQS sensor worker reads the hardware, applies temperature correction and publishes timestamped data. Its display worker independently handles page requests, proximity gestures and LCD rendering. Web requests take priority when a proximity gesture occurs in the same cycle.

Gas estimation waits at least **120 seconds**, then collects **20 valid reference samples**, spaced at least **0.5 seconds** apart. The reference resistance remains fixed for that session. Each channel reports its resistance ratio and an approximate gas-equivalent concentration only within the fitted curve's range. Unavailable estimates remain `None`; they are not represented as zero gas concentration.

Sensor and display errors are retried independently. Failed sensor reads retain the last successful measurement timestamp, mark the data as errored and clear numeric gas estimates. The LCD suppresses stale temperature values and ignores stale proximity input.

### Target acquisition and image processing

The OAK-D Lite runs the packaged detection network and supplies camera frames and target detections to IPS. The software confirms repeated sightings of open valves, closed valves and pressure gauges, publishes annotated images, and saves detection events and target snapshots.

Gauge analysis uses a higher-resolution camera image when available and runs in a separate worker to reduce interference with the main detection loop. Filtered gauge readings produce a pressure-threshold signal for future sampling integration. ArUco processing identifies markers and estimates relative position using camera intrinsics and the configured marker dimensions.

### Web visualisation and local interaction

The Flask and Socket.IO dashboard combines environmental charts, camera imagery, target information, browser speech alerts and searchable historical records. SQLite stores timestamped sensor readings, target detections and system events. The web bridge connects these functions to the shared sensor and vision state.

The Enviro+ LCD provides an onboard interface for checking the payload's IP address, camera output and temperatures. Operators can switch pages using the proximity sensor or dashboard controls.

## Technical stack

| Layer | Technologies |
| --- | --- |
| Embedded platform | Raspberry Pi 5, Pimoroni Enviro+, OAK-D Lite, I2C/SPI sensor and display interfaces |
| Application | Python, threads, events, locks and structured shared state |
| Vision | DepthAI 3.9.0, RVC2 model archive, OpenCV, NumPy |
| Sensors and LCD | Enviro+ drivers, BME280, LTR-559, MiCS-6814, ST7735 and Pillow |
| Dashboard | Flask 3.0.3, Flask-SocketIO 5.3.6, JavaScript, Chart.js, HTML and CSS |
| Storage and deployment | SQLite, JSONL, JPEG snapshots, systemd and an optional NGINX reverse proxy |
| Testing | Python `unittest`, mocked hardware, threaded simulations and device diagnostics |

## Repository guide

```text
main.py                         Integrated application entry point
requirements.txt                Payload Python dependencies
models/                         Packaged RVC2 detection model
shared/
  config.py                     Vision configuration and output rates
  state.py                      Shared sensor, vision and LCD-command state
subsystems/
  aqs/                          Sensors, gas estimates, LCD and AQS tests
  ips/                          Camera pipeline, rendering and target tracking
    gauge_aruco/                Gauge reading and ArUco processing
  drill/                        Disabled servo-control reference code
web/
  bridge.py                     Shared-state to dashboard integration
  server.py                     Flask routes and Socket.IO events
  db.py                         SQLite storage and queries
  mock_data_generator.py        Standalone dashboard demo data
  templates/ and static/        Browser interface
  deploy/                       Service and reverse-proxy configurations
```

Runtime output is written under `logs/`: vision records in `logs/ips/` and the dashboard database in `logs/web/`. `GCS_DB_DIR` can override the database directory.

## Running the software

Use Python **3.10 or newer**. The complete payload requires the Raspberry Pi, connected Enviro+ hardware, an OAK-D Lite and the appropriate device drivers and permissions. Installing Python packages alone does not configure I2C, SPI or camera access.

### Integrated payload on the Pi

From the repository root, in an environment configured for the hardware:

```bash
python -m pip install -r requirements.txt
python main.py
```

Open `http://<pi-ip>:5000` from a device on the same network. The LCD's IP page provides the address. Keep the gas sensor in clean reference air during warmup and baseline capture. Press `Ctrl+C` to request shutdown.

For integration work without the camera:

```bash
python main.py --mock
```

`--mock` replaces the IPS camera input and detections only. It still initialises AQS hardware, so it is not a complete desktop simulation.

### Dashboard demo without payload hardware

In a separate Python environment, install the web and demo dependencies:

```bash
python -m pip install flask==3.0.3 flask-socketio==5.3.6 python-socketio==5.11.2 simple-websocket==1.0.0 requests pillow
python -m web.server
```

In a second terminal using the same environment and repository root:

```bash
python web/mock_data_generator.py
```

Open `http://localhost:5000`. This mode displays synthetic readings, detections and images; it does not exercise the sensors or vision model.

## Testing and validation

The AQS includes tests for gas-curve calculations, warmup and reference capture, sensor/display recovery, thread lifecycle, shared-state copying and concurrency, proximity controls, and LCD rendering.

To run the selected suites without hardware:

```bash
python -m pip install numpy "pillow>=10.1"
python -B subsystems/aqs/tests/run_hardware_free.py
```

Use this runner rather than unrestricted test discovery: other files in the same directory are diagnostics that import real Pi drivers. Optional LCD previews can be generated with `--render-dir logs/aqs-test-previews`.

**Review snapshot - 23 October 2026:** the hardware-free runner was executed against source from `main` at commit [`6f9a5ac`](https://github.com/Basel102014/EGH455-UAV-Payload-Project/commit/6f9a5ac61fc007dcd7975d3814bd4fa9275d76fa). Of 50 tests, 49 passed and one recovery test errored with `StopIteration` from its mocked clock. This is not a fully passing test result.

Hardware diagnostics and their operating instructions are documented in the [AQS README](subsystems/aqs/README.md). Desktop simulations do not establish physical measurement accuracy, electrical bus recovery, flight performance or completed system acceptance testing.

## Current limitations

- **Gas sensing is approximate.** The MiCS-6814 channels respond to multiple gases. Datasheet fits and a startup ambient-air reference do not establish calibrated, selective gas concentrations. These values are for prototype evaluation, not safety-critical gas monitoring. Temperature correction also requires validation against a reference instrument in the installed configuration.
- **Drilling is not enabled.** Both the servo implementation and its calls in `main.py` are commented out. The vision code exposes a pressure-threshold latch, but the active application does not implement a complete landing-gated sampling sequence.
- **Vision results depend on calibration and conditions.** Gauge geometry, camera intrinsics, marker dimensions, viewing angle and image quality affect the results. The repository does not include a training dataset, training pipeline or published detection-accuracy benchmark.
- **Web freshness handling is incomplete.** AQS shared state and the LCD handle sensor errors explicitly, but the web bridge forwards readings based on changes to the measurement timestamp. An error that retains that timestamp is not immediately propagated to the dashboard.
- **Performance settings are not acceptance evidence.** Configured frame rates and polling intervals do not prove end-to-end latency, continuous operation or performance during flight. Payload mass, enclosure protection and physical sampling results require separate measurements and demonstrations; CAD files and a complete acceptance evidence package are not included here.
- **Deployment remains a local prototype.** The application uses Flask's built-in server and has no application-level authentication. Some subsystem documentation still contains older scaffold instructions; the entry points above reflect the reviewed code.

## Team and acknowledgements

This was a collaborative **Queensland University of Technology EGH455** project. The team's allocated roles were:

| Team member | Role |
| --- | --- |
| Bailey Rossiter | Project Manager and Air Quality Subsystem |
| Tichaona Mtedza | Web Visualisation and Interface |
| Oliver MacAllan | Target Acquisition and Image Processing |
| Griffin Dent | Target Acquisition and Image Processing |
| Logan Muller | Drilling Mechanism and Enclosure |

The project was developed in the context of the QUT Airborne Systems Lab teaching brief. Customer needs and system requirements informed the design and verification planning. University project documents are not reproduced in this README.

The repository includes an [MIT licence](LICENSE). Third-party libraries and model assets may have their own licensing terms; the repository licence does not replace those terms or cover university reference documents.
