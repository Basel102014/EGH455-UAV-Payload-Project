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
from subsystems.aqs.sensors.gas_estimates import format_gas_estimates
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
    UPDATE_INTERVAL_SENSOR_S = 0.5
    UPDATE_INTERVAL_DISPLAY_S = 0.1

    def __init__(self):
        self.bme280 = BME280Sensor()
        self.ltr559 = LTR559Sensor()
        self.mics6814 = MiCS6814Sensor()
        self.lcd = LCDDisplay()

        self._proximity_active = False
        self.current_page = self.PAGE_IP
        self.ip_address = self.get_ip_address()

        self._stop = threading.Event()
        self._sensor_thread = threading.Thread(
            target=self._run_sensor,
            name="aqsSensor",
            daemon=True,
        )
        self._display_thread = threading.Thread(
            target=self._run_display,
            name="aqsDisplay",
            daemon=True,
        )

    # ------------------------------------------------------------------
    # Lifecycle

    def start(self):
        """Start the AQS background threads."""
        self._sensor_thread.start()
        self._display_thread.start()
        print("[AQS] Started background threads.")

    def stop(self, timeout=5.0):
        """Request the AQS threads to stop and wait for them to finish."""
        self._stop.set()
        self._sensor_thread.join(timeout)
        self._display_thread.join(timeout)
        print("[AQS] Stopped background threads.")

    def _run_sensor(self):
        """Continuously read sensors and publish state."""
        while not self._stop.is_set():
            sensor_data = self.read()
            sensor_data["timestamp"] = time.time()
            print(
                    f"[AQS] Sensor readings: "
                    f"Env: {sensor_data['temperature_c']:.2f} C | "
                    f"H: {sensor_data['humidity_percent']:.2f} % | "
                    f"P: {sensor_data['pressure_hpa']:.2f} hPa | "
                    f"Light: {sensor_data['light_lux']:.2f} lux | "
                    f"Proximity: {sensor_data['proximity']}\n"
                    f"[AQS] OX: {sensor_data['oxidising_ohms'] / 1000:.2f} kOhm | "
                    f"RED: {sensor_data['reducing_ohms'] / 1000:.2f} kOhm | "
                    f"NH3: {sensor_data['nh3_ohms'] / 1000:.2f} kOhm\n"
                    f"[AQS] {format_gas_estimates(sensor_data['gas_estimates'])}"
                )
            # publish the latest sensor readings
            aqs_state.publish(sensor_data)

            self._stop.wait(self.UPDATE_INTERVAL_SENSOR_S)
            
    def _run_display(self):
        while not self._stop.is_set():
            sensor_data = aqs_state.latest()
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
            
            self._stop.wait(self.UPDATE_INTERVAL_DISPLAY_S)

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
            print(f"[AQS] Proximity triggered: {proximity} -> page {self.current_page}")

        elif self._proximity_active and proximity <= release:
            self._proximity_active = False
            print(f"[AQS] Proximity released: {proximity}")

    def set_page(self, page):
        """Select an LCD page."""
        if page not in self.PAGES:
            raise ValueError(f"Invalid LCD page: {page}")

        self.current_page = page
        print(f"[AQS] LCD page set to {self.current_page}")

    def next_page(self):
        """Cycle to the next LCD page."""
        index = self.PAGES.index(self.current_page)
        self.current_page = self.PAGES[
            (index + 1) % len(self.PAGES)
        ]
        print(f"[AQS] LCD page set to {self.current_page}")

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
