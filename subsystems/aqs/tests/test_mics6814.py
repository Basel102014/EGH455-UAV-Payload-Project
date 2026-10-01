from subsystems.aqs.sensors.mics6814_sensor import MiCS6814Sensor
from time import sleep

def main():
    print("MiCS-6814 Diagnostic")
    print("--------------------")

    print("Initialising sensor...")
    sensor = MiCS6814Sensor()
    print("Initialisation successful.")

    print("Reading sensor...")
    for _ in range(10):
        reading = sensor.read()

        print(f"Oxidising: {reading['oxidising_ohms']:.2f} Ohms")
        print(f"Reducing:  {reading['reducing_ohms']:.2f} Ohms")
        print(f"NH3:       {reading['nh3_ohms']:.2f} Ohms")
        print()
        
        sleep(1)


if __name__ == "__main__":
    main()