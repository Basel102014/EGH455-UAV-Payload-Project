from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class GaugeConfig:
    # defaults are for the Bourdon gauge, GAUGE_FESTO overrides some
    name: str = "bourdon"
    full_scale_bar: float = 10.0
    tick_step_bar: float = 0.5
    sweep_deg: float = 270.0         # 0 to 10 bar arc
    # expected tick spacing, 2 = only the big ticks found
    spacing_mults: tuple = (1, 2)
    spacing_tol: float = 0.25
    ignore_colour: bool = False      # treat coloured print as background
    colour_chroma: int = 40          # max - min channel above this counts as coloured
    colour_blue: int = 12            # blue above the face colour counts as coloured, 0 = off
    colour_grow: int = 3             # px to grow the coloured mask
    cut_arcs: bool = False           # cut printed arcs out of the tick mask
    # offset of the longest visible ticks past each whole bar
    big_tick_bar: float = 0.0
    arc_min_deg: float = 8.0         # dark runs longer than this around the dial are arcs, not ticks

    # crop
    crop_pad: float = 0.10           # extra margin around the YOLO box
    work_size: int = 480             # crop gets resized to this
    rect_radius: int = 200           # tick ring radius after rectifying

    # hough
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

    # checks
    max_roll_deg: float = 15.0       # max roll from upright
    tie_max_roll_deg: float = 12.0   # max roll when two tick numberings fit equally well
    min_ellipse_ratio: float = 0.45  # any flatter and the view is too oblique
    min_ring_px: float = 54.0        # min tick ring radius in px
    clamp_low_bar: float = -0.3      # below this reject, between this and 0 clamp to 0


@dataclass(frozen=True)
class GaugeFilterConfig:
    window: int = 9                  # median over this many valid readings
    min_samples: int = 5
    max_age_s: float = 3.0
    threshold_bar: float = 2.0       # REQ-F-09
    confirm: int = 5                 # need this many in a row under 2 bar to trigger


@dataclass(frozen=True)
class CameraConfig:
    intrinsics_json: str = "data/oakd_intrinsics.json"   # relative to the package folder
    hfov_deg: float = 69.0           # OAK-D Lite RGB
    isp_size: tuple = (1920, 1080)


@dataclass(frozen=True)
class ArucoConfig:
    dictionaries: tuple = ("DICT_5X5_100", "DICT_4X4_50")
    marker_size_m: float = 0.200     # black square only, not the white border

    # detection
    detect_long_side: int = 960      # detect on a half size copy, refine corners on full res
    net_filter_px: tuple = (3, 5)    # close+open kernel sizes to remove the netting
    error_correction_rate: float = 0.6   # opencv default
    min_perimeter_rate: float = 0.05
    min_marker_distance_rate: float = 0.02
    min_side_px: float = 16.0
    border_margin_px: int = 4            # reject markers touching the image edge
    max_side_ratio: float = 4.0          # too oblique past this

    # corner refinement (line fit along each side)
    edge_t: tuple = (0.12, 0.88)     # part of each side that gets sampled, ends skipped
    edge_search_cells: float = 0.45  # search width either side of the edge, in bit cells
    edge_iters: int = 2
    edge_max_rms_px: float = 0.5
    edge_min_inliers: float = 0.4

    # pose
    max_reproj_px: float = 1.0
    min_range_m: float = 0.3
    max_range_m: float = 6.0
    # camera_frame = -tvec, UAV relative to the marker in camera axes
    # marker_frame = -R^T t, the same in marker axes
    web_frame: str = "camera_frame"


@dataclass(frozen=True)
class ArucoFilterConfig:
    window: int = 5
    confirm: int = 3                 # seen in 3 of the last 5 frames before we report it
    max_age_s: float = 1.0
    pose_median: int = 5


@dataclass(frozen=True)
class MarkerSwitchConfig:
    # detected/lost switch per marker ID
    hold_s: float = 1.5              # time without a confirm before a marker is lost
    update_s: float | None = 1.0     # seconds between position updates, None = off


@dataclass(frozen=True)
class ValveSwitchConfig:
    # detected/lost switch per valve
    window: int = 5
    confirm: int = 3                 # a valve in 3 of the last 5 frames before it's reported
    hold_s: float = 1.5              # lost after this long without a confirm
    match_dist: float = 0.2          # max box centre move between frames (normalised)
    same_valve_iou: float = 0.5      # open + closed boxes overlapping this much are one valve


@dataclass(frozen=True)
class GaugeReportConfig:
    # only send the gauge value when it changes enough
    min_interval_s: float = 1.0
    min_change_bar: float = 0.05


@dataclass(frozen=True)
class RouterConfig:
    web_url: str | None = None           # None = don't POST
    detections_path: str = "/api/detections"
    frame_path: str = "/api/frame"
    frame_hz: float = 3.0                # overlay frames to the web
    frame_width: int = 960               # resize before jpeg
    jpeg_quality: int = 70
    lcd_path: str | None = "/dev/shm/taip_latest.jpg"   # LCD image, linux only
    lcd_hz: float = 5.0
    timeout_s: float = 1.0
    queue_size: int = 64                 # drop the oldest if the web can't keep up


GAUGE = GaugeConfig()
# FESTO regulator gauge
GAUGE_FESTO = GaugeConfig(name="festo", tick_step_bar=0.25, spacing_mults=(1,),
                          ignore_colour=True, cut_arcs=True, big_tick_bar=0.5,
                          min_ring_px=80.0)
GAUGE_MODELS = (GAUGE, GAUGE_FESTO)
GAUGE_FILTER = GaugeFilterConfig()
CAMERA = CameraConfig()
ARUCO = ArucoConfig()
ARUCO_FILTER = ArucoFilterConfig()
MARKER_SWITCH = MarkerSwitchConfig()
GAUGE_REPORT = GaugeReportConfig()
VALVE_SWITCH = ValveSwitchConfig()
ROUTER = RouterConfig()
