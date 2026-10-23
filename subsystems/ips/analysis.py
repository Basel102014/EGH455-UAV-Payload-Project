import threading
import time
import traceback

import numpy as np

try:
    from .gauge_aruco.calib import Intrinsics
    from .gauge_aruco.detections import Detection
    from .gauge_aruco.processor import TaipProcessor
except ImportError:            # not imported as a package
    from gauge_aruco.calib import Intrinsics
    from gauge_aruco.detections import Detection
    from gauge_aruco.processor import TaipProcessor

CAMERA = None
PROC = None
WORKER = None

# read the gauge on a separate thread so it doesn't slow the detector
GAUGE_THREAD = True

# seconds between gauge reads
GAUGE_EVERY_S = 0.2
_last_gauge = float("-inf")
_gauge = None

# smallest gauge box the reader can handle (px)
MIN_GAUGE_BOX_PX = 90
# min short/long side ratio for a gauge box
MIN_GAUGE_SQUARE = 0.5


def setup(camera_info):
    """camera_info is the IPS calibration dict, or None in mock mode."""
    global CAMERA, PROC, WORKER, _last_gauge, _gauge
    if WORKER is not None:
        WORKER.stop()
    CAMERA = camera_info
    PROC = TaipProcessor(intrinsics=_intrinsics(camera_info))
    WORKER = _GaugeWorker(PROC) if GAUGE_THREAD else None
    _last_gauge, _gauge = float("-inf"), None


def reset_gauge():
    """Call once landing is confirmed so drill_ok only uses readings from the pad."""
    global _last_gauge, _gauge
    if WORKER is not None:
        WORKER.reset()
    elif PROC is not None:
        PROC.reset_gauge()
    _last_gauge, _gauge = float("-inf"), None


def process_frame(frame, message, gauge_frame=None):
    """gauge_frame is an optional high res frame used for the gauge read."""
    global _last_gauge, _gauge
    if PROC is None:
        setup(None)

    t = time.monotonic()
    read_gauge = t - _last_gauge >= GAUGE_EVERY_S
    if read_gauge:
        _last_gauge = t
    scale = 1.0 if gauge_frame is None else gauge_frame.shape[1] / frame.shape[1]
    dets = _detections(message.get("detections"), frame.shape, scale)
    gframe, gbox = frame, (dets[0].bbox if dets else None)
    if gauge_frame is not None and gbox is not None:
        gframe, gbox = gauge_frame, _to_gauge_frame(gbox, frame.shape, gauge_frame.shape)

    res = PROC.process(frame, dets, t=t, read_gauge=False)
    gauge_events, gauge_ms = [], None
    if WORKER is None:
        if read_gauge:
            _, filt, _, gauge_events = PROC.process_gauge(gframe, gbox, t)
            _gauge = _gauge_body(filt)
    else:
        if read_gauge:
            # copy since IPS draws on the frame afterwards
            WORKER.submit(gframe if gframe is not frame else frame.copy(), gbox, t)
        _gauge, gauge_events, gauge_ms = WORKER.take()
    events = res.web() + gauge_events
    gauge = _gauge
    drill_ok = PROC.gauge_filter.latched

    markers = [_marker(c) for c in res.confirmed]
    # closest marker
    aruco = min(markers, key=lambda m: m["x"] ** 2 + m["y"] ** 2 + m["z"] ** 2) if markers else None

    # only one overlay line fits, the gauge goes before aruco
    overlay = []
    gauge_seen = any(str(d.get("label", "")).lower() == "gauge" for d in message.get("detections") or ())
    if gauge and gauge_seen:
        status = "Drilling" if drill_ok else "Not Drilling"
        overlay.append(f"Gauge: {gauge['value']:.2f} {gauge['units']} - {status}")
    elif aruco:
        overlay.append(f"ArUco {aruco['id']}: x={aruco['x']:.2f} y={aruco['y']:.2f} z={aruco['z']:.2f} m")
    return {"gauge": gauge, "aruco": aruco, "overlay_text": overlay,
            "drill_ok": drill_ok, "markers": markers,
            "events": [e for e in events if e.get("target") != "valve"], "ms": round(res.ms, 1),
            "gauge_ms": gauge_ms}


