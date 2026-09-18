import time

from subsystems.aqs.display.lcd import LCDDisplay


def main():
    print("LCD Diagnostic")
    print("--------------")

    print("Initialising display...")
    lcd = LCDDisplay()
    print("Initialisation successful.")

    colours = {
        "RED": (255, 0, 0),
        "GREEN": (0, 255, 0),
        "BLUE": (0, 0, 255),
        "WHITE": (255, 255, 255),
        "BLACK": (0, 0, 0),
    }

    print("Testing colour fills...")

    for name, colour in colours.items():
        print(f"Displaying {name}...")
        lcd.fill(colour)
        time.sleep(1)

    print("Testing text...")
    lcd.show_text([
        "LCD TEST",
        "Enviro+ OK",
        "AQS",
    ])

    time.sleep(3)

    print("LCD diagnostic complete.")


if __name__ == "__main__":
    main()