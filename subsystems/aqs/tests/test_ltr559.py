from subsystems.aqs.sensors.ltr559_sensor import LTR559Sensor
from time import sleep

def main():
    print("LTR559 Diagnostic")
    print("-----------------")

    print("Initialising sensor...")
    sensor = LTR559Sensor()
    print("Initialisation successful.")

    print("Reading sensor...")
    for _ in range(10):
        reading = sensor.read()
        print(f"Light:     {reading['light_lux']:.2f} lux")
        print(f"Proximity: {reading['proximity']}")
        print()
        sleep(1)

if __name__ == "__main__":
    main()