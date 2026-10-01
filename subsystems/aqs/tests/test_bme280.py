from subsystems.aqs.sensors.bme280_sensor import BME280Sensor
from time import sleep


def main():
    print("BME280 Diagnostic")
    print("-----------------")

    print("Initialising sensor...")
    sensor = BME280Sensor()
    print("Initialisation successful.")
    
    print("Reading sensor...")
    for _ in range(10):
        reading = sensor.read()

        print(f"Temperature: {reading['temperature_c']:.2f} °C")
        print(f"Humidity:    {reading['humidity_percent']:.2f} %")
        print(f"Pressure:    {reading['pressure_hpa']:.2f} hPa")
        print()

        sleep(1)


if __name__ == "__main__":
    main()