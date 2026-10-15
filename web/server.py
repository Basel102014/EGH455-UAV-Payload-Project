"""
web/server.py — UAVPayloadTAQ Ground Control Station web server (WVIS subsystem).

Owner: Web Visualisation & Interface subsystem.

Two ways to run it:

  * Inside the payload (normal): main.py calls web.start_server(); a bridge thread
    (web/bridge.py) reads shared.state (IPS + AQS) and feeds this app directly, in-process.
  * Standalone, no hardware (UI work): `python -m web.server`, then
    `python web/mock_data_generator.py` in a second terminal to POST fake data to the HTTP routes.

The HTTP ingest routes below stay available either way, so curl / the mock generator still work.
Everything pushed in is (a) broadcast live over WebSocket to open browser tabs within the
REQ-M-19 4 s budget and (b) written to SQLite (REQ-F-08, REQ-M-15).
Browse to http://<this-machine's-LAN-IP>:5000 (REQ-F-08 / HLO-M-3.8).
"""

import os
import time
import threading
import logging

from flask import Flask, request, jsonify, render_template, Response
from flask_socketio import SocketIO

from . import db

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("gcs")

app = Flask(__name__)
app.config["SECRET_KEY"] = "uavpayloadtaq-dev-key"
# async_mode pinned to "threading" rather than left to auto-detect: eventlet (needed for
# the Gunicorn production path, see wsgi.py) is unreliable on Windows for WebSocket delivery
# specifically — connections report "connected" but pushed events don't arrive. "threading"
# uses plain OS threads and behaves the same on Windows/macOS/Linux, so `python app.py` for
# local dev stays reliable everywhere; Gunicorn's eventlet worker still gets real eventlet
# concurrency in production because it monkey-patches the process itself (see wsgi.py).
socketio = SocketIO(app, cors_allowed_origins="*", async_mode="threading")

# ---------------------------------------------------------------------------
# In-memory "latest state" cache. Browsers get this on first load; after that
# they're kept in sync by WebSocket pushes so the UI never waits on a poll.
# ---------------------------------------------------------------------------
STATE = {
    "sensors": {
        "temperature": None, "pressure": None, "humidity": None,
        "light": None, "gas": {}, "gas_status": None, "timestamp": None,
    },
    "detections": {
        "valve": None,    # {"state": "open"/"closed", "confidence":.., "timestamp":..}
        "gauge": None,    # {"value":.., "unit":.., "timestamp":..}
        "aruco": None,    # {"marker_id":.., "x":.., "y":.., "z":.., "timestamp":..}
    },
    "frame_ts": None,          # last time a video frame was received
    "lcd_mode": "ip_address",  # ip_address | target_detection | temperature
    "system_start": time.time(),
}
_latest_frame = {"jpeg_b64": None}
_lock = threading.Lock()

VALID_LCD_MODES = {"ip_address", "target_detection", "temperature"}
# AQS only has two LCD pages ("ip" and "camera"; the camera page already shows the Pi and
# Enviro temperatures beside the picture), so two dashboard modes share the camera page.
LCD_MODE_TO_AQS_PAGE = {"ip_address": "ip", "target_detection": "camera", "temperature": "camera"}


# ---------------------------------------------------------------------------
# Page routes
# ---------------------------------------------------------------------------
@app.route("/")
def index():
    return render_template("index.html")


# ---------------------------------------------------------------------------
# Ingest APIs (other subsystems POST here)
# ---------------------------------------------------------------------------
@app.route("/api/sensors", methods=["POST"])
def post_sensors():
    """REQ-F-03 / REQ-F-06 / HLO-M-1: live temp, pressure, humidity, light, gas."""
    ingest_sensors(request.get_json(force=True, silent=True) or {})
    return jsonify(status="ok"), 201


def ingest_sensors(data):
    """Shared by POST /api/sensors and the in-process bridge (web/bridge.py)."""
    data.setdefault("timestamp", time.time())
    with _lock:
        STATE["sensors"] = {
            "temperature": data.get("temperature"),
            "pressure": data.get("pressure"),
            "humidity": data.get("humidity"),
            "light": data.get("light"),
            "gas": data.get("gas", {}),
            "gas_status": data.get("gas_status"),
            "timestamp": data["timestamp"],
        }
    db.insert_sensor_reading(data)
    socketio.emit("sensor_update", STATE["sensors"])


@app.route("/api/detections", methods=["POST"])
def post_detection():
    """
    REQ-F-05 / HLO-M-2 / HLO-M-3.3: target identification events.
    Body: {"target": "valve"|"gauge"|"aruco", ...fields, "timestamp": optional}
    """
    data = request.get_json(force=True, silent=True) or {}
    if not ingest_detection(data):
        return jsonify(status="error", message="target must be valve|gauge|aruco"), 400
    return jsonify(status="ok"), 201


def ingest_detection(data):
    """Shared by POST /api/detections and the bridge. Returns False if `target` is invalid."""
    target = data.get("target")
    if target not in ("valve", "gauge", "aruco"):
        return False
    data.setdefault("timestamp", time.time())

    with _lock:
        STATE["detections"][target] = data

    db.insert_detection(target, data)
    socketio.emit("detection_update", {"target": target, "data": data})
    return True


