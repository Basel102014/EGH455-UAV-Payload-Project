import time

from enviroplus import gas
from PIL import Image, ImageDraw

from subsystems.aqs.aqs import AirQualitySubsystem
from subsystems.aqs.sensors.gas_estimates import format_gas_estimates


def make_camera_image(step=0):
    """Create a 4:3 test frame with a moving simulated detection box."""
    width, height = 320, 240
    image = Image.new("RGB", (width, height), "black")
    draw = ImageDraw.Draw(image)

    colours = ["red", "green", "blue", "white"]
    for index, colour in enumerate(colours):
        left = index * width // len(colours)
        right = (index + 1) * width // len(colours) - 1
        draw.rectangle(
            (left, 0, right, height - 1),
            fill=colour,
        )

    draw.rectangle((0, 0, width - 1, 30), fill="black")
    draw.text((10, 10), "CAMERA TEST - SIMULATED", fill="white")

    left = 10 + step % 220
    draw.rectangle(
        (left, 70, left + 80, 180),
        outline="yellow",
        width=6,
    )

    return image


def print_readings(data):
    pi_temperature = data.get("pi_temperature_c")
    pi_text = (
        "Unavailable"
        if pi_temperature is None
        else f"{pi_temperature:.2f} C"
    )

    print(
        f"Pi: {pi_text} | "
        f"Env: {data['temperature_c']:.2f} C | "
        f"H: {data['humidity_percent']:.2f} % | "
        f"P: {data['pressure_hpa']:.2f} hPa | "
        f"Light: {data['light_lux']:.2f} lux | "
        f"Proximity: {data['proximity']}"
    )
    print(
        f"OX: {data['oxidising_ohms'] / 1000:.2f} kOhm | "
        f"RED: {data['reducing_ohms'] / 1000:.2f} kOhm | "
        f"NH3: {data['nh3_ohms'] / 1000:.2f} kOhm"
    )
    print(format_gas_estimates(data["gas_estimates"]))


def check_page_functions(aqs):
    """Check page selection, rejection and wraparound."""
    assert aqs.current_page == aqs.PAGE_IP
    print("PASS: starts on IP page")

    for page in aqs.PAGES:
        aqs.set_page(page)
        assert aqs.current_page == page
    print("PASS: set_page selects every page")

    previous = aqs.current_page
    try:
        aqs.set_page("invalid")
    except ValueError:
        assert aqs.current_page == previous
    else:
        raise AssertionError("Invalid page was accepted")
    print("PASS: invalid page rejected without changing page")

    aqs.set_page(aqs.PAGE_IP)
    for expected in [aqs.PAGE_CAMERA, aqs.PAGE_IP]:
        aqs.next_page()
        assert aqs.current_page == expected
    print("PASS: next_page cycles and wraps")


def check_proximity_functions(aqs):
    """Check one switch per gesture using synthetic readings."""
    aqs.set_page(aqs.PAGE_IP)
    aqs.handle_proximity(0)

    aqs.handle_proximity(1500)
    assert aqs.current_page == aqs.PAGE_CAMERA

    aqs.handle_proximity(1500)
    assert aqs.current_page == aqs.PAGE_CAMERA
    print("PASS: holding a gesture does not switch repeatedly")

    aqs.handle_proximity(0)
    aqs.handle_proximity(1500)
    assert aqs.current_page == aqs.PAGE_IP
    print("PASS: releasing allows the next gesture")

    aqs.handle_proximity(0)
    aqs.set_page(aqs.PAGE_IP)


def main():
    print("AQS Integration Diagnostic")
    print("--------------------------")
    print("Initialising sensors and display...")

    aqs = None

    try:
        aqs = AirQualitySubsystem()

        check_page_functions(aqs)
        check_proximity_functions(aqs)

        data = aqs.read()
        print("\nInitial sensor readings:")
        print_readings(data)

        print("\nDisplaying IP page for 3 seconds...")
        aqs.set_page(aqs.PAGE_IP)
        aqs.update_display()
        time.sleep(3)

        print("Displaying camera placeholder and temperatures...")
        aqs.set_page(aqs.PAGE_CAMERA)
        aqs.update_display(sensor_data=aqs.read())
        time.sleep(3)

        print("Displaying camera test image and temperatures...")
        aqs.update_display(
            sensor_data=aqs.read(),
            camera_image=make_camera_image(),
        )
        time.sleep(3)

        print("\nLive test: move your hand near the proximity sensor.")
        print("Remove your hand between gestures.")
        print("Check IP -> camera/temperatures -> IP.")
        print("Check both temperatures fit and the yellow box moves.")
        print("The image and box are simulated, not actual detection.")
        print("Press Ctrl+C to stop.\n")

        aqs.set_page(aqs.PAGE_IP)
        started = time.monotonic()
        next_log = started

        while True:
            data = aqs.read()
            previous_page = aqs.current_page
            now = time.monotonic()

            aqs.handle_proximity(data["proximity"])
            aqs.update_display(
                sensor_data=data,
                camera_image=make_camera_image(
                    step=int((now - started) * 40)
                ),
            )

            if aqs.current_page != previous_page:
                print(f"Page changed: {aqs.current_page}")

            if now >= next_log:
                print(
                    f"\nElapsed: {now - started:.0f}s | "
                    f"Page: {aqs.current_page}"
                )
                print_readings(data)
                next_log = now + 2

            time.sleep(0.1)

    finally:
        try:
            gas.cleanup()
        finally:
            if aqs is not None:
                aqs.lcd.clear()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nDiagnostic stopped.")
