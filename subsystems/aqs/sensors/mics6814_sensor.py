from enviroplus import gas


class MiCS6814Sensor:
    """Interface to the Enviro+ MiCS-6814 gas sensor."""

    def __init__(self):
        gas.setup()
        if not gas.available():
            raise RuntimeError("Gas sensor not connected.")

    def read(self):
        """Return the three gas-channel resistances in ohms."""
        readings = gas.read_all()

        return {
            "oxidising_ohms": readings.oxidising,
            "reducing_ohms": readings.reducing,
            "nh3_ohms": readings.nh3,
        }