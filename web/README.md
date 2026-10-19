# WVIS: web dashboard (integrated into the payload repo)

**How it plugs in.** `main.py` calls `web.start_server()`, which starts the Flask/Socket.IO
dashboard on port 5000 in a thread of the same process, plus `web/bridge.py`, which reads
`shared.state` and pushes it to the browser:

| Source | Becomes |
|---|---|
| `aqs.latest()` (1 Hz) | live gauges/charts + SQLite log. Gas shows the AQS's estimated ppm for CO, NO2 and NH3 ("warming up" / baseline status until the estimator is ready) |
| `taip.wait_jpeg()` | live video feed (every new annotated frame, no extra throttling) |
| `taip.events_since()` | valve (Open/Closed) and gauge cards, spoken alerts, SQLite log |
| `taip.latest()["analysis"]["aruco"]` | ArUCO card (`id`, `x`, `y`, `z`) |
| Payload Controls tab -> `aqs.set_page()` | the physical Enviro+ LCD (`ip_address`->`ip`; `target_detection` and `temperature`->`camera`) |

Run: `python main.py` (or `python main.py --mock` with no camera), then browse to `http://<pi-ip>:5000`.
UI-only work without the hardware code: `python -m web.server` and `python web/mock_data_generator.py`.
The SQLite DB lives in `logs/web/` (gitignored); override with the `GCS_DB_DIR` environment variable.
The HTTP routes below still work, but the bridge is the normal path now.

Deployment notes further down mention Gunicorn and `wsgi.py`; those were replaced by
`deploy/payload.service` (runs `main.py`), because Gunicorn would be a separate process that
cannot see `shared.state`. NGINX config is unchanged apart from its static path.

---

# UAVPayloadTAQ &mdash; Ground Control Station Web Interface

Starter scaffold for the **Web Visualisation & Interface** subsystem.
Flask + Socket.IO backend, SQLite logging, vanilla JS/Chart.js frontend. Designed to run on the
Raspberry Pi 5 alongside the sensor and vision code, and be reachable from any device on the LAN.

## Quick start

```bash
cd webviz
python -m venv venv && source venv/bin/activate   # optional but recommended
pip install -r requirements.txt
python app.py
```

Open `http://localhost:5000` (or, from another device on the same network,
`http://<the-Pi's-LAN-IP>:5000` &mdash; find the IP with `hostname -I` on the Pi).

This is the **development** way to run it (`python app.py`, Flask's built-in server). Run it in
production mode instead (see below).

To see it working with fake data before the sensor/vision code exists:

```bash
pip install requests pillow
python mock_data_generator.py
```

This pushes simulated sensor readings, target detections, and camera frames to the same
endpoints the real subsystems will use.


## API contract (for teammates)

This is the interface boundary between this subsystem and others. This section is for
the Project Manager/Air Quality person and the Target Acquisition/Image Processing pair —
they just need to `POST` JSON to these routes.

### `POST /api/sensors` (Air Quality subsystem)
```json
{
  "temperature": 23.4,
  "pressure": 1008.2,
  "humidity": 51.0,
  "light": 340.5,
  "gas": { "co": 0.8, "no2": 0.02, "nh3": 0.4 }
}
```
Call this every time a new reading is taken (e.g. every 1&ndash;2s). `timestamp` is optional
(server stamps it if omitted).

### `POST /api/detections` (Target Acquisition subsystem)
One call per detection event. `target` selects the shape:

```json
{ "target": "valve", "state": "open", "confidence": 0.94 }
{ "target": "gauge", "value": 1.7, "unit": "bar" }
{ "target": "aruco", "marker_id": 7, "x": 0.42, "y": -0.11, "z": 1.85 }
```

### `POST /api/frame` (Target Acquisition subsystem)
```json
{ "image_b64": "<jpeg bytes, base64-encoded>" }
```
Send a frame whenever you want the GCS live view to update.

### `GET /api/lcd` (Enclosure/Embedded subsystem, poll this)
```json
{ "mode": "ip_address" }
```
Poll every second or two; `mode` is one of `ip_address`, `target_detection`, `temperature`,
set remotely by the operator from the Payload Controls tab.

### Everything else (`/api/latest`, `/api/logs/...`, `/api/uptime`)
Read-only, used by the dashboard itself &mdash; useful if you want to sanity-check data from
`curl` while integrating.

## File layout

```
webviz/
  app.py                     Flask + Socket.IO server, all routes
  wsgi.py                    Production WSGI entry point (Gunicorn loads this, not app.py)
  db.py                      SQLite schema + query helpers
  mock_data_generator.py     Fake data pusher for demoing without hardware
  requirements.txt
  templates/index.html       Single-page dashboard (5 tabs)
  static/css/style.css
  static/js/main.js          Socket.IO client, charts, tab switching, logs, LCD control
  deploy/nginx_gcs.conf      NGINX reverse-proxy config (Tutorial W7 slides 10-11)
  deploy/gcs-gunicorn.service  systemd unit to run Gunicorn on boot
```



### Development mode

`python app.py` (as in Quick start). Simplest option

### Production mode: Gunicorn + NGINX (Tutorial W7 slides 9&ndash;11)

```bash
sudo apt update && sudo apt install nginx
pip install -r requirements.txt        # now includes gunicorn (no eventlet)

# NGINX: reverse-proxy :80 -> Gunicorn on 127.0.0.1:5000
sudo cp deploy/nginx_gcs.conf /etc/nginx/sites-available/gcs
sudo ln -s /etc/nginx/sites-available/gcs /etc/nginx/sites-enabled/gcs
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t && sudo systemctl restart nginx

# Gunicorn: install the systemd unit, but don't enable it for boot -- start/stop it
# manually whenever you actually want the dashboard up (see below).
sudo cp deploy/gcs-gunicorn.service /etc/systemd/system/gcs-gunicorn.service
sudo systemctl daemon-reload
sudo systemctl start gcs-gunicorn
```


To run it again later (it won't auto-start on reboot since it's not `enable`d):
```bash
sudo systemctl start gcs-gunicorn    # bring the dashboard up
sudo systemctl stop gcs-gunicorn     # take it down
sudo systemctl status gcs-gunicorn   # check whether it's running
```