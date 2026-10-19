"""Pressure gauge reader (0-10 bar dial).

GaugeReader.read() gives one reading per frame from the gauge box (Griffin's
YOLO box, pixels or normalised). GaugeFilter takes the median of the recent
readings and decides when we're under 2 bar. Settings for both dial models
(Bourdon and FESTO) are in config.py.

Steps:
  1. crop the box and resize it
  2. guess the dial centre (middle of the crop, or Hough circles if that fails)
  3. find the ticks and fit an ellipse through their outer ends
  4. warp the ellipse to a circle so an angled view looks face on (done twice)
  5. fit the tick angles and work out which tick is 0 bar from the notch and
     the big/small tick pattern (the 0 tick is hidden under the stop pin)
  6. find the needle, pick the pointer (the thinner arm) and take its angle
     where it crosses the tick ring
  7. angle to bar using the fitted scale

If a step isn't confident the reading comes back invalid with a reason. A
skipped frame doesn't matter but a wrong value could start the drill, so
the checks are strict.

Quick test on its own (from the folder holding taip/):
  python -m taip.gauge oak --show     or   python -m taip.gauge clip.mp4
"""
from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import dataclass, field, replace

import cv2
import numpy as np

from .config import GAUGE, GAUGE_FILTER, GAUGE_MODELS, GaugeConfig, GaugeFilterConfig


# ---- result types ----
@dataclass
class ScaleFit:
    """Fitted dial scale, maps a needle angle to bar."""
    ang_0: float          # angle of the 0 bar tick (deg, 0 = +x, clockwise)
    ang_full: float       # angle of the 10 bar tick
    deg_per_bar: float    # average, just for display
    n_ticks: int
    rms_deg: float
    tick_angles: np.ndarray   # ticks used, in the rectified image
    table_rel: np.ndarray = field(default=None, repr=False)   # lookup table: angle past ang_0
    table_bar: np.ndarray = field(default=None, repr=False)   # and the matching bar value


@dataclass
class GaugeReading:
    """One frame's reading. valid=False means don't use bar, see reason."""
    valid: bool
    bar: float | None = None
    needle_deg: float | None = None
    confidence: float = 0.0
    reason: str = ""                 # why it was rejected
    n_ticks: int = 0
    tick_rms_deg: float = float("nan")
    ms: float = 0.0
    model: str = ""                  # which gauge model's settings read it
    # rectified image to frame, only used for drawing
    rect_to_frame: np.ndarray | None = field(default=None, repr=False)
    scale: ScaleFit | None = field(default=None, repr=False)
    debug: dict = field(default_factory=dict, repr=False)


# ---- helpers ----
def _odd(n: float) -> int:
    """Round to an odd kernel size (at least 3)."""
    n = max(3, int(round(n)))
    return n if n % 2 else n + 1


