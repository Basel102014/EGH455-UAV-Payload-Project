"""Drawing helpers: map boxes out of the letterboxed frame, annotate, build the LCD image."""
import cv2

COLOURS = {"Open": (0, 200, 0), "Closed": (0, 0, 230), "Gauge": (0, 165, 255)}  # BGR: green, red, orange
WHITE = (255, 255, 255)
LCD_W, LCD_H = 160, 80


class Letterbox:
    """The network sees a square frame with the camera picture letterboxed inside it.
    This maps boxes (normalised to the square frame) onto the cropped picture."""

    def __init__(self, frame_w: int, frame_h: int, content_aspect: float):
        self.w, self.h = frame_w, frame_h
        self.content_h = min(frame_h, round(frame_w / content_aspect))
        self.top = (frame_h - self.content_h) // 2

    def crop(self, frame):
        return frame[self.top:self.top + self.content_h]

    def to_content(self, bbox):
        x1, y1, x2, y2 = bbox
        fy = lambda y: min(1.0, max(0.0, (y * self.h - self.top) / self.content_h))
        return [x1, fy(y1), x2, fy(y2)]


def annotate(img, detections, lb: Letterbox, overlay_text=(), scale: float = 0.55, thickness: int = 2):
    """Draw boxes + labels on a cropped picture (modified in place and returned)."""
    h, w = img.shape[:2]
    for d in detections:
        x1, y1, x2, y2 = lb.to_content(d["bbox"])
        p1, p2 = (int(x1 * w), int(y1 * h)), (int(x2 * w), int(y2 * h))
        colour = COLOURS.get(d["label"], WHITE)
        cv2.rectangle(img, p1, p2, colour, thickness)
        text = f"{d['label']} {d['confidence']:.0%}"
        (tw, th), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, scale, 1)
        ty = max(th + 4, p1[1])
        cv2.rectangle(img, (p1[0], ty - th - 4), (p1[0] + tw + 4, ty), colour, -1)
        cv2.putText(img, text, (p1[0] + 2, ty - 3), cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 0), 1, cv2.LINE_AA)
    for i, line in enumerate(overlay_text):  # Person B's lines, e.g. "Gauge: 2.4 bar"
        y = h - 8 - 18 * i
        cv2.putText(img, str(line), (6, y), cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 0), thickness + 2, cv2.LINE_AA)
        cv2.putText(img, str(line), (6, y), cv2.FONT_HERSHEY_SIMPLEX, scale, WHITE, 1, cv2.LINE_AA)
    return img


def lcd_image(frame, detections, lb: Letterbox):
    """160x80 RGB array: picture shrunk first, then boxes and one banner drawn at LCD size
    (labels drawn at camera size become unreadable when shrunk)."""
    content = lb.crop(frame)
    scaled_h = round(LCD_W * content.shape[0] / content.shape[1])  # 90 for 16:9
    img = cv2.resize(content, (LCD_W, scaled_h), interpolation=cv2.INTER_AREA)
    trim = max(0, (scaled_h - LCD_H) // 2)
    img = img[trim:trim + LCD_H].copy()
    for d in detections:
        x1, y1, x2, y2 = lb.to_content(d["bbox"])
        cv2.rectangle(img, (int(x1 * LCD_W), int(y1 * scaled_h) - trim),
                      (int(x2 * LCD_W), int(y2 * scaled_h) - trim), COLOURS.get(d["label"], WHITE), 2)
    if detections:
        best = max(detections, key=lambda d: d["confidence"])
        cv2.rectangle(img, (0, 0), (LCD_W, 14), (0, 0, 0), -1)
        cv2.putText(img, f"{best['label'].upper()} {best['confidence']:.0%}", (3, 11),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.4, COLOURS.get(best["label"], WHITE), 1, cv2.LINE_AA)
    return cv2.cvtColor(img, cv2.COLOR_BGR2RGB)  # RGB for PIL / the ST7735 driver


def encode_jpeg(img, quality: int = 80) -> bytes:
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    return buf.tobytes() if ok else b""
