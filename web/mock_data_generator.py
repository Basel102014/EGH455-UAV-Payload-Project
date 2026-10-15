"""
mock_data_generator.py — stands in for the Air-Quality and Target-Acquisition
subsystems so the web dashboard can be demoed / developed before their code
(or the real hardware) exists.

It POSTs to the exact same endpoints the real subsystems will use, so
swapping this out for real sensor/camera code later is a drop-in change:

    Air Quality subsystem  -> POST /api/sensors   every ~2s
    Target Acq subsystem   -> POST /api/detections every ~6s (random target)
    Target Acq subsystem   -> POST /api/frame      every ~2s (a labelled JPEG)

Usage:
    pip install requests pillow
    python mock_data_generator.py [--url http://localhost:5000]
"""

import argparse
import base64
import io
import random
import time
from datetime import datetime

import requests
from PIL import Image, ImageDraw, ImageFont

parser = argparse.ArgumentParser()
parser.add_argument("--url", default="http://localhost:5000")
args = parser.parse_args()
BASE = args.url.rstrip("/")


def gen_sensor_payload():
    return {
        "temperature": round(22 + random.uniform(-1.5, 4.5), 2),
        "pressure": round(1005 + random.uniform(-5, 5), 1),
        "humidity": round(45 + random.uniform(-8, 8), 1),
        "light": round(300 + random.uniform(-100, 400), 1),
        "gas": {
            "co": round(random.uniform(0.1, 3.0), 2),
            "no2": round(random.uniform(0.01, 0.5), 3),
            "nh3": round(random.uniform(0.1, 2.0), 2),
        },
    }


def gen_detection():
    target = random.choice(["valve", "gauge", "aruco"])
    if target == "valve":
        return target, {"target": "valve", "state": random.choice(["open", "closed"]),
                         "confidence": round(random.uniform(0.75, 0.99), 2)}
    if target == "gauge":
        return target, {"target": "gauge", "value": round(random.uniform(0.5, 4.0), 2), "unit": "bar"}
    return target, {"target": "aruco", "marker_id": random.randint(0, 20),
                     "x": round(random.uniform(-2, 2), 2),
                     "y": round(random.uniform(-2, 2), 2),
                     "z": round(random.uniform(0.5, 3), 2)}


def gen_frame_b64(label_text):
    img = Image.new("RGB", (640, 480), (30 + random.randint(0, 40),) * 3)
    draw = ImageDraw.Draw(img)
    draw.rectangle([40, 40, 600, 440], outline=(53, 194, 193), width=4)
    draw.text((60, 60), f"MOCK FRAME\n{label_text}\n{datetime.now().strftime('%H:%M:%S')}",
               fill=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=70)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def main():
    print(f"Pushing mock data to {BASE} — Ctrl+C to stop")
    last_detection = 0
    last_frame = 0
    while True:
        now = time.time()
        try:
            requests.post(f"{BASE}/api/sensors", json=gen_sensor_payload(), timeout=3)

            if now - last_detection > 6:
                target, payload = gen_detection()
                requests.post(f"{BASE}/api/detections", json=payload, timeout=3)
                print(f"[detection] {target}: {payload}")
                last_detection = now

            if now - last_frame > 2:
                requests.post(f"{BASE}/api/frame",
                               json={"image_b64": gen_frame_b64("target search")}, timeout=3)
                last_frame = now
        except requests.RequestException as e:
            print(f"POST failed (is app.py running?): {e}")

        time.sleep(2)


if __name__ == "__main__":
    main()
