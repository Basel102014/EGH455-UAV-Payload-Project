from subsystems.aqs.sensors.bme280_sensor import BME280Sensor
from subsystems.aqs.sensors.ltr559_sensor import LTR559Sensor
from subsystems.aqs.sensors.mics6814_sensor import MiCS6814Sensor
from subsystems.aqs.display.lcd import LCDDisplay

import socket


class AirQualitySystem:

    PAGE_SENSORS = "sensors"
    PAGE_IP = "ip"
    PAGE_CAMERA = "camera"

    PAGES = [
        PAGE_IP,
        PAGE_SENSORS,
        PAGE_CAMERA,
    ]

    def __init__(self):
        self.bme280 = BME280Sensor()
        self.ltr559 = LTR559Sensor()
        self.mics6814 = MiCS6814Sensor()
        self.lcd = LCDDisplay()

        self.current_page = self.PAGE_IP
        self.ip_address = self.get_ip_address()

    def read(self):
        readings = {}

        readings.update(self.bme280.read())
        readings.update(self.ltr559.read())
        readings.update(self.mics6814.read())

        return readings

    def set_page(self, page):
        if page not in self.PAGES:
            raise ValueError(f"Invalid LCD page: {page}")

        self.current_page = page

    def next_page(self):
        index = self.PAGES.index(self.current_page)
        index = (index + 1) % len(self.PAGES)

        self.current_page = self.PAGES[index]

    def update_display(self, sensor_data=None, camera_image=None):

        if self.current_page == self.PAGE_SENSORS:
            if sensor_data is not None:
                self.lcd.show_sensor_page(sensor_data)

        elif self.current_page == self.PAGE_IP:
            self.update_ip_address()
            self.lcd.show_ip_page(self.ip_address)

        elif self.current_page == self.PAGE_CAMERA:
            if camera_image is not None:
                self.lcd.show_camera_page(camera_image)

    def get_ip_address(self):
        """Get the Raspberry Pi's current network IP address."""
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.connect(("8.8.8.8", 80))
            ip_address = sock.getsockname()[0]
            sock.close()

            return ip_address

        except OSError:
            return "Not connected"

    def update_ip_address(self):
        """Refresh the stored network IP address."""
        self.ip_address = self.get_ip_address()
