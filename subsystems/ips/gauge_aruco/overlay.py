"""Draws the TAIP results onto frames (web feed, LCD and report figures).
These all draw in place on the frame passed in."""
from __future__ import annotations

import math

import cv2
import numpy as np

from .config import ARUCO, GAUGE
from .gauge import GaugeReading


def _to_frame(M: np.ndarray, pts) -> np.ndarray:
    """Rectified gauge image points to frame pixels."""
    pts = np.asarray(pts, np.float64).reshape(-1, 2)
    return (pts @ M[:, :2].T + M[:, 2]).astype(np.int32)


def draw_gauge(frame: np.ndarray, rd: GaugeReading, filtered=None, bbox=None) -> np.ndarray:
    """Tick ring, ticks, 0/10 marks, needle and the reading."""
    th = max(2, frame.shape[0] // 400)
    if bbox is not None:
        x0, y0, x1, y1 = [int(v) for v in bbox]
        cv2.rectangle(frame, (x0, y0), (x1, y1), (255, 200, 0), th)
    M = rd.rect_to_frame
    if M is None:
        return frame
    R = float(GAUGE.rect_radius)
    C = int(2.3 * R) / 2.0

    ring = [(C + R * math.cos(t), C + R * math.sin(t)) for t in np.linspace(0, 2 * math.pi, 73)]
    cv2.polylines(frame, [_to_frame(M, ring)], True, (0, 200, 0), th)

    if rd.scale is not None:
        for a in rd.scale.tick_angles:
            p = _to_frame(M, [(C + R * math.cos(math.radians(a)), C + R * math.sin(math.radians(a)))])[0]
            cv2.circle(frame, tuple(int(v) for v in p), th + 1, (0, 200, 255), -1)
        a0 = rd.scale.ang_0
        af = rd.scale.ang_full
        for a, col in ((a0, (0, 255, 0)), (af, (0, 0, 255))):
            p = _to_frame(M, [(C + 1.08 * R * math.cos(math.radians(a)),
                               C + 1.08 * R * math.sin(math.radians(a)))])[0]
            cv2.circle(frame, tuple(int(v) for v in p), 3 * th, col, th)

    if rd.needle_deg is not None:
        t = math.radians(rd.needle_deg)
        p0, p1 = _to_frame(M, [(C, C), (C + 0.85 * R * math.cos(t), C + 0.85 * R * math.sin(t))])
        col = (0, 0, 255) if rd.valid else (128, 128, 128)
        cv2.line(frame, tuple(int(v) for v in p0), tuple(int(v) for v in p1), col, th)

    top = _to_frame(M, [(C - R, C - 1.15 * R)])[0]
    if rd.valid:
        txt = f"{rd.bar:.2f} bar"
    else:
        txt = f"invalid: {rd.reason}"
    if filtered is not None and filtered.bar is not None:
        txt += f" | med {filtered.bar:.2f}"
        if filtered.below:
            txt += " | <2 bar: DRILL OK"
    scale = max(0.5, frame.shape[0] / 1400)
    org = (int(max(5, top[0])), int(max(25, top[1])))
    cv2.putText(frame, txt, org, cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 0), th + 3)
    cv2.putText(frame, txt, org, cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 255) if rd.valid else (0, 140, 255), th)
    return frame


def draw_aruco(frame: np.ndarray, result, intr, confirmed=None) -> np.ndarray:
    """Marker outlines, pose axes and x/y/z. Rejected markers are grey with
    the reason. If confirmed (from MarkerFilter) is given, the filtered
    position is shown instead of the raw one."""
    th = max(2, frame.shape[0] // 400)
    scale = max(0.5, frame.shape[0] / 1400)
    conf = {c.marker_id: c for c in (confirmed or [])}
    for m in result.markers:
        pts = m.corners.astype(np.int32).reshape(-1, 1, 2)
        if not m.valid:
            cv2.polylines(frame, [pts], True, (128, 128, 128), th)
            org = tuple(int(v) for v in m.corners[0])
            cv2.putText(frame, f"id {m.marker_id}: {m.reason}", org, cv2.FONT_HERSHEY_SIMPLEX,
                        0.8 * scale, (0, 140, 255), th)
            continue
        cv2.polylines(frame, [pts], True, (0, 255, 0), th)
        cv2.circle(frame, tuple(int(v) for v in m.corners[0]), 2 * th, (0, 0, 255), -1)  # top left
        cv2.drawFrameAxes(frame, intr.K, intr.D, m.pose.rvec, m.pose.tvec,
                          ARUCO.marker_size_m / 2, th)
        c = conf.get(m.marker_id)
        if c is not None and c.position is not None:
            x, y, z = c.position
            tag = "" if c.confirmed else " (unconfirmed)"
        else:
            x, y, z = m.position()
            tag = " (raw)"
        lines = [f"ArUco {m.marker_id}{tag}", f"x {x:+.2f} y {y:+.2f} z {z:+.2f} m",
                 f"d {m.distance_m:.2f} m"]
        x0 = int(m.corners[:, 0].min())
        y0 = int(m.corners[:, 1].max()) + int(30 * scale)
        for i, txt in enumerate(lines):
            org = (x0, y0 + i * int(30 * scale))
            cv2.putText(frame, txt, org, cv2.FONT_HERSHEY_SIMPLEX, 0.8 * scale, (0, 0, 0), th + 3)
            cv2.putText(frame, txt, org, cv2.FONT_HERSHEY_SIMPLEX, 0.8 * scale, (0, 255, 0), th)
    return frame


def draw_detections(frame: np.ndarray, detections, valve_states=()) -> np.ndarray:
    """Griffin's boxes with label and confidence (valves green = open, red =
    closed), plus the confirmed valve states in the top left."""
    h, w = frame.shape[:2]
    th = max(2, h // 400)
    scale = max(0.5, h / 1400)
    colours = {"valve-open": (0, 200, 0), "valve-closed": (0, 0, 255), "gauge": (255, 200, 0)}
    for d in detections:
        x0, y0, x1, y1 = (int(v * s) for v, s in zip(d.bbox, (w, h, w, h)))
        col = colours.get(d.label, (200, 200, 200))
        cv2.rectangle(frame, (x0, y0), (x1, y1), col, th)
        cv2.putText(frame, f"{d.label} {d.confidence:.2f}", (x0, max(15, y0 - 8)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.8 * scale, col, th)
    if isinstance(valve_states, str):
        valve_states = [valve_states]
    for i, st in enumerate(valve_states or ()):
        txt = f"VALVE {st.upper()}"
        org = (20, int((50 + 45 * i) * scale))
        cv2.putText(frame, txt, org, cv2.FONT_HERSHEY_SIMPLEX, 1.2 * scale, (0, 0, 0), th + 3)
        cv2.putText(frame, txt, org, cv2.FONT_HERSHEY_SIMPLEX, 1.2 * scale,
                    colours["valve-" + st], th)
    return frame
