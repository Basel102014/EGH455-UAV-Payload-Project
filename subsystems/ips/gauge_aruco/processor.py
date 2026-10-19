"""TaipProcessor: runs all of Person B's processing (ArUco + gauge + valve
messages) on one frame. This is the only thing the group's IPS thread needs.

    from taip.processor import TaipProcessor
    proc = TaipProcessor()                 # once, inside the IPS thread
    res = proc.process(frame, dets)        # every frame. dets = Griffin's boxes (or [])
    res.web()                              # messages for /api/detections, usually none
    res.drill_ok                           # IF-08 flag, gauge confirmed under 2 bar
    res.draw(frame)                        # overlay frame for the web feed / LCD
    proc.reset_gauge()                     # when landing is confirmed, see below

Not thread safe, so make one per thread. The only I/O is reading the
intrinsics file once. Sending the messages is router.py's job, and ANDing
drill_ok with 'landed' is the main loop's job (not TAIP's).

The brief says the gauge is read once the UAV has landed, so the main loop
should call reset_gauge() when it confirms the landing. Otherwise a pass by
the monitor in flight while it shows < 2 bar would already have latched
drill_ok.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

import numpy as np

from .aruco import ArucoReader, ArucoResult, MarkerFilter
from .calib import Intrinsics
from .detections import best
from .gauge import (FilteredGauge, GaugeFilter, GaugeReader, GaugeReading, bbox_from_reading,
                    bbox_to_px, locate_gauge)
from .tracker import GaugeReporter, MarkerSwitch, ValveSwitch


@dataclass
class TaipResult:
    """Everything TAIP found in one frame."""
    t: float                                   # timestamp used for the filters
    aruco: ArucoResult                         # every marker this frame, valid or not
    markers: list                              # ConfirmedMarker per ID from MarkerFilter
    gauge: GaugeReading | None = None          # None if no gauge box this frame
    gauge_filtered: FilteredGauge | None = None
    gauge_bbox: tuple | None = field(default=None, repr=False)   # pixels
    detections: list = field(default_factory=list, repr=False)   # Griffin's boxes this frame
    valve_state: str | None = None             # latest confirmed "open" / "closed", None = no valve
    valve_states: list = field(default_factory=list)   # every valve currently detected
    drill_ok: bool = False                     # gauge confirmed under 2 bar (latched)
    events: list = field(default_factory=list)  # web messages from this frame, often none
    ms: float = 0.0

    @property
    def confirmed(self) -> list:
        """Markers seen in 3 of the last 5 frames, with a position."""
        return [c for c in self.markers if c.confirmed and c.position is not None]

    @property
    def gauge_bar(self) -> float | None:
        """Filtered gauge value, None until there are enough valid readings."""
        return None if self.gauge_filtered is None else self.gauge_filtered.bar

    def web(self) -> list:
        """Bodies for POST /api/detections from this frame (usually none)."""
        return list(self.events)

    def draw(self, frame: np.ndarray) -> np.ndarray:
        """Annotated copy of the frame for the web feed / LCD."""
        from .overlay import draw_aruco, draw_detections, draw_gauge
        vis = frame.copy()
        draw_detections(vis, self.detections, self.valve_states)
        if self.aruco.intr is not None:
            draw_aruco(vis, self.aruco, self.aruco.intr, self.markers)
        if self.gauge is not None:
            draw_gauge(vis, self.gauge, self.gauge_filtered, self.gauge_bbox)
        return vis


class TaipProcessor:
    """Holds the ArUco + gauge readers and filters for one camera stream.

    search_gauge=True finds the gauge without YOLO (Hough circles, then tracks
    it from the last good reading). It's slow, so only use it for videos and
    --mock runs, or the OAK-D before Griffin's blob is ready. On the robot
    Griffin's box is used instead.
    """

    def __init__(self, intrinsics: Intrinsics | None = None, search_gauge: bool = False,
                 search_every_s: float = 1.0, track_hold_s: float = 0.5):
        self.aruco = ArucoReader(intrinsics)
        self.marker_filter = MarkerFilter()
        self.marker_switch = MarkerSwitch()
        self.gauge_reporter = GaugeReporter()
        self.valve_switch = ValveSwitch()
        self.gauge = GaugeReader()
        self.gauge_filter = GaugeFilter()
        self.search_gauge = search_gauge
        self.search_every_s = search_every_s   # full frame search is slow, don't run it every frame
        self.track_hold_s = track_hold_s       # keep the tracked box through bad frames for this long
        self._track = None                     # px box from the last valid gauge reading
        self._track_t = float("-inf")          # when that reading was
        self._last_search = float("-inf")

    def reset(self):
        """Clear all the filters (new flight). Also clears the drill latch and
        drops detected markers/valves without sending 'lost'."""
        self.marker_filter.reset()
        self.marker_switch.reset()
        self.valve_switch.reset()
        self.reset_gauge()

    def reset_gauge(self):
        """Clear only the gauge readings and the drill latch. Call this when the
        UAV has landed so drill_ok only comes from readings taken on the pad.
        ArUco and valve tracking carry on as normal."""
        self.gauge_filter.reset()
        self.gauge_reporter.reset()
        self._track = None
        self._track_t = float("-inf")
        self._last_search = float("-inf")

    def _find_gauge(self, frame, gauge_bbox, t):
        """Pixel box to read the gauge in: Griffin's box if there is one, else
        the tracked/searched box when search_gauge is on, else None."""
        if gauge_bbox is not None:
            return bbox_to_px(gauge_bbox, frame.shape)
        if not self.search_gauge:
            return None
        if self._track is None and t - self._last_search >= self.search_every_s:
            self._last_search = t
            return locate_gauge(frame, self.gauge)
        return self._track

    def process(self, frame: np.ndarray, detections=None, t: float | None = None,
                read_gauge: bool = True, gauge_bbox=None) -> TaipResult:
        """Process one full BGR frame.

        detections: Griffin's boxes for this frame (list of Detection), or None.
        t: timestamp in seconds, defaults to time.monotonic().
        read_gauge: False skips the gauge (it's the slow part).
        gauge_bbox: (xmin, ymin, xmax, ymax), normalised or px. Overrides the
        'gauge' box from detections.
        """
        t0 = time.perf_counter()
        t = time.monotonic() if t is None else t
        detections = list(detections or [])
        if gauge_bbox is None:
            g = best(detections, "gauge")
            gauge_bbox = None if g is None else g.bbox

        # aruco and valves run every frame
        ar = self.aruco.detect(frame)
        markers = self.marker_filter.update(ar, t)
        events = self.marker_switch.update(
            [c for c in markers if c.confirmed and c.position is not None], t)
        events += self.valve_switch.update(detections, t)

        rd = filt = bbox = None
        if read_gauge:
            rd, filt, bbox, gauge_events = self.process_gauge(frame, gauge_bbox, t)
            events += gauge_events

        return TaipResult(t=t, aruco=ar, markers=markers, gauge=rd, gauge_filtered=filt,
                          gauge_bbox=bbox, detections=detections,
                          valve_state=self.valve_switch.state,
                          valve_states=self.valve_switch.states,
                          drill_ok=self.gauge_filter.latched, events=events,
                          ms=(time.perf_counter() - t0) * 1000.0)

    def process_gauge(self, frame: np.ndarray, gauge_bbox=None, t: float | None = None):
        """Only the gauge part of process(): read, filter, report.
        Returns (reading or None, FilteredGauge, px box or None, events).

        It only touches the gauge state, so it can run on a worker thread while
        process(read_gauge=False) carries on with ArUco on the main one.
        Don't run two of these at once, or this alongside reset_gauge()."""
        t = time.monotonic() if t is None else t
        rd = None
        bbox = self._find_gauge(frame, gauge_bbox, t)
        if bbox is not None:
            rd = self.gauge.read(frame, bbox)
            if self.search_gauge and gauge_bbox is None:
                if rd.valid:
                    self._track, self._track_t = bbox_from_reading(rd), t
                elif t - self._track_t > self.track_hold_s:
                    # one bad frame shouldn't lose the gauge, but drop it
                    # after a while in case it has really gone
                    self._track = None
        # update even with no box so old readings age out of the median
        filt = self.gauge_filter.update(rd or GaugeReading(False, reason="no gauge box"), t)
        return rd, filt, bbox, self.gauge_reporter.update(filt, t)

