import socket
import threading
import time
from pathlib import Path

import numpy as np
from PIL import Image

from shared.state import aqs as aqs_state
from shared.state import taip

from subsystems.aqs.sensors.bme280_sensor import BME280Sensor
from subsystems.aqs.sensors.ltr559_sensor import LTR559Sensor
from subsystems.aqs.sensors.mics6814_sensor import MiCS6814Sensor
from subsystems.aqs.display.lcd import LCDDisplay


class AirQualitySubsystem:
    PAGE_IP = "ip"
    PAGE_CAMERA = "camera"

    PAGES = [
        PAGE_IP,
        PAGE_CAMERA,
    ]

    PROXIMITY_TRIGGER = 1000
    PROXIMITY_RELEASE = 500
    UPDATE_INTERVAL_S = 1.0

    def __init__(self):
        self.bme280 = BME280Sensor()
        self.ltr559 = LTR559Sensor()
        self.mics6814 = MiCS6814Sensor()
        self.lcd = LCDDisplay()

        self._proximity_active = False
        self.current_page = self.PAGE_IP
        self.ip_address = self.get_ip_address()

        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run,
            name="aqs",
            daemon=True,
        )

    # ------------------------------------------------------------------
    # Lifecycle

    def start(self):
        """Start the AQS background thread."""
        self._thread.start()

    def stop(self, timeout=5.0):
        """Request the AQS thread to stop and wait for it to finish."""
        self._stop.set()
        self._thread.join(timeout)

    def _run(self):
        """Continuously read sensors, publish state and update the LCD."""
        while not self._stop.is_set():
            sensor_data = self.read()
            sensor_data["timestamp"] = time.time()

            # publish the latest sensor readings
            aqs_state.publish(sensor_data)

            # Web commands take priority
            requested_page = aqs_state.consume_page_request()

            if requested_page is not None:
                try:
                    self.set_page(requested_page)
                except ValueError as exc:
                    print(f"[AQS] Ignoring invalid page request: {exc}")

                # If a hand is already over the sensor, mark as active so it cannot immediately override the web request.
                if (
                    sensor_data.get("proximity", 0)
                    >= self.PROXIMITY_TRIGGER
                ):
                    self._proximity_active = True

            else:
                self.handle_proximity(
                    sensor_data.get("proximity", 0)
                )

            camera_image = taip.lcd_image()

            self.update_display(
                sensor_data=sensor_data,
                camera_image=camera_image,
            )

            self._stop.wait(self.UPDATE_INTERVAL_S)

    # Sensors

    def read(self):
        """Return the latest readings from all AQS sensors."""
        readings = {}

        readings.update(self.bme280.read())
        readings.update(self.ltr559.read())
        readings.update(self.mics6814.read())
        readings["pi_temperature_c"] = self.get_pi_temperature()

        return readings

    @staticmethod
    def get_pi_temperature():
        """Read the Raspberry Pi CPU temperature in degrees Celsius."""
        try:
            value = Path(
                "/sys/class/thermal/thermal_zone0/temp"
            ).read_text()

            return float(value.strip()) / 1000.0

        except (OSError, ValueError):
            return None

    # Page control

    def handle_proximity(
        self,
        proximity,
        trigger=PROXIMITY_TRIGGER,
        release=PROXIMITY_RELEASE,
    ):
        """Switch page once per gesture and rearm when the hand moves away."""
        if not self._proximity_active and proximity >= trigger:
            self.next_page()
            self._proximity_active = True

        elif self._proximity_active and proximity <= release:
            self._proximity_active = False

    def set_page(self, page):
        """Select an LCD page."""
        if page not in self.PAGES:
            raise ValueError(f"Invalid LCD page: {page}")

        self.current_page = page

    def next_page(self):
        """Cycle to the next LCD page."""
        index = self.PAGES.index(self.current_page)
        self.current_page = self.PAGES[
            (index + 1) % len(self.PAGES)
        ]

    # Display

    def update_display(self, sensor_data=None, camera_image=None):
        """Refresh the currently selected LCD page."""
        if self.current_page == self.PAGE_IP:
            self.update_ip_address()
            self.lcd.show_ip_page(self.ip_address)
            return

        if self.current_page == self.PAGE_CAMERA:
            if sensor_data is None:
                sensor_data = self.read()

            image = self._prepare_camera_image(camera_image)

            self.lcd.show_camera_page(
                image=image,
                pi_temperature_c=sensor_data.get("pi_temperature_c"),
                temperature_c=sensor_data.get("temperature_c"),
            )

    def _prepare_camera_image(self, image):
        """Convert a camera image to an RGB PIL image for the LCD."""
        try:
            # IPS currently publishes a H x W x 3 RGB NumPy array.
            if isinstance(image, np.ndarray):
                if image.ndim != 3 or image.shape[2] != 3:
                    raise ValueError(
                        f"Invalid camera image shape: {image.shape}"
                    )

                image = Image.fromarray(
                    image.astype(np.uint8),
                    "RGB",
                )

            elif isinstance(image, Image.Image):
                image = image.convert("RGB")

            else:
                raise TypeError(
                    f"Unsupported camera image type: {type(image).__name__}"
                )

            # Protect the display code if another source supplies a
            # differently sized image in the future.
            if image.size != (160, 80):
                image = image.resize((160, 80))

            return image

        except (TypeError, ValueError) as exc:
            print(f"[AQS] Camera image unavailable: {exc}")
            return self.lcd.invalid_camera_image()

    # Network

    @staticmethod
    def get_ip_address():
        """Get the Pi's IP address on its default network route."""
        try:
            with socket.socket(
                socket.AF_INET,
                socket.SOCK_DGRAM,
            ) as sock:
                # Select a route without actually sending data.
                sock.connect(("8.8.8.8", 80))
                return sock.getsockname()[0]

        except OSError:
            return "Not connected"

    def update_ip_address(self):
        """Refresh the stored network IP address."""
        self.ip_address = self.get_ip_address()