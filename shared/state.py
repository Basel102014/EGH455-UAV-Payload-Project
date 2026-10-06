"""
Thread-safe state shared between subsystems. Each subsystem owns one section:
it is the only writer of that section; any subsystem may read it.

TAIP (IPS) section, read by other subsystems as:
    from shared.state import taip

    taip.latest()               latest per-frame message: detections + Person B's analysis
    taip.jpeg()                 latest annotated frame as JPEG bytes (WVIS live feed)
    taip.iter_mjpeg()           generator of multipart chunks for an MJPEG HTTP response (WVIS)
    taip.lcd_image()            160x80x3 RGB numpy array for the Enviro+ LCD (AQS display)
    taip.targets()              latest confirmed sighting per class
    taip.target_jpeg(label)     image of the latest sighting of "Closed", "Gauge" or "Open"
    taip.events_since(t)        confirmed sightings after Unix time t (GCS alerts, logging)
    taip.gauge_reading(max_age) latest gauge reading if fresh enough, else None (drill, REQ-F-09)
    taip.health()               status, fps, uptime, frame count

Every reader returns a copy, so callers can't corrupt the shared data.
"""
import copy
import threading
import time
from collections import deque


class TaipState:
    def __init__(self, max_events: int = 1000):
        self._lock = threading.Lock()
        self._jpeg_cond = threading.Condition(self._lock)
        self._message: dict = {}
        self._health: dict = {"status": "not started"}
        self._jpeg: bytes | None = None
        self._jpeg_id = 0
        self._lcd = None
        self._targets: dict = {}
        self._target_jpegs: dict = {}
        self._events: deque = deque(maxlen=max_events)
        self._gauge: dict | None = None

    # ------------------------------------------------------------- writers (IPS only)
    def publish_message(self, message: dict, health: dict) -> None:
        with self._lock:
            self._message, self._health = message, health
            analysis = message.get("analysis")
            gauge = analysis.get("gauge") if isinstance(analysis, dict) else None
            if gauge is not None:
                self._gauge = {**gauge, "timestamp": message["timestamp"]}

    def publish_jpeg(self, jpeg: bytes) -> None:
        with self._jpeg_cond:
            self._jpeg, self._jpeg_id = jpeg, self._jpeg_id + 1
            self._jpeg_cond.notify_all()

    def publish_lcd(self, rgb) -> None:
        with self._lock:
            self._lcd = rgb

    def add_event(self, event: dict, jpeg: bytes) -> None:
        with self._lock:
            self._events.append(event)
            self._targets[event["label"]] = event
            self._target_jpegs[event["label"]] = jpeg

    def set_health(self, health: dict) -> None:
        with self._lock:
            self._health = health

    # ------------------------------------------------------------- readers (anyone)
    def latest(self) -> dict:
        with self._lock:
            return copy.deepcopy(self._message)

    def health(self) -> dict:
        with self._lock:
            return dict(self._health)

    def jpeg(self) -> bytes | None:
        with self._lock:
            return self._jpeg

    def wait_jpeg(self, last_id: int, timeout: float = 5.0):
        """Block until a newer JPEG than last_id exists (or timeout). Returns (jpeg, id)."""
        with self._jpeg_cond:
            self._jpeg_cond.wait_for(lambda: self._jpeg_id != last_id, timeout=timeout)
            return self._jpeg, self._jpeg_id

    def iter_mjpeg(self):
        """Yields multipart chunks forever. Use as the body of an HTTP response with
        Content-Type: multipart/x-mixed-replace; boundary=frame"""
        last = -1
        while True:
            jpeg, last = self.wait_jpeg(last)
            if jpeg:
                yield (b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                       + str(len(jpeg)).encode() + b"\r\n\r\n" + jpeg + b"\r\n")

    def lcd_image(self):
        with self._lock:
            return None if self._lcd is None else self._lcd.copy()

    def targets(self) -> dict:
        with self._lock:
            return copy.deepcopy(self._targets)

    def target_jpeg(self, label: str) -> bytes | None:
        with self._lock:
            return self._target_jpegs.get(label)

    def events_since(self, since: float) -> list:
        with self._lock:
            return [copy.deepcopy(e) for e in self._events if e["timestamp"] > since]

    def gauge_reading(self, max_age_s: float = 2.0) -> dict | None:
        """Latest gauge reading from Person B, or None if none newer than max_age_s.
        Shape is set by Person B, e.g. {"value": 1.8, "units": "bar", "timestamp": ...}."""
        with self._lock:
            g = self._gauge
            if g is None or time.time() - g["timestamp"] > max_age_s:
                return None
            return dict(g)

class AqsState:
    def __init__(self):
        self._lock = threading.Lock()
        self._readings: dict = {}
        self._requested_page: str | None = None

    # ------------------------------------------------------------- writer (AQS only)
    def publish(self, readings: dict) -> None:
        """Publish the latest AQS sensor readings."""
        with self._lock:
            self._readings = copy.deepcopy(readings)

    # ------------------------------------------------------------- reader (anyone)
    def latest(self) -> dict:
        """Return the latest AQS sensor readings."""
        with self._lock:
            return copy.deepcopy(self._readings)

    # ------------------------------------------------------------- commands
    def set_page(self, page: str) -> None:
        """Request an LCD page change."""
        with self._lock:
            self._requested_page = page

    def consume_page_request(self) -> str | None:
        """Return and clear the latest LCD page request."""
        with self._lock:
            page = self._requested_page
            self._requested_page = None
            return page


taip = TaipState()
aqs = AqsState()