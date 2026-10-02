"""Turns noisy per-frame detections into confirmed sighting events, and logs them to disk.

A class is confirmed when seen in `confirm` of the last `window` frames, and re-reported at
most once per `cooldown_s`. This filters one-frame false boxes and stops an alert every frame.
Open and Closed are separate classes, so a valve changing state raises a new event at once.

Logs (REQ-F-08, REQ-M-15):
    <log_dir>/detections.jsonl   one line per confirmed sighting
    <log_dir>/operation.jsonl    a health line every 10 s
    <log_dir>/targets/*.jpg      the annotated image of each sighting
"""
import json
import time
from collections import deque
from pathlib import Path


class SightingTracker:
    def __init__(self, log_dir: Path, labels, confirm: int = 3, window: int = 5, cooldown_s: float = 5.0):
        self.log_dir = Path(log_dir)
        self.img_dir = self.log_dir / "targets"
        self.img_dir.mkdir(parents=True, exist_ok=True)
        self.window, self.confirm, self.cooldown = window, confirm, cooldown_s
        self.seen = {}
        self.ensure_labels(labels)
        self.last_event = {}
        self.next_id = 1
        self.last_op_log = 0.0

    def ensure_labels(self, labels) -> None:
        for lbl in labels:
            self.seen.setdefault(lbl, deque(maxlen=self.window))

    def update(self, message: dict, jpeg: bytes) -> list:
        """Returns the new events raised by this frame (usually none)."""
        now = message["timestamp"]
        best = {}
        for d in message["detections"]:
            if d["label"] not in best or d["confidence"] > best[d["label"]]["confidence"]:
                best[d["label"]] = d
        self.ensure_labels(best)

        events = []
        for label, hist in self.seen.items():
            hist.append(label in best)
            if label not in best or sum(hist) < self.confirm:
                continue
            if now - self.last_event.get(label, 0) < self.cooldown:
                continue
            self.last_event[label] = now
            d = best[label]
            stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime(now)) + f"_{int(now * 1000) % 1000:03d}"
            img_name = f"{stamp}_{label}.jpg"
            (self.img_dir / img_name).write_bytes(jpeg)
            event = {
                "id": self.next_id, "timestamp": now,
                "time": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now)),
                "label": label, "valve_state": d["valve_state"], "confidence": d["confidence"],
                "bbox": d["bbox"], "frame_seq": message["frame_seq"],
                "image_file": str(self.img_dir / img_name),
                "analysis": message.get("analysis"),
            }
            self.next_id += 1
            with (self.log_dir / "detections.jsonl").open("a") as f:
                f.write(json.dumps(event, default=str) + "\n")
            events.append(event)
        return events

    def log_operation(self, health: dict, every_s: float = 10.0) -> None:
        if time.time() - self.last_op_log < every_s:
            return
        self.last_op_log = time.time()
        with (self.log_dir / "operation.jsonl").open("a") as f:
            f.write(json.dumps(health, default=str) + "\n")
