"""Camera intrinsics.

On the Pi these are the OAK-D factory values (tools/intrinsics.py). Otherwise
a pinhole model from the HFOV is used. K depends on resolution so always get
it for the size of the frame you're processing.
"""
from __future__ import annotations

import json
import logging
import math
import os
from dataclasses import dataclass

import numpy as np

from .config import CAMERA, CameraConfig

log = logging.getLogger(__name__)

# folder that holds the taip package. relative paths in the config are taken
# from here, so it doesn't matter where main.py is started from
PACKAGE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@dataclass(frozen=True)
class Intrinsics:
    """Pinhole camera model (K + distortion) for one image size."""
    fx: float
    fy: float
    cx: float
    cy: float
    width: int
    height: int
    dist: tuple = (0.0, 0.0, 0.0, 0.0, 0.0)
    source: str = "approx"           # oakd-factory / approx / checkerboard / synthetic

    @property
    def K(self) -> np.ndarray:
        """3x3 camera matrix for OpenCV."""
        return np.array([[self.fx, 0, self.cx], [0, self.fy, self.cy], [0, 0, 1]], np.float64)

    @property
    def D(self) -> np.ndarray:
        """Distortion coefficients for OpenCV."""
        return np.asarray(self.dist, np.float64).reshape(-1, 1)

    def for_size(self, width: int, height: int) -> "Intrinsics":
        """Scale to another resolution. Only works if the aspect ratio is the same."""
        if (width, height) == (self.width, self.height):
            return self
        sx, sy = width / self.width, height / self.height
        if abs(sx - sy) > 0.01:
            raise ValueError(f"aspect change {self.width}x{self.height} -> {width}x{height}: "
                             "dump intrinsics at this size instead of rescaling")
        # scale about pixel centres
        return Intrinsics(self.fx * sx, self.fy * sy, (self.cx + 0.5) * sx - 0.5,
                          (self.cy + 0.5) * sy - 0.5, width, height, self.dist, self.source)

    @staticmethod
    def approx(width: int, height: int, hfov_deg: float = CAMERA.hfov_deg) -> "Intrinsics":
        """Pinhole guess from the horizontal FOV, no distortion."""
        f = (width / 2.0) / math.tan(math.radians(hfov_deg) / 2.0)
        return Intrinsics(f, f, (width - 1) / 2.0, (height - 1) / 2.0, width, height, source="approx")

    @staticmethod
    def from_json(path: str) -> "Intrinsics":
        """Load the file written by to_json() / tools/intrinsics.py."""
        with open(path) as fh:
            d = json.load(fh)
        K = d["K"]
        return Intrinsics(K[0][0], K[1][1], K[0][2], K[1][2], int(d["width"]), int(d["height"]),
                          tuple(float(v) for v in d.get("dist", [0] * 5)), d.get("source", "json"))

    def to_json(self, path: str):
        """Save K, dist and the image size."""
        with open(path, "w") as fh:
            json.dump({"K": self.K.tolist(), "dist": list(self.dist), "width": self.width,
                       "height": self.height, "source": self.source}, fh, indent=2)


def intrinsics_path(cfg: CameraConfig = CAMERA, root: str | None = None) -> str:
    """Full path of the intrinsics json."""
    path = cfg.intrinsics_json
    if os.path.isabs(path):
        return path
    return os.path.join(root or PACKAGE_ROOT, path)


def load_intrinsics(width: int, height: int, cfg: CameraConfig = CAMERA,
                    root: str | None = None) -> Intrinsics:
    """OAK-D json if we have it, otherwise the HFOV estimate."""
    path = intrinsics_path(cfg, root)
    if os.path.exists(path):
        return Intrinsics.from_json(path).for_size(width, height)
    # range is only as good as fx, so make it obvious on the robot
    log.warning("no intrinsics at %s, using HFOV %.0f deg estimate", path, cfg.hfov_deg)
    return Intrinsics.approx(width, height, cfg.hfov_deg)
