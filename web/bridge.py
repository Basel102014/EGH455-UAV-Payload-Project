"""
web/bridge.py — feeds the dashboard from the payload's in-process shared state.

The IPS and AQS subsystems publish into shared.state (they never call HTTP). This module is
the only place that knows both sides: it polls/blocks on shared.state and calls the same
ingest_* functions the HTTP routes use, so the dashboard, SQLite log and WebSocket push all
behave exactly as they did with the mock generator.

    AQS  aqs.latest()                  -> ingest_sensors   (1 Hz, AQS's own update rate)
    IPS  taip.wait_jpeg()              -> ingest_frame     (every new annotated JPEG; the IPS
                                                            already limits itself to TAIP.web_fps)
    IPS  taip.events_since() / latest()-> ingest_detection (valve / gauge / aruco)
    web  POST /api/lcd                 -> aqs.set_page()   (done in server.set_lcd_mode)
"""
import base64
import threading
import time

from shared.state import aqs, taip
from . import server

POLL_S = 0.5
ARUCO_REPEAT_S = 5.0   # while a marker stays in view, re-report it at most this often


# MiCS-6814 channel -> gas it is estimated as (see subsystems/aqs/sensors/gas_estimates.py)
GAS_CHANNELS = (("reducing", "CO"), ("oxidising", "NO2"), ("nh3", "NH3"))


def gas_from_estimates(est):
    """AQS gas_estimates -> ({gas: ppm or None}, status dict for the UI).

    These are approximate ppm-equivalents from the sensor's datasheet curves, only available
    after the AQS warm-up + R0 baseline capture; until then every value is None and the
    status says why, so the dashboard can show "warming up" instead of a number.
    """
    if not est:
        return {}, None
    channels = est.get("channels") or {}
    gas, ch_status = {}, {}
    for key, name in GAS_CHANNELS:
        ch = channels.get(key) or {}
        ppm = ch.get("estimated_ppm")
        gas[name] = None if ppm is None else round(ppm, 3)
        ch_status[name] = ch.get("status")
    status = {
        "state": est.get("status"),
        "warmup_remaining_s": est.get("warmup_remaining_s"),
        "baseline_samples": est.get("baseline_samples"),
        "baseline_samples_required": est.get("baseline_samples_required"),
        "channels": ch_status,
    }
    return gas, status


def aqs_to_sensors(r: dict) -> dict:
    """AQS key names/units -> the dashboard's /api/sensors shape."""
    gas, gas_status = gas_from_estimates(r.get("gas_estimates"))
    return {
        "temperature": r.get("temperature_c"),
        "pressure": r.get("pressure_hpa"),
        "humidity": r.get("humidity_percent"),
        "light": r.get("light_lux"),
        "gas": gas,                 # estimated ppm per gas (None until the AQS baseline is ready)
        "gas_status": gas_status,
        "timestamp": r.get("timestamp"),
    }


def event_to_detection(ev: dict):
    """One IPS sighting event -> dashboard detection payload (or None to skip)."""
    label = ev.get("label")
    if label in ("Open", "Closed"):
        return {"target": "valve", "state": ev.get("valve_state") or label.lower(),
                "confidence": ev.get("confidence"), "timestamp": ev["timestamp"]}
    if label == "Gauge":
        g = (ev.get("analysis") or {}).get("gauge") or {}
        return {"target": "gauge", "value": g.get("value"), "unit": g.get("units", "bar"),
                "confidence": ev.get("confidence"), "timestamp": ev["timestamp"]}
    return None


class Bridge:
    def __init__(self):
        self._stop = threading.Event()
        self._threads = [
            threading.Thread(target=self._frames, name="web-frames", daemon=True),
            threading.Thread(target=self._data, name="web-data", daemon=True),
        ]

    def start(self):
        for t in self._threads:
            t.start()

    def stop(self):
        self._stop.set()

    # ---- live video: push each new annotated JPEG as it is produced ---------------------
    def _frames(self):
        last_id = -1
        while not self._stop.is_set():
            jpeg, new_id = taip.wait_jpeg(last_id, timeout=1.0)
            # wait_jpeg also returns on timeout (same id): only forward genuinely new frames.
            if jpeg and new_id != last_id and not self._stop.is_set():
                last_id = new_id
                server.ingest_frame(base64.b64encode(jpeg).decode("ascii"))

    # ---- sensors, sighting events, ArUco ---------------------------------------------
    def _data(self):
        last_sensor_ts = None
        last_event_ts = time.time()      # only forward sightings from after we started
        last_aruco = (None, 0.0)         # (marker id, time reported)
        while not self._stop.is_set():
            try:
                r = aqs.latest()
                if r and r.get("timestamp") != last_sensor_ts:
                    last_sensor_ts = r.get("timestamp")
                    server.ingest_sensors(aqs_to_sensors(r))

                for ev in taip.events_since(last_event_ts):
                    last_event_ts = max(last_event_ts, ev["timestamp"])
                    det = event_to_detection(ev)
                    if det:
                        server.ingest_detection(det)

                a = (taip.latest().get("analysis") or {}).get("aruco")
                if a:
                    now = time.time()
                    if a.get("id") != last_aruco[0] or now - last_aruco[1] >= ARUCO_REPEAT_S:
                        last_aruco = (a.get("id"), now)
                        server.ingest_detection({"target": "aruco", "marker_id": a.get("id"),
                                                 "x": a.get("x"), "y": a.get("y"), "z": a.get("z")})
                else:
                    last_aruco = (None, 0.0)
            except Exception as e:      # the dashboard must never take the payload down
                print(f"[WVIS] bridge error: {e!r}", flush=True)
            self._stop.wait(POLL_S)


def start() -> Bridge:
    b = Bridge()
    b.start()
    return b
