"""
IPS (TAIP) subsystem: one thread that owns the OAK-D Lite.

Per frame:
    camera -> YOLO26 on the camera -> detection message -> Person B (analysis.py)
           -> shared.state.taip: message, annotated JPEG (WVIS), LCD image (AQS), sighting events
           -> logs/ips/

Usage from main.py:
    from shared.config import TAIP
    from subsystems.ips import IPS
    ips = IPS(TAIP); ips.start()   ...   ips.stop()

If the camera drops out, the thread logs it, sets health status "error" and reconnects
every TAIP.retry_s seconds, so the payload keeps running unattended.
"""
import threading
import time
import traceback
from pathlib import Path

import cv2
import numpy as np

from shared.state import taip
from . import analysis
from .render import Letterbox, annotate, encode_jpeg, lcd_image
from .tracker import SightingTracker

DEFAULT_LABELS = ["Closed", "Gauge", "Open"]

# Second, higher resolution output from the same camera, only used to read the gauge
# (the 640 network frame is too small to read the dial from more than ~0.5 m away).
# 4:3 like the sensor, so it's the same picture as the network frame without the bars.
# Same fps as the network output: mixing fps on one camera can stall an OAK-D Lite.
# None = off (gauge read on the network frame).
GAUGE_FRAME_SIZE = (1440, 1080)
GAUGE_FRAME_MAX_AGE_S = 0.5           # don't pair a detection with a gauge frame older than this
GAUGE_STALL_S = 5.0                   # no network frame for this long with the gauge output on ->
                                      # turn the gauge output off and restart the camera without it


def valve_state(label: str):
    return label.lower() if label in ("Open", "Closed") else None


