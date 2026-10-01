from ltr559 import LTR559
from time import sleep

class LTR559Sensor:
    """Interface to the Enviro+ LTR559 environmental sensor."""

    def __init__(self):
        self.sensor = LTR559()
        self.sensor.get_lux()  # Trigger a reading to initialise the sensor
        sleep(0.1)  # Wait for the sensor to stabilise

    def read(self):
        """Read light and proximity values."""

        return {
            "light_lux": self.sensor.get_lux(),
            "proximity": self.sensor.get_proximity(),
        }
