"""
Person B's part of TAIP: gauge reading and ArUco pose. Replace the bodies; keep the names.

The IPS thread calls:
    setup(camera_info)                 once, before the first frame
    process_frame(frame, message)      every frame; keep it fast (< ~20 ms at 15 FPS)
                                       (gauge_frame=... optional high-res frame for the gauge)

The returned dict becomes message["analysis"], which WVIS reads via taip.latest().
Special keys:
    "gauge"         {"value": float, "units": "bar"} or None. Published to taip.gauge_reading()
                    for the drill subsystem (REQ-F-09: drill when the gauge drops below 2 bar).
    "overlay_text"  list of short strings drawn on the WVIS feed.

The actual work is in subsystems/ips/gauge_aruco/ (copied from TAIP_Code/taip). Extra keys in the returned dict:
    "drill_ok"   True once the gauge is confirmed under 2 bar (latched until reset_gauge())
    "markers"    every confirmed marker, [{"id", "x", "y", "z"}]
    "events"     aruco detected / position / lost and gauge messages from this frame,
                 for the WVIS log (HLO-M-3 wants x, y, z logged with timestamps)
    "ms"         processing time for this frame (not counting the gauge thread)
    "gauge_ms"   how long the last gauge read took, None before the first one

Valves are left to ips/tracker.py, so only the gauge box is used from the detections.

The gauge read takes 40-150 ms (more on the Pi, and when a read fails), far
over the frame budget, so it runs on its own thread (GAUGE_THREAD) on the
newest frame and process_frame never waits for it. "gauge" and "drill_ok" are
the latest the thread has finished, so they lag the frame by one read.

Drill: "gauge" is the median of the last 9 readings, so one misread can't move it.
drill_ok is stricter (5 filtered values under 2 bar in a row, then latched), so
the drill check is safer as taip.latest()["analysis"]["drill_ok"] and landed.
"""

import threading
import time
import traceback

import numpy as np

try:
    from .gauge_aruco.calib import Intrinsics
    from .gauge_aruco.detections import Detection
    from .gauge_aruco.processor import TaipProcessor
except ImportError:            # analysis.py run on its own, not as part of a package
    from gauge_aruco.calib import Intrinsics
    from gauge_aruco.detections import Detection
    from gauge_aruco.processor import TaipProcessor

CAMERA = None
PROC = None
WORKER = None

# read the gauge on its own thread so a slow read can't hold up the detector.
# False = read inline like before (tests, debugging)
GAUGE_THREAD = True

# the gauge read is the slow part (~40 ms on a laptop), so only read it this
# often. the median filter needs 5 readings in 3 s so 0.2 s is plenty
GAUGE_EVERY_S = 0.2
_last_gauge = float("-inf")
_gauge = None                  # last filtered value, kept for the frames that skip the read

# the reader fails below ~35 px dial radius (tested on the Canvas video), and a
# failed read takes ~120 ms. so smaller gauge boxes are ignored
MIN_GAUGE_BOX_PX = 90
# boxes flatter than this aren't a dial (the reader gives up below 0.45 anyway)
MIN_GAUGE_SQUARE = 0.5


def setup(camera_info):
    """camera_info: dict, or None in mock mode or if calibration couldn't be read.
        camera_matrix  3x3 numpy array for the full letterboxed frame passed to process_frame
        dist_coeffs    numpy array of distortion coefficients
        frame_size     (width, height) of that frame
        letterbox_top  height in px of the padding bar above the picture
    """
    global CAMERA, PROC, WORKER, _last_gauge, _gauge
    if WORKER is not None:
        WORKER.stop()
    CAMERA = camera_info
    PROC = TaipProcessor(intrinsics=_intrinsics(camera_info))
    WORKER = _GaugeWorker(PROC) if GAUGE_THREAD else None
    _last_gauge, _gauge = float("-inf"), None


def reset_gauge():
    """Call when the landing is confirmed, so drill_ok only comes from readings
    taken on the pad (not a pass by the monitor in flight)."""
    global _last_gauge, _gauge
    if WORKER is not None:
        WORKER.reset()
    elif PROC is not None:
        PROC.reset_gauge()
    _last_gauge, _gauge = float("-inf"), None