def darkness(gray: np.ndarray, r: float, cfg: GaugeConfig = GAUGE) -> np.ndarray:
    """How much darker each pixel is than the dial face around it (0 to 1).

    A closing with a kernel bigger than the ticks and needle gives the
    background (face, glare, shading). Dividing by it means lighting doesn't
    matter as much as it does with a plain threshold.
    """
    g = cv2.GaussianBlur(gray, (3, 3), 0)
    # background is smooth so do it at 1/4 res, much faster
    q = 4
    small = cv2.resize(g, (g.shape[1] // q, g.shape[0] // q), interpolation=cv2.INTER_AREA)
    k = _odd(cfg.bg_kernel * r / q)
    ker = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    bg = cv2.morphologyEx(small, cv2.MORPH_CLOSE, ker)
    bg = cv2.resize(bg, (g.shape[1], g.shape[0]), interpolation=cv2.INTER_LINEAR)
    bg = cv2.max(bg, g).astype(np.float32)
    # already 0 to 1 since g <= bg, so no clip needed
    return (bg - g) / np.maximum(bg, 20.0)


def ink_gray(bgr: np.ndarray, cfg: GaugeConfig = GAUGE) -> np.ndarray:
    """Grey image where coloured print (FESTO's blue psi scale) counts as background,
    so only black ink and the needle are dark."""
    if bgr.ndim == 2:
        return bgr
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    if not cfg.ignore_colour:
        return gray
    # max - min channel, not saturation: near black pixels have noisy saturation
    # (camera colour cast) but their channels are all low so the difference is small
    b, g, r = cv2.split(bgr)
    chroma = cv2.subtract(cv2.max(cv2.max(b, g), r), cv2.min(cv2.min(b, g), r))
    coloured = chroma > cfg.colour_chroma
    if cfg.colour_blue:
        # a small or soft dial blurs the thin blue ticks into the white face and
        # they drop under the chroma limit, then the psi ticks get read as bar
        # ticks. so anything bluer than the face's own colour cast goes too
        blue = cv2.subtract(b, cv2.max(g, r)).astype(np.int16)
        face = gray > np.percentile(gray, 70)
        cast = float(np.median(blue[face])) if face.any() else 0.0
        coloured |= blue > cast + cfg.colour_blue
    k = cfg.colour_grow
    coloured = cv2.dilate(coloured.astype(np.uint8), np.ones((k, k), np.uint8)).astype(bool)
    gray = gray.copy()
    gray[coloured] = 255
    return gray


def drop_arcs(binary: np.ndarray, cx: float, cy: float, rmax: float,
              cfg: GaugeConfig = GAUGE) -> np.ndarray:
    """Cut circular lines (scale arc, dial edge) out of a mask so ticks that touch
    them come out as separate blobs. Unwrapped around the centre an arc is a long
    run along the angle axis and a tick is short."""
    H, W = 720, max(16, int(rmax))
    pol = cv2.warpPolar(binary * 255, (W, H), (cx, cy), rmax, cv2.WARP_POLAR_LINEAR)
    run = max(3, int(round(cfg.arc_min_deg * H / 360.0)))
    # widen along the radius first so a slightly off centre (wavy) arc still counts
    wide = cv2.dilate(pol, np.ones((1, 5), np.uint8))
    arc = cv2.morphologyEx(wide, cv2.MORPH_OPEN, np.ones((run, 1), np.uint8)) & pol
    back = cv2.warpPolar(arc, (binary.shape[1], binary.shape[0]), (cx, cy), rmax,
                         cv2.WARP_POLAR_LINEAR | cv2.WARP_INVERSE_MAP)
    # the inverse warpPolar leaves whatever was in memory outside rmax, which
    # made FESTO reads change from run to run on the same frame. clear it
    yy, xx = np.ogrid[:binary.shape[0], :binary.shape[1]]
    r_ok = rmax * (W - 1) / W                   # last polar column rounds off the edge too
    back[(xx - cx) ** 2 + (yy - cy) ** 2 > r_ok * r_ok] = 0
    back = cv2.dilate((back > 0).astype(np.uint8), np.ones((3, 3), np.uint8))
    return binary & (1 - back)


def _otsu01(vals: np.ndarray, floor: float = 0.12) -> float:
    """Otsu on a 0-1 array, with a floor so a blank dial doesn't give a tiny threshold."""
    if vals.size == 0:
        return floor
    u8 = np.clip(vals * 255.0, 0, 255).astype(np.uint8).reshape(-1, 1)
    t, _ = cv2.threshold(u8, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    return max(floor, float(t) / 255.0)


def bbox_to_px(bbox, shape, normalised: bool | None = None):
    """Box (x0, y0, x1, y1) to pixels. normalised=None guesses from the values."""
    h, w = shape[:2]
    x0, y0, x1, y1 = [float(v) for v in bbox]
    if normalised is None:
        normalised = max(x0, y0, x1, y1) <= 1.5
    if normalised:
        x0, x1, y0, y1 = x0 * w, x1 * w, y0 * h, y1 * h
    return x0, y0, x1, y1


# ---- crop and rough dial position ----
def crop_gauge(frame, bbox=None, normalised=None, cfg: GaugeConfig = GAUGE):
    """Square crop around the box resized to work_size. Returns (crop, frame->crop affine)."""
    h, w = frame.shape[:2]
    if bbox is None:
        x0, y0, x1, y1 = 0.0, 0.0, float(w), float(h)
    else:
        x0, y0, x1, y1 = bbox_to_px(bbox, frame.shape, normalised)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    half = max(x1 - x0, y1 - y0) / 2 * (1 + 2 * cfg.crop_pad)
    X0, Y0 = int(max(0, cx - half)), int(max(0, cy - half))
    X1, Y1 = int(min(w, cx + half)), int(min(h, cy + half))
    crop = frame[Y0:Y1, X0:X1]
    if crop.size == 0:
        return None, None
    s = cfg.work_size / float(max(crop.shape[:2]))
    interp = cv2.INTER_AREA if s < 1 else cv2.INTER_CUBIC
    work = cv2.resize(crop, None, fx=s, fy=s, interpolation=interp)
    f2w = np.array([[s, 0, -s * X0], [0, s, -s * Y0]], np.float64)
    return work, f2w


def hough_dials(gray: np.ndarray, cfg: GaugeConfig = GAUGE, n: int = 3):
    """A few Hough circle candidates (cx, cy, r), big and central ones first."""
    h, w = gray.shape[:2]
    side = min(h, w)
    blur = cv2.medianBlur(gray, 5)
    circles = cv2.HoughCircles(
        blur, cv2.HOUGH_GRADIENT, dp=1.2, minDist=side * 0.05,
        param1=100, param2=cfg.hough_param2,
        minRadius=int(cfg.hough_r_lo * side), maxRadius=int(cfg.hough_r_hi * side))
    if circles is None:
        return []
    scored = []
    for x, y, r in circles[0][:15]:
        off = math.hypot(x - w / 2, y - h / 2) / side
        scored.append((r / side - 1.5 * off, (float(x), float(y), float(r))))
    scored.sort(key=lambda t: -t[0])
    return [c for _, c in scored[:n]]


# ---- ticks ----
def find_ticks(dark: np.ndarray, cx: float, cy: float, r: float,
               r_lo: float, r_hi: float, cfg: GaugeConfig = GAUGE):
    """Find the tick marks: dark blobs that are long and point at the centre.

    Returns an (N, 7) array (angle, outer x, outer y, centroid radius / r,
    length, width, area) and the binary mask.
    """
    in_dial = np.zeros(dark.shape, np.uint8)
    cv2.circle(in_dial, (int(round(cx)), int(round(cy))), int(r * r_hi), 1, -1)
    in_dial = in_dial.astype(bool)
    # ticks are fainter than the needle so threshold below otsu
    thr = max(0.10, cfg.tick_thr_scale * _otsu01(dark[in_dial]))
    binary = ((dark > thr) & in_dial).astype(np.uint8)
    if cfg.cut_arcs:
        # FESTO ticks are joined onto a printed arc and come out as one big blob
        binary = drop_arcs(binary, cx, cy, r * r_hi, cfg)
    return _tick_blobs(binary, cx, cy, r, r_lo, r_hi, cfg), binary


def _tick_blobs(binary, cx, cy, r, r_lo, r_hi, cfg):
    """Keep the blobs in the mask that are tick sized, long and point at the centre."""
    n, labels, stats, cents = cv2.connectedComponentsWithStats(binary, connectivity=8)
    none = np.zeros((0, 7), np.float64)
    if n <= 1:
        return none

    # size and radius checks on every blob at once (cheap, from the stats)
    area = stats[:, cv2.CC_STAT_AREA]
    rf = np.hypot(cents[:, 0] - cx, cents[:, 1] - cy) / r
    a_lo, a_hi = cfg.tick_area_lo * r * r, cfg.tick_area_hi * r * r
    cand = (area >= a_lo) & (area <= a_hi) & (area >= 4) & (rf >= r_lo) & (rf <= r_hi)
    cand[0] = False                                     # background
    if not cand.any():
        return none

    # shape of every candidate blob in one pass over the pixels instead of a
    # loop per blob (that loop was ~40% of the read time)
    idx = np.flatnonzero(binary)
    lab = labels.ravel()[idx]
    sel = cand[lab]
    idx, lab = idx[sel], lab[sel]
    ys, xs = np.divmod(idx, binary.shape[1])
    dx = xs - cents[lab, 0]
    dy = ys - cents[lab, 1]
    den = np.maximum(area - 1, 1).astype(np.float64)   # np.cov's n - 1
    sxx = np.bincount(lab, dx * dx, n) / den
    syy = np.bincount(lab, dy * dy, n) / den
    sxy = np.bincount(lab, dx * dy, n) / den
    # eigenvalues of the 2x2 covariance, small then big
    mid = (sxx + syy) / 2
    rt = np.sqrt(((sxx - syy) / 2) ** 2 + sxy ** 2)
    ev0, ev1 = mid - rt, mid + rt

    # outer end of each blob = its pixel furthest from the centre (first one on a tie)
    d = np.hypot(xs - cx, ys - cy)
    o = np.lexsort((-np.arange(len(d)), d, lab))
    last = np.r_[np.nonzero(np.diff(lab[o]))[0], len(o) - 1]
    far = np.zeros(n, np.int64)
    far[lab[o[last]]] = o[last]

    cos_align = math.cos(math.radians(cfg.tick_align_deg))
    out = []
    for i in np.nonzero(cand)[0]:
        e0, e1 = float(ev0[i]), float(ev1[i])
        if e0 <= 1e-6:
            e0 = 1e-3
        elong = math.sqrt(e1 / e0)
        if elong < cfg.tick_elong:
            continue
        px, py = cents[i]
        # direction of the long axis
        a, b, c = sxx[i], sxy[i], syy[i]
        v1, v2 = (b, e1 - a), (e1 - c, b)
        vx, vy = v1 if abs(v1[0]) + abs(v1[1]) >= abs(v2[0]) + abs(v2[1]) else v2
        nv = math.hypot(vx, vy)
        if nv == 0:                                     # round blob, sxy = 0 and sxx = syy
            vx, vy, nv = 1.0, 0.0, 1.0
        rad_n = max(rf[i] * r, 1e-6)
        if abs((vx * (px - cx) + vy * (py - cy)) / (nv * rad_n)) < cos_align:
            continue
        j = far[i]
        ang = math.degrees(math.atan2(py - cy, px - cx)) % 360.0
        out.append((ang, xs[j], ys[j], rf[i], 4.0 * math.sqrt(e1), 4.0 * math.sqrt(e0), area[i]))
    return np.array(out, np.float64).reshape(-1, 7)


def fit_ellipse(points: np.ndarray, tol: float = 0.06):
    """Ellipse through the outer tick ends, refit without outliers. None if it fails."""
    pts = points.astype(np.float32)
    for _ in range(3):
        if len(pts) < 6:
            return None
        e = cv2.fitEllipse(pts)
        (ex, ey), (w, h), ang = e
        if min(w, h) < 4:
            return None
        # 1.0 means on the ellipse
        t = math.radians(ang)
        u = np.array([math.cos(t), math.sin(t)])
        v = np.array([-math.sin(t), math.cos(t)])
        d = pts - np.array([ex, ey], np.float32)
        rr = np.sqrt((d @ u / (w / 2)) ** 2 + (d @ v / (h / 2)) ** 2)
        keep = np.abs(rr - 1.0) < tol
        if keep.all():
            return e
        pts = pts[keep]
    return e if len(pts) >= 6 else None


def ellipse_to_circle(e, out_c: float, out_r: float) -> np.ndarray:
    """Affine that maps ellipse e to a circle of radius out_r at (out_c, out_c).
    Keeps the axis directions so up stays up."""
    (ex, ey), (w, h), ang = e
    t = math.radians(ang)
    u = np.array([[math.cos(t)], [math.sin(t)]])
    v = np.array([[-math.sin(t)], [math.cos(t)]])
    M = out_r * (u @ u.T / (w / 2) + v @ v.T / (h / 2))
    tvec = np.array([out_c, out_c]) - M @ np.array([ex, ey])
    return np.hstack([M, tvec.reshape(2, 1)])


def ring_model(points: np.ndarray):
    """Ellipse through the tick ends, or a circle if the ellipse fit fails."""
    pts = np.asarray(points, np.float64)
    e = fit_ellipse(pts)
    if e is not None:
        return e
    # least squares circle (Kasa): x^2 + y^2 = 2ax + 2by + c
    M = np.column_stack([2 * pts[:, 0], 2 * pts[:, 1], np.ones(len(pts))])
    a, b, c = np.linalg.lstsq(M, (pts ** 2).sum(1), rcond=None)[0]
    rr = math.sqrt(max(c + a * a + b * b, 1.0))
    return ((float(a), float(b)), (2 * rr, 2 * rr), 0.0)


# ---- scale fit ----
def _scale_model(k, u, start, step, harmonic):
    """Fit u = a + b*k + c*sin(phi) + d*cos(phi) to the ticks (phi = tick angle).
    The sin/cos part takes up the perspective error left after rectifying."""
    span = (k.max() - k.min()) * step                    # degrees covered by the ticks
    if harmonic and len(k) >= 10 and span >= 160.0:
        ph = np.radians(u + start)
        X = np.column_stack([np.ones(len(k)), k, np.sin(ph), np.cos(ph)])
        a, b, c, d = np.linalg.lstsq(X, u, rcond=None)[0]
        if 0.85 * step <= b <= 1.15 * step and math.hypot(c, d) < 8.0:
            return np.array([a, b, c, d])
    if span >= 135.0:
        b, a = np.polyfit(k, u, 1)
        if 0.85 * step <= b <= 1.15 * step:
            return np.array([a, b, 0.0, 0.0])
    b = step
    return np.array([float(np.mean(u - b * k)), b, 0.0, 0.0])


def _model_resid(coef, k, u, start):
    """Tick angle minus what the scale model predicts for it."""
    ph = np.radians(u + start)
    return u - (coef[0] + coef[1] * k + coef[2] * np.sin(ph) + coef[3] * np.cos(ph))


def _model_pred(coef, k, start):
    """Predicted angle (from start) for tick index k. k can be fractional."""
    x = coef[0] + coef[1] * np.asarray(k, np.float64)
    for _ in range(3):                                   # phi depends on x so iterate
        ph = np.radians(x + start)
        x = coef[0] + coef[1] * np.asarray(k, np.float64) + coef[2] * np.sin(ph) + coef[3] * np.cos(ph)
    return x


def fit_scale(ticks: np.ndarray, cfg: GaugeConfig = GAUGE) -> tuple[ScaleFit | None, str]:
    """Fit the tick angles and work out which tick is 0 bar.

    The big gap at the bottom (the notch) shows where the scale starts. If end
    ticks are missing there are a few possible offsets, chosen using the
    big/small tick pattern and where the notch is.
    """
    if len(ticks) < cfg.min_ticks:
        return None, f"only {len(ticks)} ticks"

    ang = ticks[:, 0]
    order = np.argsort(ang)
    ang, size = ang[order], ticks[order, 6]
    gaps = np.diff(np.append(ang, ang[0] + 360.0))
    gi = int(np.argmax(gaps))

    n_total = int(round(cfg.full_scale_bar / cfg.tick_step_bar)) + 1
    step = cfg.sweep_deg / (n_total - 1)
    # the usual gap between ticks has to fit this model (1 tick, or 2 when only
    # the big ones were found). a 0.25 bar dial read as 0.5 bar would be garbage
    rest = np.delete(gaps, gi)
    rest = rest[rest > 1.5]
    if len(rest) == 0:
        return None, "no tick spacing"
    spacing = float(np.median(rest)) / step
    if not any(abs(spacing / m - 1) <= cfg.spacing_tol for m in cfg.spacing_mults):
        return None, f"tick spacing {spacing:.2f} steps, not a {cfg.name} dial"

    # text in the notch (FESTO's "1bar = 0.1MPa") can pass as a few ticks and
    # split the notch. drop groups of 1-2 ticks with big gaps both sides, about
    # notch sized together, where a gap isn't a whole number of tick spacings
    # (real ticks either side of a needle-sized gap are on the spacing). groups
    # of 3-4 only if they're unevenly spaced inside too, like text is
    notch = 360.0 - cfg.sweep_deg
    pitch = spacing * step                              # measured degrees per found tick

    def off_grid(g):
        q = g / pitch
        return abs(q - round(q)) > 0.25

    while len(ang) >= cfg.min_ticks:
        brk = np.nonzero(gaps > 2.5 * step)[0]          # run ends after these
        drop = None
        for a, b in zip(brk, np.roll(brk, -1)):
            n_run = (b - a) % len(ang)                  # ticks a+1 .. b
            if 1 <= n_run <= 4:
                inside = [gaps[(a + 1 + j) % len(ang)] for j in range(n_run)]
                span = gaps[a] + sum(inside)
                uneven = n_run <= 2 or any(off_grid(g) for g in inside[:-1])
                if span >= 0.6 * notch and uneven and (off_grid(gaps[a]) or off_grid(inside[-1])):
                    drop = [(a + 1 + j) % len(ang) for j in range(n_run)]
                    break
        if drop is None:
            break
        ang, size = np.delete(ang, drop), np.delete(size, drop)
        gaps = np.diff(np.append(ang, ang[0] + 360.0))
        gi = int(np.argmax(gaps))
    if len(ang) < cfg.min_ticks:
        return None, f"only {len(ang)} ticks"
    if gaps[gi] < 2.5 * step:
        return None, "no notch between 10 and 0"
    start = ang[(gi + 1) % len(ang)]
    u = (ang - start) % 360.0
    o2 = np.argsort(u)
    u, size = u[o2], size[o2]

    # tick split in two, keep the bigger half
    keep = np.ones(len(u), bool)
    for i in range(1, len(u)):
        if u[i] - u[i - 1] < 0.4 * step:
            drop = i if size[i] < size[i - 1] else i - 1
            keep[drop] = False
    u, size = u[keep], size[keep]
    if len(u) < cfg.min_ticks:
        return None, f"only {len(u)} ticks"
    start, u = start + u[0], u - u[0]

    # number the ticks one after another using the measured spacing. just
    # rounding u/step can be out by a whole tick by the far end of the dial
    d = np.diff(u)
    local = float(np.median(d[d < 1.5 * step])) if (d < 1.5 * step).any() else step
    local = min(max(local, 0.85 * step), 1.15 * step)
    k = np.concatenate([[0], np.cumsum(np.maximum(1, np.round(d / local)))]).astype(int)

    inl = np.ones(len(u), bool)
    coef = np.array([0.0, local, 0.0, 0.0])
    for it in range(4):
        if inl.sum() < cfg.min_ticks:
            return None, f"only {inl.sum()} ticks on the scale"
        # straight line first, add the sin/cos terms once outliers are out
        coef = _scale_model(k[inl], u[inl], start, step, harmonic=it >= 1)
        new = np.abs(_model_resid(coef, k, u, start)) < cfg.tick_fit_tol_deg
        if (new == inl).all() and it >= 1:
            break
        inl = new
    u, k, size = u[inl], k[inl], size[inl]
    if len(u) < cfg.min_ticks:
        return None, f"only {len(u)} ticks after fit"
    b = float(coef[1])

    # which tick is 0 bar? real index = k + o, pick o using
    #  1. big/small pattern (whole bar ticks are bigger), gives o mod 2
    #  2. fewest real looking ticks pushed off the ends of the scale
    every = int(round(1.0 / cfg.tick_step_bar))       # ticks per bar
    # compare each tick to its neighbours instead of using one size threshold,
    # glare can make all the ticks in one area look smaller
    ls = np.log(size)
    votes = np.zeros(len(k))                            # +1 bigger, -1 smaller
    for i in range(len(k)):
        for j in (i - 1, i + 1):
            if 0 <= j < len(k) and abs(k[j] - k[i]) == 1:
                d = ls[i] - ls[j]
                if abs(d) > math.log(1.4):
                    votes[i] += np.sign(d)
    # uses all the ticks so it only depends on o mod 2
    big_at = int(round(cfg.big_tick_bar / cfg.tick_step_bar))   # where the big ticks we see sit

    def parity(o):
        major = ((k + o) % every) == big_at
        decided = votes != 0
        if decided.sum() < 4:
            if len(set(k % every)) == 1 and len(k) >= cfg.min_ticks:
                return float(major.all())               # only big ticks found
            return 0.0                                  # can't tell
        return float(np.mean((votes[decided] > 0) == major[decided]))
    kmin, kmax = int(k.min()), int(k.max())
    # weight ~1 for ticks on the fitted grid and ~0 for strays (like the
    # "CL 1.6" text past 10), so dropping strays costs almost nothing
    res_all = _model_resid(coef, k, u, start)
    rms0 = float(np.sqrt(np.mean(res_all ** 2)))
    wgt = np.exp(-(res_all / (2.0 * rms0 + 0.3)) ** 2)

    def score(o):                                       # lower is better
        kk = k + o
        inside = (kk >= 0) & (kk < n_total)
        if inside.sum() < 2:
            return (0.0, 99.0)
        return (-round(parity(o), 2), round(float(wgt[~inside].sum()), 1))
    offsets = range(-kmin - 3, n_total - kmax + 3)
    scores = {o: score(o) for o in offsets}
    ties = [o for o in offsets if scores[o] == min(scores.values())]
    if not ties:
        return None, "can't number the ticks"
    best_o = ties[0]
    if len(ties) > 1:
        # e.g. only the big ticks found (blurry frame) and the 0 or 10 tick missing:
        # numbering from either end fits, and they're a whole bar apart. the gauge
        # is mounted upright, so keep the one whose mid scale points up, if only one does
        def roll(o):
            mid = float(_model_pred(coef, (n_total - 1) / 2.0 - o, start))
            return ((start + mid - 270.0 + 180.0) % 360.0) - 180.0
        upright = [o for o in ties if abs(roll(o)) <= cfg.tie_max_roll_deg]
        if len(upright) != 1:
            return None, f"can't tell which tick is 0 ({len(ties)} numberings fit)"
        best_o = upright[0]
    kk = k + best_o
    inside = (kk >= 0) & (kk < n_total)
    if (~inside).sum() > 3:
        return None, f"tick span {kmax - kmin + 1} > {n_total}"
    # if the gap is a lot bigger than the real notch then the ends of the
    # scale are missing and we can't trust which tick is 0. when the big/small
    # pattern clearly fixed it (FESTO: 4 ticks per bar) up to a bar's worth
    # can be missing, the pattern rules out being a whole bar off
    ui = u[inside]
    gap_seen = 360.0 - (ui.max() - ui.min())
    gap_true = 360.0 - b * (n_total - 1)
    allow = 2.5
    if every >= 4 and (votes != 0).sum() >= 6 and parity(best_o) >= 0.85:
        allow = every - 0.5
    if gap_seen > gap_true + allow * b:
        return None, f"scale ends not visible (gap {gap_seen:.0f} vs {gap_true:.0f} deg)"
    u, k = u[inside], k[inside]
    rms = float(np.sqrt(np.mean(_model_resid(coef, k, u, start) ** 2)))

    # angle to bar lookup, goes a bit past both ends
    ks = np.linspace(-best_o - 4, n_total - 1 - best_o + 4, 1201)
    ang = _model_pred(coef, ks, start)
    a0 = float(_model_pred(coef, -best_o, start))
    af = float(_model_pred(coef, n_total - 1 - best_o, start))
    if np.any(np.diff(ang) <= 0):
        return None, "scale model not monotonic"
    fit = ScaleFit(ang_0=float((start + a0) % 360.0), ang_full=float((start + af) % 360.0),
                   deg_per_bar=float((af - a0) / cfg.full_scale_bar),
                   n_ticks=int(len(u)), rms_deg=rms,
                   tick_angles=(u + start) % 360.0,
                   table_rel=ang - a0, table_bar=(ks + best_o) * cfg.tick_step_bar)
    return fit, ""


def angle_to_bar(theta: float, fit: ScaleFit, cfg: GaugeConfig = GAUGE) -> float:
    """Needle angle (deg) to bar using the fitted scale lookup table."""
    raw = (theta - fit.ang_0) % 360.0
    sweep = (fit.ang_full - fit.ang_0) % 360.0
    if raw > sweep + (360.0 - sweep) / 2:       # on the stop pin, below 0
        raw -= 360.0
    return float(np.interp(raw, fit.table_rel, fit.table_bar))


# ---- needle ----
def _polar(dark, centre, r, n_t=720):
    """Unwrap the darkness map around centre (rows = angle, 0.5 deg each)."""
    n_r = int(r)
    pol = cv2.warpPolar(dark, (n_r, n_t), (float(centre[0]), float(centre[1])), r,
                        cv2.WARP_POLAR_LINEAR | cv2.INTER_LINEAR)
    # take out anything that's at every angle (hub, rings)
    return np.clip(pol - np.median(pol, axis=0, keepdims=True), 0, 1)


def _reach(pol, row, r0, gap):
    """How far out (fraction of r) the dark line at `row` goes, starting from r0."""
    n_t, n_r = pol.shape
    rows = (np.arange(-3, 4) + row) % n_t
    prof = pol[rows].max(axis=0)
    ref = float(np.median(prof[int(0.25 * n_r):int(0.45 * n_r)]))
    on = prof > max(0.12, 0.4 * ref)
    miss, last = 0, int(r0 * n_r)
    for i in range(int(r0 * n_r), n_r):
        if on[i]:
            miss, last = 0, i
        else:
            miss += 1
            if miss > gap:
                break
    return last / n_r


def _peak_span(v, pk, frac):
    """Indices (lo, hi) around the peak at pk where v stays above frac * peak."""
    lo = hi = pk
    while lo > 0 and v[lo - 1] > frac * v[pk]:
        lo -= 1
    while hi < len(v) - 1 and v[hi + 1] > frac * v[pk]:
        hi += 1
    return lo, hi


def _width(pol, row, r, lo_r=0.30, hi_r=0.50):
    """Median width (px) of an arm between lo_r and hi_r."""
    n_t, n_r = pol.shape
    rows = (np.arange(-16, 17) + row) % n_t
    sub = pol[rows]
    ws = []
    for col in range(int(lo_r * n_r), int(hi_r * n_r)):
        v = sub[:, col]
        pk = int(np.argmax(v))
        if v[pk] < 0.2:
            continue
        lo, hi = _peak_span(v, pk, 0.5)
        ws.append((hi - lo + 1) * math.radians(360.0 / n_t) * (col + 0.5) * r / n_r)
    return float(np.median(ws)) if ws else float("nan")


def needle_angle(dark: np.ndarray, c: float, r: float, cfg: GaugeConfig = GAUGE):
    """Needle angle (deg) about the dial centre (c, c) in the rectified image.

      1. axis = darkest line through the middle of the dial (pointer + tail)
      2. fit a line to each arm on its own. the needle sits a few mm off the
         dial so at an angle the pivot isn't exactly at the centre
      3. decide which arm is the pointer (thinner, or longer)
      4. fine angle from a polar unwrap about the pivot
      5. reading = where the pointer crosses the tick ring, i.e. the tip
         against the ticks like reading it by eye
    Returns theta, pointer reach, tail reach, spread, polar image, how the
    pointer was picked, width ratio.
    """
    n_t = 720
    pol0 = _polar(dark, (c, c), r, n_t)
    n_r = pol0.shape[1]
    i0, i1 = int(cfg.needle_inner[0] * n_r), int(cfg.needle_inner[1] * n_r)
    inner = pol0[:, i0:i1].mean(axis=1)
    inner = np.convolve(np.concatenate([inner[-2:], inner, inner[:2]]), np.ones(5) / 5, "valid")
    p1 = int(np.argmax(inner))
    ax = math.radians(p1 * 0.5)
    d0 = np.array([math.cos(ax), math.sin(ax)])

    ys, xs = np.nonzero(dark > 0.35)
    rel = np.stack([xs - c, ys - c], 1).astype(np.float64)
    along = rel @ d0
    perp = rel @ np.array([-d0[1], d0[0]])
    strip = np.abs(perp) < 0.12 * r
    gap = max(2, int(cfg.needle_gap * n_r))
    centre = np.array([c, c], np.float64)

    arms = []
    for sgn in (1.0, -1.0):
        sel = strip & (sgn * along > 0.12 * r) & (sgn * along < 0.90 * r)
        pivot, direc = centre.copy(), sgn * d0
        if sel.sum() > 15:
            vx, vy, x0, y0 = cv2.fitLine(np.stack([xs[sel], ys[sel]], 1).astype(np.float32),
                                         cv2.DIST_HUBER, 0, 0.01, 0.01).ravel()
            v = np.array([vx, vy], np.float64)
            if v @ direc < 0:
                v = -v
            q = np.array([x0, y0], np.float64)
            foot = q + ((centre - q) @ v) * v
            if np.hypot(*(foot - centre)) < cfg.needle_max_pivot_off * r:
                pivot, direc = foot, v
        pol = _polar(dark, pivot, r, n_t)
        row = int(round(math.degrees(math.atan2(direc[1], direc[0])) % 360.0 * 2)) % n_t
        # move to the darkest row nearby, the fit can be slightly off a thin pointer
        near = (np.arange(-4, 5) + row) % n_t
        mid = pol[near, int(0.3 * n_r):int(0.6 * n_r)].mean(axis=1)
        row = int(near[np.argmax(mid)])
        arms.append((_reach(pol, row, cfg.needle_inner[0], gap), row, pol, pivot,
                     _width(pol, row, r)))

    # pointer vs tail: the tail is a wide counterweight so the thinner arm is
    # the pointer. if they're about the same width use the one that reaches
    # further (that on its own fails when the tail lines up with the 10)
    wa, wb = arms[0][4], arms[1][4]
    ratio = max(wa, wb) / max(min(wa, wb), 1e-6) if np.isfinite(wa) and np.isfinite(wb) else 1.0
    if ratio >= cfg.needle_width_ratio:
        arms.sort(key=lambda t: t[4])
        decided = "width"
    else:
        arms.sort(key=lambda t: -t[0])
        decided = "reach" if arms[0][0] - arms[1][0] >= cfg.needle_min_margin else "none"
    (rp, prow, pol, pivot, _), (rt, _, _, _, _) = arms

    win = int(cfg.needle_window_deg * 2)
    rows = (np.arange(-win, win + 1) + prow) % n_t
    sub = pol[rows]
    angs = []
    for col in range(int(cfg.needle_fit_r[0] * n_r), int(min(cfg.needle_fit_r[1], rp - 0.05) * n_r)):
        v = sub[:, col]
        pk = int(np.argmax(v))
        if v[pk] < 0.15 or abs(pk - win) > win - 2:
            continue
        lo, hi = _peak_span(v, pk, 0.4)
        w = v[lo:hi + 1] ** 2                     # weighted centre of the needle's cross-section
        angs.append(prow - win + float(np.sum(np.arange(lo, hi + 1) * w) / w.sum()))
    if len(angs) >= 5:
        phi = float(np.median(angs)) * 0.5
        spread = float(np.std(angs)) * 0.5
    else:
        phi, spread = prow * 0.5, float("nan")

    # where the pointer line hits the tick ring
    u = np.array([math.cos(math.radians(phi)), math.sin(math.radians(phi))])
    w0 = pivot - centre
    bq = float(w0 @ u)
    rho = -bq + math.sqrt(max(bq * bq - (w0 @ w0 - (0.95 * r) ** 2), 0.0))
    tip = w0 + rho * u
    theta = math.degrees(math.atan2(tip[1], tip[0])) % 360.0
    return theta, rp, rt, spread, pol, decided, ratio


# ---- reader ----
class GaugeReader:
    """Reads the gauge one frame at a time.

    Tries each dial model's settings (Bourdon, FESTO) on the box. The tick
    spacing check means each one only reads its own dial. The model that read
    last time goes first and the others are skipped if it reads again, which
    halves the time. If two models both read and don't agree the frame is
    invalid. Which model read last is the only thing kept between frames.
    """

    def __init__(self, cfg: GaugeConfig | None = None, models=GAUGE_MODELS):
        self.models = (cfg,) if cfg is not None else tuple(models)
        self.cfg = self.models[0]
        self.last_model = None                 # name of the model that read last time

    def read(self, frame: np.ndarray, bbox=None, normalised: bool | None = None,
             debug: bool = False) -> GaugeReading:
        """Read the gauge inside bbox (whole frame if None). debug=True keeps the
        intermediate images in reading.debug for the figures."""
        t0 = time.perf_counter()
        order = sorted(self.models, key=lambda c: c.name != self.last_model)
        res = []
        for cfg in order:
            rd = self._read(frame, bbox, normalised, debug, cfg)
            rd.model = cfg.name
            res.append(rd)
            if rd.valid and cfg.name == self.last_model:
                break                          # same gauge as last time, done
        good = [rd for rd in res if rd.valid]
        if len(good) == 1:
            out = good[0]
            self.last_model = out.model
        elif good:
            bars = [rd.bar for rd in good]
            out = max(good, key=lambda rd: rd.confidence)
            if max(bars) - min(bars) > 0.2:
                out = GaugeReading(False, reason="models disagree (" + ", ".join(
                    f"{rd.model} {rd.bar:.2f}" for rd in good) + ")", n_ticks=out.n_ticks,
                    rect_to_frame=out.rect_to_frame, debug=out.debug)
        else:
            # nothing read it, report the model that got furthest
            out = max(res, key=lambda rd: rd.n_ticks)
            if len(res) > 1:
                out.reason = f"{out.model}: {out.reason}"
        out.ms = (time.perf_counter() - t0) * 1000.0
        return out

    def _read(self, frame, bbox, normalised, debug, cfg) -> GaugeReading:
        """Steps 1-7 from the top of the file with one model's settings."""
        work, f2w = crop_gauge(frame, bbox, normalised, cfg)
        if work is None:
            return GaugeReading(False, reason="empty crop")
        gray = ink_gray(work, cfg)
        # first pass: look for ticks around a guessed centre with a wide band.
        # try the middle of the crop first since the YOLO box is centred on the
        # gauge, only use hough circles if that doesn't find many (box off centre)
        h, w = gray.shape[:2]
        dark1 = darkness(gray, 0.4 * min(h, w), cfg)

        def ring_ticks(cx, cy, r):
            t, _ = find_ticks(dark1, cx, cy, r, 0.40, 1.10, cfg)
            if len(t) >= 6:          # keep ticks whose outer ends are at about the same radius
                ro = np.hypot(t[:, 1] - cx, t[:, 2] - cy)
                t = t[np.abs(ro / np.median(ro) - 1) < 0.15]
            return t

        cx, cy, r = w / 2.0, h / 2.0, 0.40 * min(h, w)
        t1 = ring_ticks(cx, cy, r)
        if len(t1) < 14:
            for c in hough_dials(gray, cfg):
                t = ring_ticks(*c)
                if len(t) > len(t1):
                    (cx, cy, r), t1 = c, t
                if len(t1) >= 14:
                    break
        if len(t1) < 4:
            return GaugeReading(False, reason="no tick ring",
                                debug={"work": work} if debug else {})
        e = ring_model(t1[:, 1:3])

        # rectify: warp the tick ellipse to a circle of radius R and find the
        # ticks in a wide band. map them back, refit the ellipse, and warp
        # again with a tight band
        R = float(cfg.rect_radius)
        S = int(2.3 * R)
        C = S / 2.0
        for loose in (2.0, 1.0):
            (ex, ey), (ew, eh), _ = e
            ratio = min(ew, eh) / max(ew, eh)
            if ratio < cfg.min_ellipse_ratio:
                return GaugeReading(False, reason=f"too oblique ({ratio:.2f})")
            A = ellipse_to_circle(e, C, R)
            rect = cv2.warpAffine(gray, A, (S, S), flags=cv2.INTER_LINEAR,
                                  borderMode=cv2.BORDER_REPLICATE)
            dark = darkness(rect, R, cfg)
            ticks, tick_bin = find_ticks(dark, C, C, R, cfg.tick_r_lo - 0.1 * (loose - 1),
                                         cfg.tick_r_hi + 0.1 * (loose - 1), cfg)
            if len(ticks):
                ro = np.hypot(ticks[:, 1] - C, ticks[:, 2] - C) / R
                ticks = ticks[np.abs(ro - 1.0) < loose * cfg.tick_outer_tol]
            if loose == 1.0 or len(ticks) < 6:
                break
            Ainv = cv2.invertAffineTransform(A)
            e = ring_model(ticks[:, 1:3] @ Ainv[:, :2].T + Ainv[:, 2])

        # the tick ring has to be inside the crop. a box that's slipped off the
        # gauge (tracking after the camera moved) cuts off part of the pointer,
        # and then the tail can win and the reading comes out ~half a dial wrong
        (ex, ey), (ew, eh), _ = e
        rr = max(ew, eh) / 2
        if ex - rr < 0 or ey - rr < 0 or ex + rr > w or ey + rr > h:
            return GaugeReading(False, reason="dial cut off by the box")
        # too few pixels per tick and the 0 tick gets picked wrong (reads come
        # out 0.5 bar off), so reject small dials instead of guessing
        ring_px = rr / f2w[0, 0]
        if ring_px < cfg.min_ring_px:
            return GaugeReading(False, reason=f"dial too small ({ring_px:.0f} px)", n_ticks=len(ticks))

        # for drawing
        w2r = np.vstack([A, [0, 0, 1]])
        f2w3 = np.vstack([f2w, [0, 0, 1]])
        rect_to_frame = np.linalg.inv(w2r @ f2w3)[:2]
        fit, why = fit_scale(ticks, cfg)

        dark_n = dark
        if cfg.ignore_colour and work.ndim == 3:
            # needle with the blue taken out but the mask not grown: growing it cuts
            # gaps in the pointer where it crosses the blue scale, and leaving the blue
            # in lets the tail run on into the psi print. either way the tail can win
            plain = cv2.warpAffine(ink_gray(work, replace(cfg, colour_grow=1)), A, (S, S),
                                   flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
            dark_n = darkness(plain, R, cfg)
        theta, reach, _, spread, pol, decided, wratio = needle_angle(
            dark_n, C, R, cfg)

        dbg = {}
        if debug:
            dbg = dict(work=work, rect=rect, dark=dark, tick_bin=tick_bin,
                       ticks=ticks, polar=pol, needle_spread=spread, needle_decided=decided,
                       needle_width_ratio=wratio, ellipse=e,
                       rough=(cx, cy, r), C=C, R=R)

        base = dict(n_ticks=len(ticks), needle_deg=theta, rect_to_frame=rect_to_frame, debug=dbg)
        if fit is None:
            return GaugeReading(False, reason=f"scale: {why}", **base)
        base.update(scale=fit, tick_rms_deg=fit.rms_deg, n_ticks=fit.n_ticks)
        sweep = fit.deg_per_bar * cfg.full_scale_bar
        mid = fit.ang_0 + sweep / 2                     # direction of mid-scale
        roll = ((mid - 270.0 + 180.0) % 360.0) - 180.0
        base["debug"]["roll"] = roll
        if abs(roll) > cfg.max_roll_deg:
            return GaugeReading(False, reason=f"scale rolled {roll:.0f} deg", **base)
        if fit.rms_deg > cfg.max_tick_rms_deg:
            return GaugeReading(False, reason=f"tick rms {fit.rms_deg:.1f} deg", **base)
        if reach < cfg.needle_min_reach:
            return GaugeReading(False, reason=f"pointer too short ({reach:.2f} r)", **base)
        if decided == "none":
            return GaugeReading(False, reason="needle ambiguous (can't tell pointer from tail)", **base)
        if not (spread <= cfg.needle_max_spread_deg):
            return GaugeReading(False, reason=f"needle not straight ({spread:.1f} deg)", **base)

        bar = angle_to_bar(theta, fit, cfg)
        if bar < cfg.clamp_low_bar or bar > cfg.full_scale_bar + 0.5:
            return GaugeReading(False, bar=bar, reason=f"off scale ({bar:.2f})", **base)
        bar = min(max(bar, 0.0), cfg.full_scale_bar)

        # rough confidence from ticks, fit, needle and view angle
        conf = (min(1.0, fit.n_ticks / 15.0)
                * max(0.0, 1.0 - fit.rms_deg / (2 * cfg.max_tick_rms_deg))
                * (1.0 if decided == "width" else 0.7)
                * min(1.0, ratio / 0.8))
        return GaugeReading(True, bar=float(bar), confidence=float(conf), **base)


# ---- filtering + drill trigger (REQ-F-09) ----
@dataclass
class FilteredGauge:
    """GaugeFilter output for one frame."""
    bar: float | None          # median of recent valid readings
    n: int                     # readings in the window
    below: bool                # stays True once triggered
    below_count: int

    def web(self) -> dict | None:
        """JSON body for POST /api/detections (format from Tichaona's PSD).
        None until the filter has enough readings."""
        if self.bar is None:
            return None
        return {"target": "gauge", "value": round(float(self.bar), 2), "unit": "bar"}


class GaugeFilter:
    """Median of recent readings plus the under-2-bar check for the drill.

    `below` only goes True after `confirm` filtered values in a row are under
    the threshold, so one bad frame can't start the drill.
    """

    def __init__(self, cfg: GaugeFilterConfig = GAUGE_FILTER):
        self.cfg = cfg
        self.buf: deque[tuple[float, float]] = deque(maxlen=cfg.window)
        self.below_count = 0
        self.latched = False

    def reset(self):
        """Empty the window and clear the drill latch."""
        self.buf.clear()
        self.below_count = 0
        self.latched = False

    def update(self, reading: GaugeReading, t: float | None = None) -> FilteredGauge:
        """Add this frame's reading (invalid ones are just skipped) and return the
        filtered value."""
        t = time.monotonic() if t is None else t
        while self.buf and t - self.buf[0][0] > self.cfg.max_age_s:
            self.buf.popleft()
        if reading.valid and reading.bar is not None:
            self.buf.append((t, reading.bar))
        if len(self.buf) < self.cfg.min_samples:
            self.below_count = 0
            return FilteredGauge(None, len(self.buf), self.latched, 0)
        med = float(np.median([b for _, b in self.buf]))
        if reading.valid:
            self.below_count = self.below_count + 1 if med < self.cfg.threshold_bar else 0
        if self.below_count >= self.cfg.confirm:
            self.latched = True
        return FilteredGauge(med, len(self.buf), self.latched, self.below_count)


# ---- bbox helpers (stand in for Griffin's YOLO box when there isn't one) ----
def bbox_from_reading(rd: GaugeReading, grow: float = 1.35):
    """Pixel box around the dial from a previous reading, for tracking between frames."""
    if rd.rect_to_frame is None:
        return None
    M = rd.rect_to_frame
    C = int(2.3 * GAUGE.rect_radius) / 2.0
    cx, cy = M[:, :2] @ np.array([C, C]) + M[:, 2]
    r = GAUGE.rect_radius * float(np.sqrt(abs(np.linalg.det(M[:, :2])))) * grow
    return (cx - r, cy - r, cx + r, cy + r)


def locate_gauge(frame: np.ndarray, reader: "GaugeReader | None" = None, long_side: int = 640):
    """Find the gauge anywhere in the frame. Returns a pixel box or None.

    Hough circles on a small copy, try reading each one and keep the one with
    the most ticks. Only used for testing videos without YOLO.
    """
    reader = reader or GaugeReader()
    h, w = frame.shape[:2]
    s = min(1.0, long_side / float(max(h, w)))
    small = cv2.resize(frame, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    g = cv2.GaussianBlur(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), (5, 5), 1.5)
    side = min(g.shape)
    # HOUGH_GRADIENT_ALT so straight edges (monitor bezel etc) don't win.
    # start strict and loosen until something reads as a gauge
    best, best_score, tried = None, 0.0, []
    for p2 in (0.85, 0.75, 0.6, 0.45):
        circles = cv2.HoughCircles(g, cv2.HOUGH_GRADIENT_ALT, dp=1.5, minDist=side * 0.05,
                                   param1=150, param2=p2,
                                   minRadius=int(0.03 * side), maxRadius=int(0.40 * side))
        if circles is None:
            continue
        for x, y, r in circles[0][:12]:
            x, y, r = x / s, y / s, r / s
            if any(abs(x - tx) < 0.2 * r and abs(y - ty) < 0.2 * r and abs(r - tr) < 0.2 * r
                   for tx, ty, tr in tried):
                continue
            tried.append((x, y, r))
            bb = (x - 1.25 * r, y - 1.25 * r, x + 1.25 * r, y + 1.25 * r)
            rd = reader.read(frame, bb)
            score = (rd.n_ticks + 10 * rd.confidence) if rd.valid else 0.0
            if score > best_score:
                best, best_score = bbox_from_reading(rd) or bb, score
        if best is not None:
            break
    return best


# ---- quick test on its own: python -m taip.gauge SOURCE [--show] ----
def _main():
    """Read the gauge from the OAK-D or a video/image and print each reading.
    Uses Griffin's box if a blob is given, otherwise finds the dial itself."""
    import argparse

    from .camera import open_source
    from .detections import best
    from .overlay import draw_gauge

    ap = argparse.ArgumentParser(description="gauge reader test")
    ap.add_argument("source", help="oak, or a video/image path")
    ap.add_argument("--blob", help="Griffin's .blob (oak only), gauge box comes from YOLO")
    ap.add_argument("--nn-config", help="the .json that came with the blob")
    ap.add_argument("--bbox", help="fixed pixel box x0,y0,x1,y1 instead of searching")
    ap.add_argument("--show", action="store_true")
    args = ap.parse_args()

    reader, filt = GaugeReader(), GaugeFilter()
    fixed = tuple(float(v) for v in args.bbox.split(",")) if args.bbox else None
    track, t_good = None, float("-inf")
    n = n_valid = 0
    t_start = time.monotonic()
    for frame, dets, fps in open_source(args.source, args.blob, args.nn_config, repeat_image=10):
        t = time.monotonic() - t_start
        g = best(dets, "gauge")
        bbox = fixed or (g.bbox if g is not None else None) or track
        if bbox is None:
            bbox = locate_gauge(frame, reader)
        rd = reader.read(frame, bbox) if bbox is not None else GaugeReading(False, reason="no gauge found")
        f = filt.update(rd, t)
        # track the dial between frames like the processor does
        if rd.valid:
            track, t_good = bbox_from_reading(rd), t
        elif t - t_good > 0.5:
            track = None
        n += 1
        n_valid += rd.valid
        txt = f"{rd.bar:.2f} bar" if rd.valid else f"invalid ({rd.reason})"
        print(f"{t:6.2f}s  {txt:40s} filtered {f.bar}  below 2 bar {f.below}  {rd.ms:.0f} ms")
        if args.show:
            vis = draw_gauge(frame.copy(), rd, f, bbox_to_px(bbox, frame.shape) if bbox else None)
            cv2.imshow("gauge test", vis)
            if cv2.waitKey(1) & 0xFF == ord("q"):
                break
    if n:
        print(f"{n} frames, {n_valid} valid ({100 * n_valid / n:.0f}%)")


if __name__ == "__main__":
    _main()