@app.route("/api/frame", methods=["POST"])
def post_frame():
    """
    HLO-M-3.3 live video feed. Accepts JSON {"image_b64": "<jpeg base64>"} so the
    Target Acquisition subsystem can push frames from the OAK-D lite pipeline
    without needing a persistent stream connection.
    """
    data = request.get_json(force=True, silent=True) or {}
    img = data.get("image_b64")
    if not img:
        return jsonify(status="error", message="image_b64 required"), 400
    ingest_frame(img)
    return jsonify(status="ok"), 201


def ingest_frame(img):
    """Shared by POST /api/frame and the bridge. img = base64 JPEG string.
    No throttling here by design: the IPS already limits itself to TAIP.web_fps."""
    with _lock:
        _latest_frame["jpeg_b64"] = img
        STATE["frame_ts"] = time.time()
    socketio.emit("frame_update", {"image_b64": img, "timestamp": STATE["frame_ts"]})


@app.route("/api/frame", methods=["GET"])
def get_frame():
    """Fallback for clients that missed the WebSocket push (e.g. page just opened)."""
    with _lock:
        return jsonify(image_b64=_latest_frame["jpeg_b64"], timestamp=STATE["frame_ts"])


# ---------------------------------------------------------------------------
# LCD remote-select (HLO-M-5 / REQ-U-11..13): operator picks display mode from
# the web UI; the Enviro-sensor/LCD embedded code polls this to know what to show.
# ---------------------------------------------------------------------------
@app.route("/api/lcd", methods=["GET"])
def get_lcd_mode():
    with _lock:
        return jsonify(mode=STATE["lcd_mode"])


@app.route("/api/lcd", methods=["POST"])
def set_lcd_mode():
    data = request.get_json(force=True, silent=True) or {}
    mode = data.get("mode")
    if mode not in VALID_LCD_MODES:
        return jsonify(status="error", message=f"mode must be one of {VALID_LCD_MODES}"), 400
    with _lock:
        STATE["lcd_mode"] = mode
    # In-process only: ask the AQS thread to switch the physical Enviro+ LCD page.
    try:
        from shared.state import aqs as _aqs
        _aqs.set_page(LCD_MODE_TO_AQS_PAGE[mode])
    except ImportError:
        pass  # standalone mode (payload code not on the path)
    socketio.emit("lcd_mode_update", {"mode": mode})
    db.insert_system_log(f"LCD display mode set to '{mode}' by GCS operator")
    return jsonify(status="ok"), 200


# ---------------------------------------------------------------------------
# Read / query APIs (used by the dashboard, and by any teammate who wants
# current state without opening a socket)
# ---------------------------------------------------------------------------
@app.route("/api/latest", methods=["GET"])
def get_latest():
    with _lock:
        return jsonify(STATE)


@app.route("/api/logs/sensors", methods=["GET"])
def get_sensor_logs():
    """REQ-F-08 / HLO-M-3.4: logged data display, filterable by time range (unix seconds)."""
    start = float(request.args.get("start", 0))
    end = float(request.args.get("end", time.time()))
    return jsonify(db.query_sensor_readings(start, end))


@app.route("/api/logs/detections", methods=["GET"])
def get_detection_logs():
    start = float(request.args.get("start", 0))
    end = float(request.args.get("end", time.time()))
    target = request.args.get("target")
    return jsonify(db.query_detections(start, end, target))


@app.route("/api/logs/system", methods=["GET"])
def get_system_logs():
    """REQ-M-15: system operation log, minimum 10 min continuous prior to acceptance test."""
    start = float(request.args.get("start", 0))
    end = float(request.args.get("end", time.time()))
    return jsonify(db.query_system_log(start, end))


@app.route("/api/uptime", methods=["GET"])
def get_uptime():
    return jsonify(
        logged_seconds=db.total_logged_seconds(),
        required_seconds=600,
        process_uptime_seconds=time.time() - STATE["system_start"],
    )


# ---------------------------------------------------------------------------
# Background heartbeat: proves >=10 min continuous operation (REQ-M-15) and
# gives the Logs tab something to show even during quiet periods.
# ---------------------------------------------------------------------------
def heartbeat_loop():
    while True:
        db.insert_system_log("heartbeat: GCS web server running", level="INFO")
        time.sleep(15)


_started = False
_start_lock = threading.Lock()


def ensure_started():
    """
    DB init + heartbeat thread, run exactly once, however the process was launched.

    Split out from `if __name__ == "__main__"` because that guard only fires for
    `python app.py`. Under the production path this module is imported, not executed directly, so the
    same setup has to happen on import there too.
    """
    global _started
    with _start_lock:
        if _started:
            return
        db.init_db()
        db.insert_system_log("GCS web server started")
        threading.Thread(target=heartbeat_loop, daemon=True).start()
        _started = True


def run(host="0.0.0.0", port=None):
    """Blocking: serve the dashboard (Flask-SocketIO, threading mode)."""
    port = port or int(os.environ.get("PORT", 5000))
    log.info(f"Starting UAVPayloadTAQ GCS on http://{host}:{port}  (reachable on LAN)")
    socketio.run(app, host=host, port=port, debug=False, allow_unsafe_werkzeug=True)


def start_server(host="0.0.0.0", port=None):
    """Non-blocking, for main.py: DB/heartbeat setup, then serve on a daemon thread."""
    ensure_started()
    t = threading.Thread(target=run, args=(host, port), name="web", daemon=True)
    t.start()
    return t


if __name__ == "__main__":      # python -m web.server  (standalone / mock-data mode)
    ensure_started()
    run()
