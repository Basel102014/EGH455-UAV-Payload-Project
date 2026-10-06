"""
Person B's part of TAIP: gauge reading and ArUco pose. Replace the bodies; keep the names.

The IPS thread calls:
    setup(camera_info)                 once, before the first frame
    process_frame(frame, message)      every frame; keep it fast (< ~20 ms at 15 FPS)

The returned dict becomes message["analysis"], which WVIS reads via taip.latest().
Special keys:
    "gauge"         {"value": float, "units": "bar"} or None. Published to taip.gauge_reading()
                    for the drill subsystem (REQ-F-09: drill when the gauge drops below 2 bar).
    "overlay_text"  list of short strings drawn on the WVIS feed.
"""

CAMERA = None


def setup(camera_info):
    """camera_info: dict, or None in mock mode or if calibration couldn't be read.
        camera_matrix  3x3 numpy array for the full letterboxed frame passed to process_frame
        dist_coeffs    numpy array of distortion coefficients
        frame_size     (width, height) of that frame
        letterbox_top  height in px of the padding bar above the picture
    """
    global CAMERA
    CAMERA = camera_info


def process_frame(frame, message):
    """frame: BGR uint8 numpy array (the letterboxed network frame the boxes refer to).
    message: {"timestamp", "frame_seq", "fps", "detections": [{label, confidence, bbox, valve_state}]}
    """
    gauge = None   # e.g. {"value": 2.4, "units": "bar"} once implemented
    aruco = None   # e.g. {"id": 7, "x": 0.12, "y": -0.30, "z": 1.85}  (metres, camera frame)

    overlay = []
    if gauge:
        overlay.append(f"Gauge: {gauge['value']:.2f} {gauge['units']}")
    if aruco:
        overlay.append(f"ArUco {aruco['id']}: x={aruco['x']:.2f} y={aruco['y']:.2f} z={aruco['z']:.2f} m")
    return {"gauge": gauge, "aruco": aruco, "overlay_text": overlay}
