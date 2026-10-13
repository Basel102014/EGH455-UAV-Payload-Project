from time import sleep

from enviroplus import gas

from subsystems.aqs.sensors.mics6814_sensor import MiCS6814Sensor
from subsystems.aqs.sensors.gas_estimates import format_gas_estimates


def main():
    print("MiCS-6814 Diagnostic")
    print("--------------------")

    print("Initialising sensor...")
    sensor = MiCS6814Sensor()
    print("Initialisation successful.\n")

    try:
        # Allow enough time for the two-minute warmup and R0 capture.
        for _ in range(150):
            reading = sensor.read()

            print(f"Oxidising: {reading['oxidising_ohms'] / 1000:.2f} kΩ")
            print(f"Reducing:  {reading['reducing_ohms'] / 1000:.2f} kΩ")
            print(f"NH3:       {reading['nh3_ohms'] / 1000:.2f} kΩ")
            print(format_gas_estimates(reading["gas_estimates"]))
            print()

            sleep(1)

    finally:
        gas.cleanup()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nDiagnostic stopped.")
