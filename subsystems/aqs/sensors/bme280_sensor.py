from bme280 import BME280


class BME280Sensor:
    """Interface to the Enviro+ BME280 environmental sensor."""

    def __init__(self):
        self.sensor = BME280()

    def read(self):
        """Read temperature, humidity and pressure."""

        return {
            "temperature_c": self.sensor.get_temperature(),
            "humidity_percent": self.sensor.get_humidity(),
            "pressure_hpa": self.sensor.get_pressure()
        }