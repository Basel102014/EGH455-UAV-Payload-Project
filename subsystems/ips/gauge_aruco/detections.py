"""Griffin's detector output, one record per box (A1 IF-04).

Labels are from his PSD: "valve-open", "valve-closed", "gauge". Boxes are
normalised (xmin, ymin, xmax, ymax) like DepthAI's ImgDetection.
"""
from __future__ import annotations

from dataclasses import dataclass

LABELS = ("valve-open", "valve-closed", "gauge")
VALVE_STATE = {"valve-open": "open", "valve-closed": "closed"}


@dataclass(frozen=True)
class Detection:
    """One box from Griffin's detector."""
    label: str
    confidence: float
    bbox: tuple                      # normalised xmin, ymin, xmax, ymax

    @staticmethod
    def from_dai(d, labels=LABELS) -> "Detection":
        """From a depthai ImgDetection."""
        return Detection(labels[d.label], float(d.confidence), (d.xmin, d.ymin, d.xmax, d.ymax))


def best(detections, label: str):
    """Highest-confidence detection with this label, or None."""
    hits = [d for d in detections or () if d.label == label]
    return max(hits, key=lambda d: d.confidence) if hits else None
