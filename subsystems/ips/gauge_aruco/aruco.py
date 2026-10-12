"""ArUco marker detection and pose estimation.

ArucoReader.detect() gives the ID and pose of every marker in a frame.
MarkerFilter only passes a marker on once it's been seen in 3 of the last 5
frames, and takes the median of its position. That goes to the web.

Steps (all OpenCV):
  1. grey, shrink to 960 px wide (faster, and the marker is still >40 px)
  2. close + open to wipe out the netting in front of the wall, with two
     kernel sizes so thin and thick strands are both handled. Without this
     nothing decodes behind the net
  3. cv2.aruco finds the square and reads the ID (5x5_100, and 4x4_50 for
     the Canvas printout)
  4. reject markers cut off by the image edge, too small or too oblique
  5. refine the corners on the full res frame: fit a line to each side of
     the black square and intersect them. Net strands crossing a side get
     thrown out as outliers (cornerSubPix was a lot worse behind the net)
  6. solvePnP (IPPE_SQUARE) with the 200 mm side gives the pose. Reject it if
     the reprojection error or range is off

Anything that fails a check comes back valid=False with a reason, rather than
giving a wrong ID or position.

Quick test on its own (from the folder holding taip/):
  python -m taip.aruco oak --show     or   python -m taip.aruco clip.mp4
"""
from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field

import cv2
import numpy as np

from .calib import Intrinsics, load_intrinsics
from .config import ARUCO, ARUCO_FILTER, ArucoConfig, ArucoFilterConfig


@dataclass
class Pose:
    """Marker pose from solvePnP."""
    rvec: np.ndarray                 # marker to camera rotation
    tvec: np.ndarray                 # marker centre in camera frame (m)
    reproj_px: float                 # rms reprojection error

    @property
    def camera_frame(self) -> np.ndarray:
        """UAV position relative to the marker, in camera axes (x right, y down,
        z forward). What we send to the web."""
        return -self.tvec.reshape(3)

    @property
    def marker_frame(self) -> np.ndarray:
        """UAV position in marker axes (x along the wall, y up, z out of the wall). Logged only."""
        return (-cv2.Rodrigues(self.rvec)[0].T @ self.tvec.reshape(3, 1)).reshape(3)


@dataclass
class MarkerDetection:
    """One decoded marker in one frame. valid=False means see reason."""
    marker_id: int
    dictionary: str
    corners: np.ndarray              # 4x2, TL TR BR BL like opencv
    valid: bool = False
    reason: str = ""                 # why it was rejected
    pose: Pose | None = None
    side_px: float = 0.0

    @property
    def distance_m(self) -> float | None:
        """Straight line range to the marker centre."""
        return None if self.pose is None else float(np.linalg.norm(self.pose.tvec))

    def position(self, frame: str = ARUCO.web_frame) -> np.ndarray | None:
        """x, y, z in 'camera_frame' or 'marker_frame'."""
        return None if self.pose is None else getattr(self.pose, frame)


@dataclass
class ArucoResult:
    """Everything detect() found in one frame."""
    markers: list                    # all decoded markers, valid or not
    ms: float = 0.0
    intr: Intrinsics | None = field(default=None, repr=False)   # what the pose used, for drawing

    @property
    def valid(self) -> list:
        """Only the markers that passed every check."""
        return [m for m in self.markers if m.valid]


def net_filter(gray: np.ndarray, k: int) -> np.ndarray:
    """Close then open: removes dark and light lines thinner than k px."""
    ker = cv2.getStructuringElement(cv2.MORPH_RECT, (k, k))
    return cv2.morphologyEx(cv2.morphologyEx(gray, cv2.MORPH_CLOSE, ker), cv2.MORPH_OPEN, ker)


