from enviroplus import gas


class MiCS6814Sensor:
    """Interface to the Enviro+ MiCS-6814 gas sensor."""

    def read(self):
        """Read resistance values from the three gas sensor channels."""

        readings = gas.read_all()

        return {
            "oxidising_ohms": readings.oxidising,
            "reducing_ohms": readings.reducing,
            "nh3_ohms": readings.nh3,
        }
        
    def get_concentrations(self):
        """Estimate gas concentrations from sensor resistance."""
        readings = self.read()
        #TODO: Implement gas concentration calculations based on sensor resistance values.