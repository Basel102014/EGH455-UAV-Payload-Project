import socket
from pathlib import Path

from subsystems.aqs.sensors.bme280_sensor import BME280Sensor
from subsystems.aqs.sensors.ltr559_sensor import LTR559Sensor
from subsystems.aqs.sensors.mics6814_sensor import MiCS6814Sensor
from subsystems.aqs.display.lcd import LCDDisplay


class AirQualitySystem:
    PAGE_IP = "ip"
    PAGE_CAMERA = "camera"

    PAGES = [
        PAGE_IP,
        PAGE_CAMERA,
    ]

    def __init__(self):
        self.bme280 = BME280Sensor()
        self.ltr559 = LTR559Sensor()
        self.mics6814 = MiCS6814Sensor()
        self.lcd = LCDDisplay()

        self._proximity_active = False
        self.current_page = self.PAGE_IP
        self.ip_address = self.get_ip_address()

    def read(self):
        """Return all sensor readings for display, transmission or logging."""
        readings = {}

        readings.update(self.bme280.read())
        readings.update(self.ltr559.read())
        readings.update(self.mics6814.read())
        readings["pi_temperature_c"] = self.get_pi_temperature()

        return readings

    @staticmethod
    def get_pi_temperature():
        """Read the Pi's CPU temperature in C."""
        try:
            value = Path(
                "/sys/class/thermal/thermal_zone0/temp"
            ).read_text()

            return float(value.strip()) / 1000.0
        except (OSError, ValueError):
            return None

    def handle_proximity(self, proximity, trigger=1000, release=500):
        """Switch once per gesture; rearm after the hand moves away."""
        if not self._proximity_active and proximity >= trigger:
            self.next_page()
            self._proximity_active = True
        elif self._proximity_active and proximity <= release:
            self._proximity_active = False

    def set_page(self, page):
        """Select an LCD page, including from the web interface."""
        if page not in self.PAGES:
            raise ValueError(f"Invalid LCD page: {page}")

        self.current_page = page

    def next_page(self):
        """Cycle to the next LCD page."""
        index = self.PAGES.index(self.current_page)
        self.current_page = self.PAGES[(index + 1) % len(self.PAGES)]

    def update_display(self, sensor_data=None, camera_image=None):
        """Refresh the selected page using a PIL camera image."""
        if self.current_page == self.PAGE_IP:
            self.update_ip_address()
            self.lcd.show_ip_page(self.ip_address)

        elif self.current_page == self.PAGE_CAMERA:
            if sensor_data is None:
                sensor_data = self.read()

            self.lcd.show_camera_page(
                image=camera_image,
                pi_temperature_c=sensor_data.get("pi_temperature_c"),
                temperature_c=sensor_data.get("temperature_c"),
            )

    @staticmethod
    def get_ip_address():
        """Get the Pi's IP address on its default network route."""
        try:
            with socket.socket(
                socket.AF_INET, socket.SOCK_DGRAM
            ) as sock:
                # Selects a route without sending data to this address.
                sock.connect(("8.8.8.8", 80))
                return sock.getsockname()[0]
        except OSError:
            return "Not connected"

    def update_ip_address(self):
        """Refresh the stored network IP address."""
        self.ip_address = self.get_ip_address()