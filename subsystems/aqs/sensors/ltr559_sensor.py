from ltr559 import LTR559


class LTR559Sensor:
    """Interface to the Enviro+ LTR559 environmental sensor."""

    def __init__(self):
        self.sensor = LTR559()

    def read(self):
        """Read light and proximity values."""

        return {
            "light_lux": self.sensor.get_light(),
            "proximity": self.sensor.get_proximity(),
        }