class _GaugeWorker:
    """Runs gauge reads on a background thread."""

    def __init__(self, proc):
        self.proc = proc
        self.state = threading.Lock()
        self.slot = threading.Lock()
        self.wake = threading.Event()
        self.job = None
        self.gauge = None
        self.events = []
        self.ms = None
        self.errors = 0
        self.running = True
        self.thread = threading.Thread(target=self._run, name="taip-gauge", daemon=True)
        self.thread.start()

    def submit(self, frame, gauge_bbox, t):
        with self.slot:
            self.job = (frame, gauge_bbox, t)
        self.wake.set()

    def take(self):
        """Returns (gauge, new events, last read ms)."""
        with self.slot:
            events, self.events = self.events, []
            return self.gauge, events, self.ms

    def reset(self):
        with self.state, self.slot:
            self.job, self.gauge, self.events = None, None, []
            self.proc.reset_gauge()

    def stop(self):
        self.running = False
        self.wake.set()

    def _run(self):
        while self.running:
            self.wake.wait()
            with self.slot:
                job, self.job = self.job, None
                self.wake.clear()
            if job is None:
                continue
            frame, gauge_bbox, t = job
            t0 = time.perf_counter()
            with self.state:
                try:
                    _, filt, _, events = self.proc.process_gauge(frame, gauge_bbox, t)
                except Exception:
                    # don't let one bad frame kill the thread
                    self.errors += 1
                    if self.errors <= 3 or self.errors % 100 == 0:
                        traceback.print_exc()
                    continue
                with self.slot:
                    self.gauge = _gauge_body(filt)
                    self.events += events
                    self.ms = round((time.perf_counter() - t0) * 1000.0, 1)


def _gauge_body(filt):
    """FilteredGauge -> {"value", "units"}, or None."""
    if filt is None or filt.bar is None:
        return None
    return {"value": round(float(filt.bar), 2), "units": "bar"}


def _intrinsics(camera_info):
    """Convert the IPS calibration to Intrinsics."""
    if not camera_info:
        return None
    K = camera_info["camera_matrix"]
    w, h = camera_info["frame_size"]
    dist = camera_info.get("dist_coeffs")
    dist = (0.0,) * 5 if dist is None else tuple(float(v) for v in np.ravel(dist))
    return Intrinsics(float(K[0][0]), float(K[1][1]), float(K[0][2]), float(K[1][2]),
                      int(w), int(h), dist, "ips")


def _to_gauge_frame(bbox, shape, gshape):
    """Normalised box on the letterboxed frame -> pixel box on the gauge frame."""
    h, w = shape[:2]
    gh, gw = gshape[:2]
    content_h = w * gh / gw                 # picture height inside the network frame
    top = (h - content_h) / 2
    x0, y0, x1, y1 = bbox
    fy = lambda y: (y * h - top) / content_h * gh
    return (x0 * gw, fy(y0), x1 * gw, fy(y1))


def _detections(raw, shape, scale=1.0):
    """Pick the squarest gauge box that is big enough to read."""
    h, w = shape[:2]
    boxes = []
    for d in raw or ():
        if str(d.get("label", "")).lower() != "gauge":
            continue
        x0, y0, x1, y1 = (float(v) for v in d["bbox"])
        if max(x0, y0, x1, y1) <= 1.5:
            x0, x1, y0, y1 = x0 * w, x1 * w, y0 * h, y1 * h
        bw, bh = x1 - x0, y1 - y0
        if min(bw, bh) * scale < MIN_GAUGE_BOX_PX:
            continue
        square = min(bw, bh) / max(bw, bh)
        if square < MIN_GAUGE_SQUARE:
            continue
        boxes.append((square, float(d.get("confidence", 0.0)), (x0 / w, y0 / h, x1 / w, y1 / h)))
    if not boxes:
        return []
    square, conf, bbox = max(boxes, key=lambda b: (round(b[0], 1), b[1]))   # squarest, then most confident
    return [Detection("gauge", conf, bbox)]


def _marker(c):
    """ConfirmedMarker -> {"id", "x", "y", "z"} in metres."""
    body = c.web()
    return {"id": body["marker_id"], "x": body["x"], "y": body["y"], "z": body["z"]}
