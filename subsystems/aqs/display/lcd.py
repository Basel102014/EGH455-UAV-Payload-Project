import st7735

from fonts.ttf import RobotoMedium as UserFont
from PIL import Image, ImageDraw, ImageFont


class LCDDisplay:
    """Interface to the Enviro+ ST7735 LCD display."""

    def __init__(self):
        self.display = st7735.ST7735(
            port=0,
            cs=1,
            dc="GPIO9",
            backlight="GPIO12",
            rotation=270,
            spi_speed_hz=10_000_000,
        )

        self.display.begin()

        self.width = self.display.width
        self.height = self.display.height

        self.image = Image.new(
            "RGB",
            (self.width, self.height),
            color=(0, 0, 0),
        )

        self.draw = ImageDraw.Draw(self.image)
        self.font = ImageFont.truetype(UserFont, 14)

    def clear(self):
        """Clear the display."""
        self.fill((0, 0, 0))

    def fill(self, colour):
        """Fill the entire display with an RGB colour."""
        self.draw.rectangle(
            (0, 0, self.width, self.height),
            fill=colour,
        )

        self.display.display(self.image)

    def show_text(self, lines):
        """Display one or more lines of text."""

        if isinstance(lines, str):
            lines = [lines]

        self.draw.rectangle(
            (0, 0, self.width, self.height),
            fill=(0, 0, 0),
        )

        x = 2
        y = 2
        line_height = 16

        for line in lines:
            self.draw.text(
                (x, y),
                str(line),
                font=self.font,
                fill=(255, 255, 255),
            )

            y += line_height

        self.display.display(self.image)
        
    def show_sensor_page(self, data):
        self.show_text([
            f"T: {data['temperature_c']:.1f} C",
            f"H: {data['humidity_percent']:.1f} %",
            f"P: {data['pressure_hpa']:.1f} hPa",
            f"L: {data['light_lux']:.1f} lux",
            f"OX: {data['oxidising_ohms'] / 1000:.1f} kOhm",
            f"RED: {data['reducing_ohms'] / 1000:.1f} kOhm",
            f"NH3: {data['nh3_ohms'] / 1000:.1f} kOhm",
        ])

    def show_ip_page(self, ip_address):
        self.show_text([
            "PAYLOAD IP",
            ip_address,
        ])

    def show_camera_page(self, image):
        """Display an image supplied by the IPS subsystem."""
        image = image.resize((self.width, self.height))
        self.display.display(image)