def _side_line(g, p0, p1, inward, cell, cfg: ArucoConfig):
    """Fit a line to the side p0->p1 of the black square.

    At points along the side, sample an intensity profile across the edge.
    The edge is where (mean of a small box on the inside) - (mean of a small
    box on the outside) is most negative. A box instead of a one-pixel
    gradient means a thin net strand next to the edge doesn't win. Then fit a
    line through those points (Huber, outliers dropped). The ends of the side
    are skipped so a net knot on a corner doesn't matter.
    Returns (point, direction, inlier fraction, rms px) or None.
    """
    step = 0.5                                           # px between profile samples
    half = max(3.0, cfg.edge_search_cells * cell)        # search this far either side
    bw = max(2, int(round(0.3 * cell / step)))           # box width, in samples
    offs = np.arange(-half - bw * step, half + bw * step + 0.01, step)
    L = float(np.linalg.norm(p1 - p0))
    d = (p1 - p0) / L
    ts = np.linspace(cfg.edge_t[0], cfg.edge_t[1], max(8, int(L / 1.5))) * L
    P = p0 + ts[:, None, None] * d + offs[None, :, None] * inward      # (along, across, xy)
    prof = cv2.remap(g, P[..., 0].astype(np.float32), P[..., 1].astype(np.float32),
                     cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)

    # box difference from cumulative sums. D[:, i] = step between samples j[i] and j[i]+1
    cs = np.concatenate([np.zeros((len(ts), 1), np.float32), np.cumsum(prof, axis=1)], axis=1)
    j = np.arange(bw - 1, prof.shape[1] - bw)
    D = ((cs[:, j + 1 + bw] - cs[:, j + 1]) - (cs[:, j + 1] - cs[:, j + 1 - bw])) / bw
    rows = np.arange(len(ts))
    k = np.clip(np.argmin(D, axis=1), 1, D.shape[1] - 2)
    a, b, e = D[rows, k - 1], D[rows, k], D[rows, k + 1]   # parabola through the min
    den = a - 2 * b + e
    frac = np.clip(np.divide(0.5 * (a - e), den, out=np.zeros_like(den), where=np.abs(den) > 1e-6), -1, 1)
    across = offs[0] + step * (j[0] + k + 0.5 + frac)
    pts = p0 + ts[:, None] * d + across[:, None] * inward
    pts = pts[-b > 0.3 * max(np.median(-b), 1e-6)]          # drop weak edges
    if len(pts) < 5:
        return None

    for _ in range(3):
        vx, vy, x0, y0 = cv2.fitLine(pts.astype(np.float32), cv2.DIST_HUBER, 0, 0.01, 0.01).ravel()
        res = np.abs((pts[:, 0] - x0) * vy - (pts[:, 1] - y0) * vx)
        keep = res < max(0.75, 2.5 * np.median(res))
        if keep.all() or keep.sum() < 5:
            break
        pts = pts[keep]
    res = np.abs((pts[:, 0] - x0) * vy - (pts[:, 1] - y0) * vx)
    return np.array([x0, y0]), np.array([vx, vy]), len(pts) / len(ts), float(np.sqrt(np.mean(res ** 2)))


def refine_corners(gray: np.ndarray, corners: np.ndarray, cells: int, cfg: ArucoConfig = ARUCO):
    """Corners = where the fitted side lines meet, done twice. cells = bits +
    border, sets the search width so it stays inside the black border.
    Returns (corners, "") or (None, reason)."""
    c = corners.astype(np.float64)
    cell = float(np.mean(np.linalg.norm(c - np.roll(c, -1, axis=0), axis=1))) / cells
    # only blur the area around the marker
    pad = int(max(3.0, cfg.edge_search_cells * cell) + cell + 6)
    ox, oy = np.maximum(np.floor(c.min(axis=0)).astype(int) - pad, 0)
    ex, ey = np.ceil(c.max(axis=0)).astype(int) + pad
    g = cv2.GaussianBlur(gray[oy:ey, ox:ex], (3, 3), 0).astype(np.float32)
    c = c - [ox, oy]
    for _ in range(cfg.edge_iters):
        lines = []
        for i in range(4):
            p0, p1 = c[i], c[(i + 1) % 4]
            inward = np.array([p0[1] - p1[1], p1[0] - p0[0]]) / np.linalg.norm(p1 - p0)
            if inward @ (c.mean(axis=0) - (p0 + p1) / 2) < 0:
                inward = -inward
            fit = _side_line(g, p0, p1, inward, cell, cfg)
            if fit is None:
                return None, "edge not found"
            if fit[2] < cfg.edge_min_inliers or fit[3] > cfg.edge_max_rms_px:
                return None, f"poor line fit (inliers {fit[2]:.2f}, rms {fit[3]:.2f} px)"
            lines.append(fit[:2])
        new = []
        for i in range(4):                               # corner i is where side i-1 meets side i
            (a0, ad), (b0, bd) = lines[i - 1], lines[i]
            M = np.array([ad, -bd]).T
            if abs(np.linalg.det(M)) < 1e-6:
                return None, "parallel sides"
            new.append(a0 + np.linalg.solve(M, b0 - a0)[0] * ad)
        c = np.array(new)
    return c + [ox, oy], ""


