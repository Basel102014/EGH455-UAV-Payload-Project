from enviroplus import gas

from subsystems.aqs.sensors.gas_estimates import GasEstimator


class MiCS6814Sensor:
    """Interface to the Enviro+ MiCS-6814 gas sensor."""

    def __init__(self):
        gas.setup()
        if not gas.available():
            raise RuntimeError("Gas sensor not connected.")
        self.estimator = GasEstimator()

    def read(self):
        """Return channel resistances and approximate gas-equivalent estimates."""
        readings = gas.read_all()

        resistances = {
            "oxidising_ohms": readings.oxidising,
            "reducing_ohms": readings.reducing,
            "nh3_ohms": readings.nh3,
        }
        resistances["gas_estimates"] = self.estimator.update(resistances)
        return resistances
