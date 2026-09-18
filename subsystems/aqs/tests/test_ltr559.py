from subsystems.aqs.sensors.ltr559_sensor import LTR559Sensor


def main():
    print("LTR559 Diagnostic")
    print("-----------------")

    print("Initialising sensor...")
    sensor = LTR559Sensor()
    print("Initialisation successful.")

    print("Reading sensor...")
    reading = sensor.read()

    print(f"Light:     {reading['light_lux']:.2f} lux")
    print(f"Proximity: {reading['proximity']}")

if __name__ == "__main__":
    main()