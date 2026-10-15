"""Turns per-frame results into web messages, so the web isn't sent the same
thing 30 times a second.

MarkerSwitch   per ArUco ID: 'detected' once when confirmed, a quiet
               'position' every update_s (for the HLO-M-3 log), 'lost' after
               hold_s with no confirm
ValveSwitch    per valve: 'detected' once it's in 3 of the last 5 frames,
               'changed' when open/closed flips, 'lost' after hold_s
GaugeReporter  filtered gauge value when it first appears, then only when it
               moves (at most once a second)

The hold time stops the switches flickering. Behind the net `confirmed` drops
in and out every few frames, but each confirm resets the timer.
"""
from __future__ import annotations

import math
from collections import Counter, deque

from .config import (GAUGE_REPORT, MARKER_SWITCH, VALVE_SWITCH, GaugeReportConfig,
                     MarkerSwitchConfig, ValveSwitchConfig)
from .detections import VALVE_STATE


def _xyz(c) -> dict:
    """Rounded x, y, z of a ConfirmedMarker."""
    body = c.web()
    return {"x": body["x"], "y": body["y"], "z": body["z"]}


class MarkerSwitch:
    """Detected / position / lost messages for each ArUco ID."""

    def __init__(self, cfg: MarkerSwitchConfig = MARKER_SWITCH):
        self.cfg = cfg
        self.last_seen: dict[int, float] = {}    # id: time last confirmed (switch is up)
        self.last_sent: dict[int, float] = {}    # id: time x, y, z last sent

    @property
    def detected(self) -> list:
        """IDs whose switch is up."""
        return sorted(self.last_seen)

    def reset(self):
        """Drop everything without sending 'lost'."""
        self.last_seen.clear()
        self.last_sent.clear()

    def update(self, confirmed: list, t: float) -> list:
        """confirmed: ConfirmedMarker list from this frame (TaipResult.confirmed).
        Returns the messages to POST, possibly none."""
        out = []
        for c in confirmed:
            mid = int(c.marker_id)
            msg = {"target": "aruco", "marker_id": mid}
            if mid not in self.last_seen:
                out.append({**msg, "event": "detected", **_xyz(c)})
                self.last_sent[mid] = t
            elif self.cfg.update_s is not None and t - self.last_sent[mid] >= self.cfg.update_s:
                out.append({**msg, "event": "position", **_xyz(c)})
                self.last_sent[mid] = t
            self.last_seen[mid] = t
        for mid in sorted(self.last_seen):
            if t - self.last_seen[mid] > self.cfg.hold_s:
                out.append({"target": "aruco", "marker_id": mid, "event": "lost"})
                del self.last_seen[mid]
                self.last_sent.pop(mid, None)
        return out


class GaugeReporter:
    """Decides when the filtered gauge value is worth sending again."""

    def __init__(self, cfg: GaugeReportConfig = GAUGE_REPORT):
        self.cfg = cfg
        self.reset()

    def reset(self):
        """Forget what was last sent."""
        self.last_bar: float | None = None
        self.last_t = float("-inf")
        self.last_below = False

    def update(self, filtered, t: float) -> list:
        """filtered: FilteredGauge or None. Returns [] or [gauge message].
        The value that trips the drill flag is always sent straight away."""
        if filtered is None or filtered.bar is None:
            return []
        tripped = filtered.below and not self.last_below
        if not tripped and self.last_bar is not None and (
                t - self.last_t < self.cfg.min_interval_s
                or abs(filtered.bar - self.last_bar) < self.cfg.min_change_bar):
            return []
        self.last_bar, self.last_t, self.last_below = filtered.bar, t, filtered.below
        return [filtered.web()]


class _ValveTrack:
    """One valve being followed between frames."""

    def __init__(self, vid: int, centre, window: int):
        self.id = vid
        self.centre = centre
        self.hist: deque = deque(maxlen=window)   # (state or None, confidence) per frame
        self.state: str | None = None             # confirmed state, None = not detected yet
        self.last_seen = float("-inf")            # last confirm


def _centre(b):
    """Centre of a box (x0, y0, x1, y1)."""
    return ((b[0] + b[2]) / 2.0, (b[1] + b[3]) / 2.0)


def _iou(a, b):
    """Intersection over union of two boxes."""
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    inter = w * h
    return inter / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter)


class ValveSwitch:
    """Detected / changed / lost messages for each valve in view.

    Each valve gets its own track, matched between frames by box centre, so
    an open and a closed valve in the same shot are two targets. Open and
    closed boxes overlapping on the same valve count once (the more confident
    one). The body is Tichaona's {"target": "valve", "state", "confidence"}
    plus "event" and "valve_id"."""

    def __init__(self, cfg: ValveSwitchConfig = VALVE_SWITCH):
        self.cfg = cfg
        self.reset()

    def reset(self):
        """Drop every valve without sending 'lost'."""
        self.tracks: list[_ValveTrack] = []
        self._next_id = 1

    @property
    def states(self) -> list:
        """Confirmed states of the valves currently detected."""
        return [tr.state for tr in self.tracks if tr.state is not None]

    @property
    def state(self) -> str | None:
        """State of the valve confirmed most recently, None = no valve."""
        up = [tr for tr in self.tracks if tr.state is not None]
        return max(up, key=lambda tr: tr.last_seen).state if up else None

    def _boxes(self, detections):
        """Valve boxes this frame, most confident first, overlapping ones merged."""
        boxes = sorted((d for d in detections or () if d.label in VALVE_STATE),
                       key=lambda d: -d.confidence)
        keep = []
        for d in boxes:
            if all(_iou(d.bbox, k.bbox) < self.cfg.same_valve_iou for k in keep):
                keep.append(d)
        return keep

    def update(self, detections, t: float) -> list:
        """detections: Griffin's boxes this frame. Returns the messages to POST."""
        free = list(self.tracks)
        hits = {}
        for d in self._boxes(detections):
            c = _centre(d.bbox)
            near = [(math.dist(c, tr.centre), tr) for tr in free]
            near = [x for x in near if x[0] <= self.cfg.match_dist]
            if near:
                tr = min(near, key=lambda x: x[0])[1]
                free.remove(tr)
            else:
                tr = _ValveTrack(self._next_id, c, self.cfg.window)
                self._next_id += 1
                self.tracks.append(tr)
            tr.centre = c
            hits[tr.id] = d

        out = []
        for tr in list(self.tracks):
            d = hits.get(tr.id)
            tr.hist.append((None, 0.0) if d is None else (VALVE_STATE[d.label], d.confidence))
            seen = [(s, c) for s, c in tr.hist if s is not None]
            if len(seen) >= self.cfg.confirm:
                counts = Counter(s for s, _ in seen)
                top = max(counts.values())
                # majority, a tie goes to the most recent
                state = next(s for s, _ in reversed(seen) if counts[s] == top)
                conf = round(max(c for s, c in seen if s == state), 2)
                if state != tr.state:
                    event = "detected" if tr.state is None else "changed"
                    out.append({"target": "valve", "event": event, "state": state,
                                "confidence": conf, "valve_id": tr.id})
                    tr.state = state
                tr.last_seen = t
            elif tr.state is not None and t - tr.last_seen > self.cfg.hold_s:
                out.append({"target": "valve", "event": "lost", "state": tr.state,
                            "valve_id": tr.id})
                self.tracks.remove(tr)
            elif tr.state is None and not seen:
                self.tracks.remove(tr)              # never confirmed and out of the window
        return out
