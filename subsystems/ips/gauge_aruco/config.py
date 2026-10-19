"""All the TAIP settings in one place (gauge, ArUco, camera, messages, router).

Gauge sizes are fractions of the dial radius so they don't depend on how big
the gauge is in the image. Everything is frozen, use dataclasses.replace() to
change a value for a test.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class GaugeConfig:
    # 0-10 bar dial, big tick every bar. defaults are the Bourdon EN 837-1
    # (small ticks every 0.5 bar). FESTO below changes what's different
    name: str = "bourdon"
    full_scale_bar: float = 10.0
    tick_step_bar: float = 0.5       # 21 ticks
    sweep_deg: float = 270.0         # 0 to 10 bar arc, used to work out which tick is 0
    # usual gap between found ticks, in ticks. 2 = only the big ones found (blurry
    # frame). also stops one model's settings reading the other model's dial
    spacing_mults: tuple = (1, 2)
    spacing_tol: float = 0.25
    ignore_colour: bool = False      # treat coloured print as background
    colour_chroma: int = 40          # max - min channel above this counts as coloured
    colour_blue: int = 12            # blue - max(green, red) above the face's cast counts as coloured too
                                     # (thin blue print on a small dial blurs under colour_chroma). 0 = off
    colour_grow: int = 3             # px, grow the coloured mask a little so its edges go too
    cut_arcs: bool = False           # cut printed arcs out of the tick mask
    # where the longest ticks we find sit, in bar past each whole bar. FESTO's
    # whole bar ticks have square heads that fail the tick shape test, so the
    # longest ones we see are the half bar ticks
    big_tick_bar: float = 0.0
    arc_min_deg: float = 8.0         # dark runs longer than this around the dial are arcs, not ticks

    # crop
    crop_pad: float = 0.10           # extra margin around the YOLO box
    work_size: int = 480             # crop gets resized to this
    rect_radius: int = 200           # tick ring radius after rectifying

    # hough (first pass only)
    hough_r_lo: float = 0.20         # x work_size
    hough_r_hi: float = 0.50
    hough_param2: int = 30

    # darkness map
    bg_kernel: float = 0.15          # closing kernel, big enough to wipe out ticks and needle

    # ticks
    tick_area_lo: float = 0.00004    # x r^2
    tick_area_hi: float = 0.012
    tick_thr_scale: float = 0.6      # x otsu threshold
    tick_elong: float = 1.8          # min length/width
    tick_align_deg: float = 25.0     # max angle off radial
    tick_r_lo: float = 0.70          # centroid radius band on the rectified pass
    tick_r_hi: float = 1.02
    tick_outer_tol: float = 0.07     # outer end has to land on the ring
    tick_fit_tol_deg: float = 3.0    # drop ticks with a bigger residual than this
    min_ticks: int = 8
    max_tick_rms_deg: float = 2.0

    # needle
    needle_inner: tuple = (0.18, 0.50)   # radii used to find the axis
    needle_tail_r: float = 0.50
    needle_fit_r: tuple = (0.25, 0.80)   # radii used for the fine angle fit
    needle_window_deg: float = 6.0
    needle_gap: float = 0.04             # allowed gap in the pointer
    needle_min_reach: float = 0.70
    needle_min_margin: float = 0.08      # pointer has to be this much longer than the tail
    needle_width_ratio: float = 1.35     # tail this much wider -> thinner arm is the pointer
    needle_max_pivot_off: float = 0.20
    needle_max_spread_deg: float = 2.5   # needle has to be straight

    # sanity checks before a reading is accepted
    max_roll_deg: float = 15.0       # gauge is upright on the monitor, so mid scale points ~up.
                                     # a whole bar numbering mistake shows up as ~27 deg of roll, so
                                     # this catches it. was 40, every wrong webcam read was 24-32 deg
    tie_max_roll_deg: float = 12.0   # two tick numberings fit equally well (only big ticks seen and
                                     # an end tick missing): take the one this close to upright.
                                     # they're 1 bar (~27 deg) apart, so keep this under half that
    min_ellipse_ratio: float = 0.45  # any flatter and the view is too oblique
    min_ring_px: float = 54.0        # tick ring radius in the frame, px. smaller dials get rejected:
                                     # at 45-51 px about 1 in 3 Bourdon reads came out 0.5 bar off
    clamp_low_bar: float = -0.3      # below this reject, between this and 0 clamp to 0


@dataclass(frozen=True)
class GaugeFilterConfig:
    """Median filter and the under 2 bar drill flag (gauge.GaugeFilter)."""
    window: int = 9                  # median over this many valid readings
    min_samples: int = 5
    max_age_s: float = 3.0
    threshold_bar: float = 2.0       # REQ-F-09
    confirm: int = 5                 # need this many in a row under 2 bar to trigger


@dataclass(frozen=True)
class CameraConfig:
    # factory intrinsics from tools/intrinsics.py. if the file isn't there yet
    # we fall back to a pinhole model from the HFOV
    intrinsics_json: str = "data/oakd_intrinsics.json"   # relative to the folder holding taip/
    hfov_deg: float = 69.0           # OAK-D Lite RGB
    isp_size: tuple = (1920, 1080)


@dataclass(frozen=True)
class ArucoConfig:
    # FAQ says 5x5_100 but the marker pdf on Canvas is 4x4 (id 0), so accept
    # both until we know which one is on the wall. first one wins a tie
    dictionaries: tuple = ("DICT_5X5_100", "DICT_4X4_50")
    marker_size_m: float = 0.200     # black square only, not the white border

    # detection
    detect_long_side: int = 960      # detect on a half size copy, refine corners on full res
    net_filter_px: tuple = (3, 5)    # close+open to get rid of the netting, one pass per size.
                                     # 5 copes with thicker strands but loses markers past ~3.5 m
    error_correction_rate: float = 0.6   # opencv default, 0.3 lost markers behind the net
    min_perimeter_rate: float = 0.05     # 0.02 made every net diamond a candidate (very slow)
    min_marker_distance_rate: float = 0.02   # default 0.125 threw the marker away in favour of
                                             # the paper edge around it
    min_side_px: float = 16.0
    border_margin_px: int = 4            # reject markers touching the image edge
    max_side_ratio: float = 4.0          # too oblique past this

    # corner refinement (line fit along each side)
    edge_t: tuple = (0.12, 0.88)     # part of each side that gets sampled, ends skipped
    edge_search_cells: float = 0.45  # search width either side of the edge, in bit cells
    edge_iters: int = 2
    edge_max_rms_px: float = 0.5     # good fits come out under 0.3
    edge_min_inliers: float = 0.4

    # pose
    max_reproj_px: float = 1.0
    min_range_m: float = 0.3
    max_range_m: float = 6.0
    # what x, y, z we send to the web:
    #   camera_frame = -tvec, UAV relative to the marker in camera axes (x right, y down, z fwd)
    #   marker_frame = -R^T t, same thing in wall axes (x along wall, y up, z out of wall)
    # camera_frame is the A1 design's definition and what we send. marker_frame
    # jumps around a lot when the marker is small and face on. both get logged
    web_frame: str = "camera_frame"


@dataclass(frozen=True)
class ArucoFilterConfig:
    """N-of-M confirm and median position (aruco.MarkerFilter)."""
    window: int = 5
    confirm: int = 3                 # seen in 3 of the last 5 frames before we report it
    max_age_s: float = 1.0
    pose_median: int = 5


@dataclass(frozen=True)
class MarkerSwitchConfig:
    # detected/lost switch per marker ID, so the web gets one message each way
    # instead of one per frame. rises when MarkerFilter confirms (3 of 5)
    hold_s: float = 1.5              # lost only after this long without a confirm, so the
                                     # net or the edge of range can't make it flicker
    update_s: float | None = 1.0     # quiet x, y, z update while detected (HLO-M-3 logs the
                                     # coordinates, web needs them within 4 s). None = off


@dataclass(frozen=True)
class ValveSwitchConfig:
    # same idea as the marker switch, for Griffin's valve-open / valve-closed boxes
    window: int = 5
    confirm: int = 3                 # a valve in 3 of the last 5 frames before it's reported
    hold_s: float = 1.5              # lost after this long without a confirm
    match_dist: float = 0.2          # box centre can move this far (normalised) between
                                     # detector frames and still be the same valve
    same_valve_iou: float = 0.5      # open + closed boxes overlapping this much are one valve


@dataclass(frozen=True)
class GaugeReportConfig:
    # the filtered value changes a little every frame, so only send it when it
    # has moved. drill_ok flipping is always sent
    min_interval_s: float = 1.0
    min_change_bar: float = 0.05


@dataclass(frozen=True)
class RouterConfig:
    """Where router.Router sends things and how often."""
    web_url: str | None = None           # e.g. "http://localhost:5000", None = don't POST
    detections_path: str = "/api/detections"
    frame_path: str = "/api/frame"
    frame_hz: float = 3.0                # overlay frames to the web (2-5 fps in the plan)
    frame_width: int = 960               # resize before jpeg so a POST stays ~100 kB
    jpeg_quality: int = 70
    lcd_path: str | None = "/dev/shm/taip_latest.jpg"   # Bailey's LCD reads this. linux only
    lcd_hz: float = 5.0
    timeout_s: float = 1.0
    queue_size: int = 64                 # drop the oldest if the web can't keep up


GAUGE = GaugeConfig()
# FESTO regulator gauge: small ticks every 0.25 bar, joined onto a black arc, and
# a blue psi scale printed inside the bar scale
GAUGE_FESTO = GaugeConfig(name="festo", tick_step_bar=0.25, spacing_mults=(1,),
                          ignore_colour=True, cut_arcs=True, big_tick_bar=0.5,
                          min_ring_px=80.0)    # the 0.25 bar ticks blur together below this
GAUGE_MODELS = (GAUGE, GAUGE_FESTO)
GAUGE_FILTER = GaugeFilterConfig()
CAMERA = CameraConfig()
ARUCO = ArucoConfig()
ARUCO_FILTER = ArucoFilterConfig()
MARKER_SWITCH = MarkerSwitchConfig()
GAUGE_REPORT = GaugeReportConfig()
VALVE_SWITCH = ValveSwitchConfig()
ROUTER = RouterConfig()
