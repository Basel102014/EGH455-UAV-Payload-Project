"""
Project-wide settings. Each subsystem adds its own section below.
"""
import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


# --------------------------------------------------------------------------- TAIP / IPS
@dataclass
class TaipConfig:
    # Model: the RVC2 NN Archive from ModelConverter (blob + decoding metadata)
    archive: Path = ROOT / "models" / "best.rvc2_legacy.rvc2.tar.xz"
    conf: float = 0.4                 # detection confidence threshold
    camera_fps: float = 15            # FPS requested from the OAK-D Lite
    # Aspect ratio of the camera picture inside the letterboxed 640x640 network frame.
    # 16:9 -> 140 px bars top and bottom. Check a real frame and adjust if needed.
    content_aspect: float = 16 / 9

    # Outputs
    web_fps: float = 10               # max rate the annotated JPEG for WVIS is refreshed
    jpeg_quality: int = 80
    lcd_fps: float = 5                # max rate the 160x80 LCD image is refreshed

    # Sighting events: a class is confirmed when seen in confirm_frames of the last
    # confirm_window frames, and re-reported at most once per event_cooldown_s.
    confirm_frames: int = 3
    confirm_window: int = 5
    event_cooldown_s: float = 5.0

    log_dir: Path = ROOT / "logs" / "ips"
    retry_s: float = 3.0              # wait before reconnecting if the camera drops out

    # Mock mode: fake camera + detections, for developing other subsystems without hardware.
    # Enable with `python main.py --mock` or the environment variable TAIP_MOCK=1.
    mock: bool = os.environ.get("TAIP_MOCK") == "1"
    mock_image: str | None = None     # optional photo to use as the mock camera picture


TAIP = TaipConfig()
