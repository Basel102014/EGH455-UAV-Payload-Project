from time import sleep

from enviroplus import gas

from subsystems.aqs.sensors.mics6814_sensor import MiCS6814Sensor


def main():
    print("MiCS-6814 Diagnostic")
    print("--------------------")

    print("Initialising sensor...")
    sensor = MiCS6814Sensor()
    print("Initialisation successful.\n")

    try:
        for _ in range(10):
            reading = sensor.read()

            print(f"Oxidising: {reading['oxidising_ohms'] / 1000:.2f} kΩ")
            print(f"Reducing:  {reading['reducing_ohms'] / 1000:.2f} kΩ")
            print(f"NH3:       {reading['nh3_ohms'] / 1000:.2f} kΩ")
            print()

            sleep(1)

    finally:
        gas.cleanup()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nDiagnostic stopped.")