def process_frame(frame, message, gauge_frame=None):
    """frame: BGR uint8 numpy array (the letterboxed network frame the boxes refer to).
    message: {"timestamp", "frame_seq", "fps", "detections": [{label, confidence, bbox, valve_state}]}
    gauge_frame: optional higher res BGR frame of the same picture with no letterbox bars
    (IPS sends it when a gauge is detected). The gauge is read on it if given, the
    network frame is too small to read the dial from far away.
    """
    global _last_gauge, _gauge
    if PROC is None:
        setup(None)

    t = time.monotonic()
    read_gauge = t - _last_gauge >= GAUGE_EVERY_S
    if read_gauge:
        _last_gauge = t
    # gauge box sizes are checked in the frame the gauge gets read on
    scale = 1.0 if gauge_frame is None else gauge_frame.shape[1] / frame.shape[1]
    dets = _detections(message.get("detections"), frame.shape, scale)
    gframe, gbox = frame, (dets[0].bbox if dets else None)
    if gauge_frame is not None and gbox is not None:
        gframe, gbox = gauge_frame, _to_gauge_frame(gbox, frame.shape, gauge_frame.shape)

    # ArUco every frame on the network frame, the gauge only every GAUGE_EVERY_S
    res = PROC.process(frame, dets, t=t, read_gauge=False)
    gauge_events, gauge_ms = [], None
    if WORKER is None:
        if read_gauge:
            _, filt, _, gauge_events = PROC.process_gauge(gframe, gbox, t)
            _gauge = _gauge_body(filt)
    else:
        if read_gauge:
            # the network frame is copied since IPS draws on it after this returns
            WORKER.submit(gframe if gframe is not frame else frame.copy(), gbox, t)
        _gauge, gauge_events, gauge_ms = WORKER.take()
    events = res.web() + gauge_events
    gauge = _gauge
    drill_ok = PROC.gauge_filter.latched     # res.drill_ok is from before this frame's gauge read

    markers = [_marker(c) for c in res.confirmed]
    # closest marker is the one to report
    aruco = min(markers, key=lambda m: m["x"] ** 2 + m["y"] ** 2 + m["z"] ** 2) if markers else None

    # one line only (two lines overlap on the feed): what's being detected right now,
    # the gauge if it's in view, else the closest ArUco marker
    overlay = []
    gauge_seen = any(str(d.get("label", "")).lower() == "gauge" for d in message.get("detections") or ())
    if gauge and gauge_seen:
        # follows the drill flag (confirmed under 2 bar, latched until reset_gauge())
        status = "Drilling" if drill_ok else "Not Drilling"
        overlay.append(f"Gauge: {gauge['value']:.2f} {gauge['units']} - {status}")
    elif aruco:
        overlay.append(f"ArUco {aruco['id']}: x={aruco['x']:.2f} y={aruco['y']:.2f} z={aruco['z']:.2f} m")
    return {"gauge": gauge, "aruco": aruco, "overlay_text": overlay,
            "drill_ok": drill_ok, "markers": markers,
            "events": [e for e in events if e.get("target") != "valve"], "ms": round(res.ms, 1),
            "gauge_ms": gauge_ms}


class _GaugeWorker:
    """Reads the gauge on its own thread. submit() hands over the newest frame
    (one still waiting is replaced, so it never falls behind) and take() gets
    what's finished since last time. OpenCV lets go of the GIL, so the read
    runs alongside the detector instead of stalling it."""

    def __init__(self, proc):
        self.proc = proc
        self.state = threading.Lock()      # held for a whole read, and for reset()
        self.slot = threading.Lock()       # job slot + results, only held briefly
        self.wake = threading.Event()
        self.job = None
        self.gauge = None                  # latest filtered value, web format
        self.events = []                   # gauge messages not taken yet
        self.ms = None                     # how long the last read took
        self.errors = 0
        self.running = True
        self.thread = threading.Thread(target=self._run, name="taip-gauge", daemon=True)
        self.thread.start()

    def submit(self, frame, gauge_bbox, t):
        with self.slot:
            self.job = (frame, gauge_bbox, t)
        self.wake.set()

    def take(self):
        """(gauge, new events, last read ms)"""
        with self.slot:
            events, self.events = self.events, []
            return self.gauge, events, self.ms

    def reset(self):
        """Clear the readings and drill latch. Waits for a read in progress so
        its result can't land after the reset."""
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
                    # a bad frame mustn't kill the thread
                    self.errors += 1
                    if self.errors <= 3 or self.errors % 100 == 0:
                        traceback.print_exc()
                    continue
                with self.slot:
                    self.gauge = _gauge_body(filt)
                    self.events += events
                    self.ms = round((time.perf_counter() - t0) * 1000.0, 1)


# ---- helpers ----
def _gauge_body(filt):
    """FilteredGauge -> {"value", "units"}, None until there are enough readings."""
    if filt is None or filt.bar is None:
        return None
    return {"value": round(float(filt.bar), 2), "units": "bar"}


def _intrinsics(camera_info):
    """Intrinsics from the IPS calibration, or None to use the json / HFOV guess."""
    if not camera_info:
        return None
    K = camera_info["camera_matrix"]
    w, h = camera_info["frame_size"]
    dist = camera_info.get("dist_coeffs")
    dist = (0.0,) * 5 if dist is None else tuple(float(v) for v in np.ravel(dist))
    return Intrinsics(float(K[0][0]), float(K[1][1]), float(K[0][2]), float(K[1][2]),
                      int(w), int(h), dist, "ips")


def _to_gauge_frame(bbox, shape, gshape):
    """Normalised box on the letterboxed network frame -> pixel box on the gauge
    frame. Same picture, so x carries straight over and y loses the bar at the top."""
    h, w = shape[:2]
    gh, gw = gshape[:2]
    content_h = w * gh / gw                 # picture height inside the network frame
    top = (h - content_h) / 2
    x0, y0, x1, y1 = bbox
    fy = lambda y: (y * h - top) / content_h * gh
    return (x0 * gw, fy(y0), x1 * gw, fy(y1))


def _detections(raw, shape, scale=1.0):
    """The squarest gauge box from the IPS detections, as a Detection with a
    normalised box. Empty if there isn't one big enough to read.
    scale: how much bigger the frame the gauge is read on is (for the size check).

    The dial is round so its box is about square. The model also puts tall
    'Gauge' boxes on faces and on the stem/regulator body, and going by
    confidence alone picked those."""
    h, w = shape[:2]
    boxes = []
    for d in raw or ():
        if str(d.get("label", "")).lower() != "gauge":      # IPS sends "Gauge"
            continue
        x0, y0, x1, y1 = (float(v) for v in d["bbox"])
        if max(x0, y0, x1, y1) <= 1.5:                      # normalised, the checks want pixels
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
    """ConfirmedMarker -> {"id", "x", "y", "z"} in metres (camera frame)."""
    body = c.web()
    return {"id": body["marker_id"], "x": body["x"], "y": body["y"], "z": body["z"]}
