import st7735

from fonts.ttf import RobotoMedium as UserFont
from PIL import Image, ImageDraw, ImageFont, ImageOps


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
            "RGB", (self.width, self.height), color=(0, 0, 0)
        )
        self.draw = ImageDraw.Draw(self.image)

        self.font = ImageFont.truetype(UserFont, 14)
        self.small_font = ImageFont.truetype(UserFont, 11)

    def clear(self):
        """Clear the display."""
        self.fill((0, 0, 0))

    def fill(self, colour):
        """Fill the entire display with an RGB colour."""
        self.draw.rectangle(
            (0, 0, self.width, self.height), fill=colour
        )
        self.display.display(self.image)

    def show_text(self, lines):
        """Display one or more lines of text."""
        if isinstance(lines, str):
            lines = [lines]

        self.draw.rectangle(
            (0, 0, self.width, self.height), fill=(0, 0, 0)
        )

        for index, line in enumerate(lines):
            self.draw.text(
                (2, 2 + index * 16),
                str(line),
                font=self.font,
                fill=(255, 255, 255),
            )

        self.display.display(self.image)

    def show_ip_page(self, ip_address):
        """Display the payload's network IP address."""
        self.show_text(["PAYLOAD IP", ip_address])

    def show_camera_page(
        self, image=None, pi_temperature_c=None, temperature_c=None
    ):
        """Display a PIL camera image alongside Pi and Enviro temperatures."""
        self.draw.rectangle(
            (0, 0, self.width, self.height), fill=(0, 0, 0)
        )

        # Reserve 54 pixels on the right for temperature readings.
        camera_width = self.width - 54

        if image is not None:
            # Preserve aspect ratio without cropping or stretching.
            frame = ImageOps.contain(
                image.convert("RGB"),
                (camera_width, self.height),
                method=Image.Resampling.LANCZOS,
            )

            x = (camera_width - frame.width) // 2
            y = (self.height - frame.height) // 2
            self.image.paste(frame, (x, y))
        else:
            self.draw.text(
                (2, 25),
                "Waiting for",
                font=self.small_font,
                fill=(255, 255, 255),
            )
            self.draw.text(
                (2, 40),
                "camera",
                font=self.small_font,
                fill=(255, 255, 255),
            )

        self.draw.line(
            (camera_width, 0, camera_width, self.height - 1),
            fill=(80, 80, 80),
        )

        x = camera_width + 3

        for label, value, y in [
            ("Pi", pi_temperature_c, 3),
            ("Env", temperature_c, 43),
        ]:
            text = "--" if value is None else f"{value:.1f}°C"

            self.draw.text(
                (x, y),
                label,
                font=self.small_font,
                fill=(255, 255, 255),
            )
            self.draw.text(
                (x, y + 15),
                text,
                font=self.small_font,
                fill=(255, 255, 255),
            )

        self.display.display(self.image)
        
    def invalid_camera_image(self):
        image = Image.new("RGB", (160, 80))
        draw = ImageDraw.Draw(image)

        draw.text(
            (80, 40),
            "NO CAMERA\nIMAGE",
            anchor="mm",
            align="center",
        )

        return image
