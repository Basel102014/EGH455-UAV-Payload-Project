import os
from pathlib import Path
import time
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from hardware_free_support import SimulatedAqs


class DisplayRenderingTests(unittest.TestCase):
    def setUp(self):
        self.env = SimulatedAqs()
        self.addCleanup(self.env.close)
        self.aqs = self.env.aqs
        self.lcd = self.aqs.lcd

    def save_preview(self, name):
        directory = os.environ.get("AQS_RENDER_DIR")
        if directory:
            path = Path(directory)
            path.mkdir(parents=True, exist_ok=True)
            self.env.display.snapshot()[2].save(path / f"{name}.png")

    def assert_text_fits(self, calls):
        for call in calls:
            position, text = call.args[:2]
            font = call.kwargs["font"]
            left, top, right, bottom = self.lcd.draw.textbbox(position, text, font=font)
            self.assertGreaterEqual(left, 0, text)
            self.assertGreaterEqual(top, 0, text)
            self.assertLessEqual(right, 160, text)
            self.assertLessEqual(bottom, 80, text)

    def test_ip_and_disconnected_text_fit_and_clear_previous_frame(self):
        for ip in ("192.168.100.255", "Not connected"):
            with self.subTest(ip=ip):
                self.lcd.fill((255, 0, 0))
                with patch.object(self.lcd.draw, "text", wraps=self.lcd.draw.text) as draw:
                    self.lcd.show_ip_page(ip)
                self.assert_text_fits(draw.call_args_list)
                image = self.env.display.snapshot()[2]
                self.assertIsNotNone(image.getbbox())
                self.assertEqual(image.getpixel((159, 79)), (0, 0, 0))
                self.save_preview("ip" if ip[0].isdigit() else "disconnected")

    def test_camera_preserves_aspect_ratio_and_temperature_area(self):
        for size in ((320, 160), (80, 160)):
            with self.subTest(size=size):
                camera = Image.new("RGB", size, (20, 150, 60))
                with patch.object(self.lcd.draw, "text", wraps=self.lcd.draw.text) as draw:
                    self.lcd.show_camera_page(camera, pi_temperature_c=100.0, temperature_c=-10.5)
                self.assert_text_fits(draw.call_args_list)
                image = self.env.display.snapshot()[2]
                self.assertEqual(image.size, (160, 80))
                self.assertEqual(image.getpixel((53, 40)), (20, 150, 60))
                self.assertEqual(image.getpixel((106, 40)), (80, 80, 80))
                self.assertEqual(image.getpixel((159, 79)), (0, 0, 0))
                mask = image.crop((0, 0, 106, 80)).getbbox()
                self.assertIsNotNone(mask)
                width, height = mask[2] - mask[0], mask[3] - mask[1]
                self.assertAlmostEqual(width / height, size[0] / size[1], delta=0.03)
                self.save_preview("camera_landscape" if size[0] > size[1] else "camera_portrait")

    def test_missing_camera_and_missing_temperatures_render(self):
        with patch.object(self.lcd.draw, "text", wraps=self.lcd.draw.text) as draw:
            self.lcd.show_camera_page()
        self.assert_text_fits(draw.call_args_list)
        strings = [call.args[1] for call in draw.call_args_list]
        self.assertIn("Waiting for", strings)
        self.assertEqual(strings.count("--"), 2)
        self.save_preview("waiting_camera")

    def test_invalid_camera_inputs_render_placeholder(self):
        expected = self.lcd.invalid_camera_image()
        for source in (None, "not an image", np.zeros((80, 160)), np.zeros((80, 160, 4))):
            with self.subTest(source=type(source).__name__):
                image = self.aqs._prepare_camera_image(source)
                self.assertEqual(image.size, (160, 80))
                self.assertEqual(image.tobytes(), expected.tobytes())
        self.lcd.show_camera_page(image)
        self.save_preview("invalid_camera")

    def test_camera_conversion_accepts_numpy_pil_and_resizes(self):
        for source in (np.full((40, 60, 3), 127, dtype=np.uint8), Image.new("L", (300, 100), 127)):
            with self.subTest(source=type(source).__name__):
                image = self.aqs._prepare_camera_image(source)
                self.assertEqual(image.size, (160, 80))
                self.assertEqual(image.mode, "RGB")
                self.assertEqual(image.getpixel((80, 40)), (127, 127, 127))

    def test_stale_and_failed_temperatures_render_as_unavailable(self):
        self.aqs.set_page("camera")
        for data in ({"timestamp": time.time() - 10}, {"sensor_status": "error"}):
            with self.subTest(data=data):
                with patch.object(self.lcd.draw, "text", wraps=self.lcd.draw.text) as draw:
                    self.aqs.update_display(
                        {**data, "pi_temperature_c": 45.0, "temperature_c": 25.0},
                        camera_image=Image.new("RGB", (160, 80), (20, 150, 60)),
                    )
                self.assertEqual([c.args[1] for c in draw.call_args_list].count("--"), 2)
        self.save_preview("stale_temperatures")

    def test_clear_sends_black_frame_and_pages_do_not_reinitialize_driver(self):
        self.lcd.show_ip_page("192.168.1.123")
        self.lcd.show_camera_page(Image.new("RGB", (160, 80), "green"))
        self.lcd.clear()
        self.assertIsNone(self.env.display.snapshot()[2].getbbox())
        self.env.display_factory.assert_called_once()
        # Software can check the configuration, not the physical mounting direction.
        self.assertIn(self.env.display_factory.call_args.kwargs["rotation"], (90, 270))


if __name__ == "__main__":
    unittest.main()
