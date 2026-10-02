# IPS (TAIP): target detection

One thread owns the OAK-D Lite, runs YOLO26 on the camera, and publishes everything to `shared.state.taip`. Other subsystems only read from there; nothing else may open the camera.

| File | What it does |
| --- | --- |
| `ips.py` | The `IPS` thread: camera loop (or mock), reconnects if the camera drops out |
| `analysis.py` | Person B's hook: gauge reading and ArUco pose (fill in `setup` and `process_frame`) |
| `render.py` | Annotated frame for WVIS and the 160×80 LCD image |
| `tracker.py` | Confirms sightings (3 of the last 5 frames, at most once per 5 s per class) and writes logs |

Settings are in `shared/config.py` (`TaipConfig`). The model goes in `models/best.rvc2_legacy.rvc2.tar.xz`.

## Run

```bash
pip install -r requirements.txt
python main.py           # real camera
python main.py --mock    # no camera: a fake target every 3 s, same outputs
```

Use `--mock` to develop WVIS, the LCD view and the drill logic without the camera.

## Reading TAIP data from another subsystem

```python
from shared.state import taip
```

| Call | Returns | Used by |
| --- | --- | --- |
| `taip.latest()` | Latest frame's message: `detections` + Person B's `analysis` | WVIS live data |
| `taip.jpeg()` / `taip.iter_mjpeg()` | Latest annotated JPEG / MJPEG stream chunks | WVIS live feed (REQ-F-07) |
| `taip.targets()` / `taip.target_jpeg(label)` | Latest confirmed sighting per class / its image | WVIS target panel |
| `taip.events_since(t)` | Confirmed sightings after Unix time `t` | WVIS alerts (REQ-F-05), logged data (REQ-F-08) |
| `taip.lcd_image()` | 160×80×3 RGB numpy array | AQS LCD view (REQ-U-12) |
| `taip.gauge_reading(max_age_s=2)` | `{"value", "units", "timestamp"}` or `None` if stale | Drill (REQ-F-09) |
| `taip.health()` | Status, FPS, uptime, frames | Everyone: check `status` and that `timestamp` is recent |

Every call returns a copy and is safe from any thread.

### WVIS (Flask example)

```python
from flask import Flask, Response, jsonify, request
from shared.state import taip

app = Flask(__name__)

@app.route("/stream.mjpg")
def stream():
    return Response(taip.iter_mjpeg(), mimetype="multipart/x-mixed-replace; boundary=frame")

@app.route("/api/taip/latest")
def latest():
    return jsonify(taip.latest())

@app.route("/api/taip/events")
def events():
    return jsonify(taip.events_since(float(request.args.get("since", 0))))

@app.route("/taip/targets/<label>.jpg")
def target_image(label):
    jpeg = taip.target_jpeg(label)
    return Response(jpeg, mimetype="image/jpeg") if jpeg else ("not seen yet", 404)

# Run Flask with threaded=True so the MJPEG stream doesn't block other requests.
```

### AQS display (Enviro+ LCD)

```python
from PIL import Image
from shared.state import taip

rgb = taip.lcd_image()
if rgb is not None:
    disp.display(Image.fromarray(rgb))   # disp = the st7735.ST7735 object
```

### Drill (REQ-F-09)

```python
from shared.state import taip

g = taip.gauge_reading(max_age_s=2.0)
if landed and g is not None and g["value"] < 2.0:
    start_drilling()
```

`None` means there's no recent reading (gauge not in view or Person B's code not reporting), so the drill should not start.

## Logs

Written to `logs/ips/`: `detections.jsonl` (one line per confirmed sighting), `operation.jsonl` (status every 10 s) and `targets/` (an image per sighting). Add `logs/` to `.gitignore`.

## Check on the real camera

- **Letterbox bars:** the crop assumes a 16:9 picture inside the 640×640 frame. If WVIS images show a black strip or are cut off, change `content_aspect` in `shared/config.py`.
- **ArUco calibration:** check pose distances against a tape measure.
- **FPS:** watch `taip.health()["fps"]` with every subsystem running on the Pi.
