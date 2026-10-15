from enviroplus import gas

from subsystems.aqs.sensors.gas_estimates import GasEstimator


class MiCS6814Sensor:
    """Interface to the Enviro+ MiCS-6814 gas sensor."""

    def __init__(self):
        self._closed = False
        try:
            gas.setup()
            if not gas.available():
                raise RuntimeError("Gas sensor not connected.")
            self.estimator = GasEstimator()
        except BaseException:
            # Setup can enable the heaters before failing or being interrupted.
            try:
                gas.cleanup()
            except Exception as exc:
                print(f"[AQS] Gas setup cleanup failed: {exc!r}")
            raise

    def close(self):
        """Release the gas hardware once polling has stopped."""
        if not self._closed:
            gas.cleanup()
            self._closed = True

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