class ArucoReader:
    """Make one of these and call detect() on each frame."""

    def __init__(self, intrinsics: Intrinsics | None = None, cfg: ArucoConfig = ARUCO):
        self.cfg = cfg
        self.intr = intrinsics              # if None, loaded for the frame size
        self._loaded: dict = {}
        p = cv2.aruco.DetectorParameters()
        p.errorCorrectionRate = cfg.error_correction_rate
        p.minMarkerPerimeterRate = cfg.min_perimeter_rate
        p.minMarkerDistanceRate = cfg.min_marker_distance_rate
        dicts = [cv2.aruco.getPredefinedDictionary(getattr(cv2.aruco, n)) for n in cfg.dictionaries]
        self.detector = cv2.aruco.ArucoDetector(dicts[0], p)
        # opencv >= 4.11 checks every dictionary in one pass (faster). older: one detector each
        self.multi = hasattr(self.detector, "detectMarkersMultiDict")
        if self.multi:
            self.detector.setDictionaries(dicts)
        else:
            self.detectors = [cv2.aruco.ArucoDetector(d, p) for d in dicts]
        h = cfg.marker_size_m / 2       # corners TL TR BR BL, the order IPPE_SQUARE wants
        self.obj = np.array([[-h, h, 0], [h, h, 0], [h, -h, 0], [-h, -h, 0]], np.float64)

    def _decode(self, img) -> list:
        """[(corners 4x2, id, dictionary name)] from the opencv detector."""
        if self.multi:
            corners, ids, _, di = self.detector.detectMarkersMultiDict(img)
            if ids is None:
                return []
            names = [self.cfg.dictionaries[int(d)] for d in np.asarray(di).ravel()]
        else:
            corners, ids, names = [], [], []
            for name, det in zip(self.cfg.dictionaries, self.detectors):
                c, i, _ = det.detectMarkers(img)
                if i is not None:
                    corners += list(c)
                    ids += list(i.ravel())
                    names += [name] * len(i)
        ids = [] if ids is None else np.asarray(ids).ravel()
        return [(c.reshape(4, 2), int(i), n) for c, i, n in zip(corners, ids, names)]

    def _intrinsics(self, w, h, intr):
        """Intrinsics for this frame size (given, set in __init__, or loaded once)."""
        intr = intr or self.intr
        if intr is None:
            if (w, h) not in self._loaded:
                self._loaded[(w, h)] = load_intrinsics(w, h)
            return self._loaded[(w, h)]
        return intr if (intr.width, intr.height) == (w, h) else intr.for_size(w, h)

    def _pose(self, corners, intr) -> Pose | None:
        """solvePnP on the 4 corners, keeps the IPPE solution with the lower error."""
        n, rvecs, tvecs, _ = cv2.solvePnPGeneric(self.obj, corners, intr.K, intr.D,
                                                 flags=cv2.SOLVEPNP_IPPE_SQUARE)
        best = None
        for r, t in zip(rvecs[:n], tvecs[:n]):      # two solutions, keep the better fit
            proj, _ = cv2.projectPoints(self.obj, r, t, intr.K, intr.D)
            err = float(np.sqrt(np.mean(np.sum((proj.reshape(-1, 2) - corners) ** 2, axis=1))))
            if best is None or err < best.reproj_px:
                best = Pose(r.reshape(3), t.reshape(3), err)
        return best

    def detect(self, frame: np.ndarray, intr: Intrinsics | None = None) -> ArucoResult:
        """Find, check and get the pose of every marker in a full BGR (or grey) frame."""
        t0 = time.perf_counter()
        cfg = self.cfg
        gray = frame if frame.ndim == 2 else cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        h, w = gray.shape
        intr = self._intrinsics(w, h, intr)

        # 1-3: find and decode on the small, net-filtered copy
        s = min(1.0, cfg.detect_long_side / float(max(h, w)))
        small = gray if s == 1.0 else cv2.resize(gray, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
        found = []
        for k in cfg.net_filter_px or (0,):
            found += self._decode(net_filter(small, k) if k > 1 else small)

        markers = []
        for c_small, mid, name in found:
            c = (c_small + 0.5) / s - 0.5                # back to full res
            ctr = c.mean(axis=0)
            if any(np.linalg.norm(m.corners.mean(axis=0) - ctr) < 0.25 * m.side_px for m in markers):
                continue                                 # same marker from the other kernel
            sides = np.linalg.norm(c - np.roll(c, -1, axis=0), axis=1)
            m = MarkerDetection(mid, name, c, side_px=float(sides.mean()))
            markers.append(m)

            # 4: checks
            b = cfg.border_margin_px
            if c.min() < b or c[:, 0].max() > w - 1 - b or c[:, 1].max() > h - 1 - b:
                m.reason = "touches image border"
                continue
            if sides.min() < cfg.min_side_px:
                m.reason = f"too small ({sides.min():.0f} px)"
                continue
            if sides.max() / sides.min() > cfg.max_side_ratio:
                m.reason = f"too oblique (sides {sides.max() / sides.min():.1f}:1)"
                continue

            # 5: refine the corners on the full res frame. If it fails, reject:
            # the unrefined corners are a few px out and throw the range off
            cells = int(name[5]) + 2                     # bits + black border, 7 for 5x5
            c, why = refine_corners(gray, c, cells, cfg)
            if c is None:
                m.reason = f"edges: {why}"
                continue
            m.corners = c

            # 6: pose
            m.pose = self._pose(c, intr)
            if m.pose is None:
                m.reason = "pose: no solution"
                continue
            d = m.distance_m
            if m.pose.reproj_px > cfg.max_reproj_px:
                m.reason = f"reprojection {m.pose.reproj_px:.1f} px"
                continue
            if not (cfg.min_range_m <= d <= cfg.max_range_m) or m.pose.tvec[2] <= 0:
                m.reason = f"range {d:.2f} m out of bounds"
                continue
            m.valid = True
        return ArucoResult(markers, (time.perf_counter() - t0) * 1000.0, intr)


# ---- filter over frames ----
@dataclass
class ConfirmedMarker:
    """MarkerFilter output for one ID."""
    marker_id: int
    confirmed: bool
    n_seen: int                      # frames seen in the window
    position: np.ndarray | None      # median position
    distance_m: float | None

    def web(self) -> dict | None:
        """JSON body for POST /api/detections (format from Tichaona's PSD)."""
        if self.position is None:
            return None
        x, y, z = (round(float(v), 3) for v in self.position)
        return {"target": "aruco", "marker_id": int(self.marker_id), "x": x, "y": y, "z": z}


class MarkerFilter:
    """Confirms a marker once it's seen in `confirm` of the last `window`
    frames (and within max_age_s), and gives the median of those positions.
    Stops one-off false IDs getting to the web."""

    def __init__(self, cfg: ArucoFilterConfig = ARUCO_FILTER, frame: str = ARUCO.web_frame):
        self.cfg = cfg
        self.frame = frame
        self.hist: dict[int, deque] = {}          # id: (t, xyz or None) per frame

    def reset(self):
        """Forget every marker."""
        self.hist.clear()

    def update(self, result: ArucoResult, t: float | None = None) -> list:
        """Add this frame's detections. Returns a ConfirmedMarker for every ID
        still in the window (check .confirmed before using it)."""
        t = time.monotonic() if t is None else t
        seen = {}
        for m in result.valid:                     # same ID twice: keep the bigger one
            if m.marker_id not in seen or m.side_px > seen[m.marker_id].side_px:
                seen[m.marker_id] = m

        out = []
        for mid in sorted(set(self.hist) | set(seen)):
            h = self.hist.setdefault(mid, deque(maxlen=self.cfg.window))
            h.append((t, seen[mid].position(self.frame) if mid in seen else None))
            pts = [p for ts, p in h if p is not None and t - ts <= self.cfg.max_age_s]
            if not pts:
                del self.hist[mid]
                continue
            med = np.median(pts[-self.cfg.pose_median:], axis=0)
            out.append(ConfirmedMarker(mid, len(pts) >= self.cfg.confirm, len(pts), med,
                                       float(np.linalg.norm(med))))
        return out


# ---- quick test on its own: python -m taip.aruco SOURCE [--show] ----
def _main():
    """Detect markers from the OAK-D or a video/image. Prints the range of each
    valid marker and the detected/lost messages the web would get."""
    import argparse

    from .camera import open_source
    from .overlay import draw_aruco
    from .tracker import MarkerSwitch

    ap = argparse.ArgumentParser(description="aruco reader test")
    ap.add_argument("source", help="oak, or a video/image path")
    ap.add_argument("--show", action="store_true")
    args = ap.parse_args()

    reader, filt, switch = ArucoReader(), MarkerFilter(), MarkerSwitch()
    t_start = time.monotonic()
    for frame, _, fps in open_source(args.source, repeat_image=10):
        t = time.monotonic() - t_start
        res = reader.detect(frame)
        conf = filt.update(res, t)
        for msg in switch.update([c for c in conf if c.confirmed and c.position is not None], t):
            print(f"{t:6.2f}s  -> {msg}")
        for m in res.markers:
            txt = f"d {m.distance_m:.3f} m" if m.valid else m.reason
            print(f"{t:6.2f}s  id {m.marker_id} ({m.dictionary}): {txt}  [{res.ms:.0f} ms]")
        if args.show:
            cv2.imshow("aruco test", draw_aruco(frame.copy(), res, res.intr, conf))
            if cv2.waitKey(1) & 0xFF == ord("q"):
                break


if __name__ == "__main__":
    _main()