class IPS:
    def __init__(self, cfg):
        self.cfg = cfg
        self.tracker = SightingTracker(cfg.log_dir, DEFAULT_LABELS, cfg.confirm_frames,
                                       cfg.confirm_window, cfg.event_cooldown_s)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="ips", daemon=True)
        self.lb = None
        self.t_start = time.time()
        self.frames = 0
        self.fps, self._n, self._t = 0.0, 0, time.monotonic()
        self._last_web = self._last_lcd = 0.0
        self.analysis_errors = 0
        self.status = "starting"
        self._gauge_raw = None                # newest high-res ImgFrame (not converted yet)
        self._gauge_bgr = None                # its BGR copy, made only when a gauge is detected
        self._gauge_off = False               # set if the camera wouldn't start with the gauge output

    # ------------------------------------------------------------- lifecycle
    def start(self) -> None:
        taip.set_health({"status": "starting"})
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._thread.join(timeout)
        taip.set_health({**taip.health(), "status": "stopped"})

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._run_mock() if self.cfg.mock else self._run_camera()
            except Exception as e:
                self.status = "error"
                taip.set_health({"status": "error", "error": repr(e), "timestamp": time.time()})
                print(f"[IPS] {e!r}; retrying in {self.cfg.retry_s} s", flush=True)
                traceback.print_exc()
                self._stop.wait(self.cfg.retry_s)

    # ------------------------------------------------------------- per frame
    def _tick_fps(self) -> None:
        self._n += 1
        dt = time.monotonic() - self._t
        if dt >= 1.0:
            self.fps, self._n, self._t = self._n / dt, 0, time.monotonic()

    def _process(self, frame, message: dict, gauge_frame=None) -> None:
        self.frames += 1
        cfg = self.cfg

        # 1. Person B (never allowed to stop the detector)
        try:
            result = analysis.process_frame(frame, message, gauge_frame=gauge_frame) or {}
        except Exception as e:
            self.analysis_errors += 1
            if self.analysis_errors <= 3 or self.analysis_errors % 100 == 0:
                traceback.print_exc()
            result = {"error": repr(e)}
        message["analysis"] = result

        health = {
            "status": self.status, "timestamp": message["timestamp"], "fps": message["fps"],
            "uptime_s": round(time.time() - self.t_start, 1), "frames": self.frames,
            "conf_threshold": cfg.conf, "model": "mock" if cfg.mock else Path(cfg.archive).name,
            "analysis_errors": self.analysis_errors,
        }
        taip.publish_message(message, health)

        # 2. LCD image (throttled)
        now = time.monotonic()
        if now - self._last_lcd >= 1.0 / cfg.lcd_fps:
            self._last_lcd = now
            taip.publish_lcd(lcd_image(frame, message["detections"], self.lb))

        # 3. Annotated JPEG for WVIS + sighting images (only encoded when needed)
        web_due = now - self._last_web >= 1.0 / cfg.web_fps
        if web_due or message["detections"]:
            overlay = result.get("overlay_text", ()) if isinstance(result, dict) else ()
            jpeg = encode_jpeg(annotate(self.lb.crop(frame).copy(), message["detections"], self.lb, overlay),
                               cfg.jpeg_quality)
            if web_due:
                self._last_web = now
                taip.publish_jpeg(jpeg)
            for ev in self.tracker.update(message, jpeg):
                taip.add_event(ev, jpeg)
                print(f"[IPS] {ev['time']} TARGET {ev['label']} ({ev['confidence']:.0%})", flush=True)

        # 4. Operation log (every 10 s)
        self.tracker.log_operation(health)

    # ------------------------------------------------------------- camera
    def _camera_info(self, device):
        """Intrinsics for the letterboxed frame Person B receives. Check ArUco distances
        against a tape measure before trusting them."""
        import depthai as dai
        try:
            calib = device.readCalibration()
            sock = dai.CameraBoardSocket.CAM_A
            m = np.array(calib.getCameraIntrinsics(sock, self.lb.w, self.lb.content_h), dtype=np.float64)
            m[1][2] += self.lb.top  # principal point moves down by the padding bar
            dist = np.array(calib.getDistortionCoefficients(sock), dtype=np.float64)
            return {"camera_matrix": m, "dist_coeffs": dist,
                    "frame_size": (self.lb.w, self.lb.h), "letterbox_top": self.lb.top}
        except Exception as e:
            print(f"[IPS] could not read camera calibration ({e!r}); analysis gets camera_info=None")
            return None

    def _run_camera(self) -> None:
        import depthai as dai

        cfg = self.cfg
        if not Path(cfg.archive).exists():
            raise FileNotFoundError(f"{cfg.archive} not found")
        archive = dai.NNArchive(str(cfg.archive))

        with dai.Pipeline() as pipeline:
            camera = pipeline.create(dai.node.Camera).build()
            det = pipeline.create(dai.node.DetectionNetwork).build(
                camera, archive, fps=cfg.camera_fps, resizeMode=dai.ImgResizeMode.LETTERBOX)
            det.setConfidenceThreshold(cfg.conf)
            labels = det.getClasses() or DEFAULT_LABELS
            self.tracker.ensure_labels(labels)
            q_rgb = det.passthrough.createOutputQueue(maxSize=4, blocking=False)
            q_det = det.out.createOutputQueue(maxSize=4, blocking=False)
            q_gauge = self._gauge_queue(camera, dai, cfg.camera_fps)
            try:
                pipeline.start()
            except Exception:
                if q_gauge is not None:
                    # the extra output might be what broke it, so the retry goes without it
                    self._gauge_off = True
                    print("[IPS] pipeline failed with the gauge frame on; retrying without it", flush=True)
                raise
            device = pipeline.getDefaultDevice()
            self.status = "running"
            print(f"[IPS] running {Path(cfg.archive).name} on {device.getDeviceName()}", flush=True)

            first = True
            while pipeline.isRunning() and not self._stop.is_set():
                if q_gauge is None:
                    img, dets = q_rgb.get(), q_det.get()
                else:
                    # the first frame waits longer while the model loads
                    img, dets = self._get_or_stall(q_rgb, q_det, 3 * GAUGE_STALL_S if first else GAUGE_STALL_S)
                frame = img.getCvFrame()
                if first:
                    self.lb = Letterbox(frame.shape[1], frame.shape[0], cfg.content_aspect)
                    analysis.setup(self._camera_info(device))
                    first = False
                self._tick_fps()
                detections = []
                for d in dets.detections:
                    label = labels[d.label] if d.label < len(labels) else str(d.label)
                    detections.append({
                        "label": label, "confidence": round(float(d.confidence), 3),
                        "bbox": [round(float(v), 4) for v in (d.xmin, d.ymin, d.xmax, d.ymax)],
                        "valve_state": valve_state(label),
                    })
                if q_gauge is not None:
                    g = q_gauge.tryGet()
                    if g is not None:
                        self._gauge_raw, self._gauge_bgr = g, None
                self._process(frame, {"timestamp": time.time(), "frame_seq": dets.getSequenceNum(),
                                      "fps": round(self.fps, 1), "detections": detections},
                              gauge_frame=self._gauge_frame(img, detections))
            if not self._stop.is_set():
                raise RuntimeError("camera pipeline stopped")

    def _gauge_queue(self, camera, dai, fps):
        """Queue for the high-res gauge output, or None if it's off or the camera won't give it."""
        self._gauge_raw = self._gauge_bgr = None
        if not GAUGE_FRAME_SIZE or self._gauge_off:
            return None
        try:
            out = camera.requestOutput(GAUGE_FRAME_SIZE, dai.ImgFrame.Type.NV12, fps=fps)
            print(f"[IPS] gauge frame {GAUGE_FRAME_SIZE[0]}x{GAUGE_FRAME_SIZE[1]} @ {fps} fps", flush=True)
            return out.createOutputQueue(maxSize=1, blocking=False)
        except Exception as e:
            print(f"[IPS] no high-res gauge frame ({e!r}); gauge is read on the network frame", flush=True)
            return None

    def _get_or_stall(self, q_rgb, q_det, timeout_s):
        """q_rgb.get(), q_det.get() but give up after timeout_s. A camera that stops
        sending with the gauge output on would otherwise hang IPS with no error."""
        from datetime import timedelta
        wait = timedelta(seconds=timeout_s)
        img = q_rgb.get(wait)
        dets = q_det.get(wait) if img is not None else None
        if img is None or dets is None:
            self._gauge_off = True
            raise RuntimeError(f"no frames for {timeout_s:.0f} s with the gauge frame on; "
                               "restarting the camera without it")
        return img, dets

    def _gauge_frame(self, img, detections):
        """BGR high-res frame for analysis, only when a gauge is detected and the frame is recent.
        Converted once per camera frame (NV12 -> BGR is the slow part)."""
        if (self._gauge_raw is None or self._gauge_off
                or not any(d["label"].lower() == "gauge" for d in detections)):
            return None
        try:
            age = abs((img.getTimestamp() - self._gauge_raw.getTimestamp()).total_seconds())
        except Exception:
            age = 0.0
        if age > GAUGE_FRAME_MAX_AGE_S:
            return None
        if self._gauge_bgr is None:
            try:
                self._gauge_bgr = self._gauge_raw.getCvFrame()
            except Exception as e:
                # don't take the detector down over the gauge frame
                print(f"[IPS] gauge frame conversion failed ({e!r}); gauge back on the network frame", flush=True)
                self._gauge_off = True
                return None
        return self._gauge_bgr

    # ------------------------------------------------------------- mock
    def _run_mock(self) -> None:
        """Fake camera + detections (a new target every 3 s) for developing other subsystems."""
        cfg, size = self.cfg, 640
        if cfg.mock_image:
            pic = cv2.imread(cfg.mock_image)
            if pic is None:
                raise FileNotFoundError(cfg.mock_image)
        else:
            pic = np.full((360, 640, 3), (70, 60, 50), np.uint8)
            cv2.putText(pic, "MOCK CAMERA", (180, 190), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (200, 200, 200), 2)
        self.lb = Letterbox(size, size, cfg.content_aspect)
        frame = np.zeros((size, size, 3), np.uint8)
        frame[self.lb.top:self.lb.top + self.lb.content_h] = cv2.resize(pic, (size, self.lb.content_h))
        analysis.setup(None)
        self.status = "running (mock)"
        print("[IPS] mock mode: fake detections, no camera", flush=True)

        cycle = [("Gauge", 0.92), ("Closed", 0.88), (None, 0), ("Open", 0.81), (None, 0)]
        cy = 0.5
        seq, t0 = 0, time.monotonic()
        while not self._stop.is_set():
            t = time.monotonic() - t0
            label, conf = cycle[int(t // 3) % len(cycle)]
            dets = []
            if label:
                cx = float(0.5 + 0.25 * np.sin(t))
                dets.append({"label": label, "confidence": conf,
                             "bbox": [round(cx - 0.1, 4), round(cy - 0.12, 4), round(cx + 0.1, 4), round(cy + 0.12, 4)],
                             "valve_state": valve_state(label)})
            self._tick_fps()
            self._process(frame.copy(), {"timestamp": time.time(), "frame_seq": seq,
                                         "fps": round(self.fps, 1), "detections": dets})
            seq += 1
            self._stop.wait(1 / cfg.camera_fps)
