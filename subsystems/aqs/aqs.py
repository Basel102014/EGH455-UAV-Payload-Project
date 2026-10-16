import copy
import socket
import threading
import time
from pathlib import Path

import numpy as np
from PIL import Image

from shared.state import aqs as aqs_state
from shared.state import taip

from subsystems.aqs.sensors.bme280_sensor import BME280Sensor
from subsystems.aqs.sensors.ltr559_sensor import LTR559Sensor
from subsystems.aqs.sensors.mics6814_sensor import MiCS6814Sensor
from subsystems.aqs.sensors.gas_estimates import format_gas_estimates
from subsystems.aqs.display.lcd import LCDDisplay


class AirQualitySubsystem:
    PAGE_IP = "ip"
    PAGE_CAMERA = "camera"

    PAGES = [
        PAGE_IP,
        PAGE_CAMERA,
    ]

    PROXIMITY_TRIGGER = 1000
    PROXIMITY_RELEASE = 500
    UPDATE_INTERVAL_SENSOR_S = 0.5
    UPDATE_INTERVAL_DISPLAY_S = 0.1
    RETRY_INTERVAL_S = 1.0
    SENSOR_STALE_AFTER_S = 4.0
    TEMP_REFERENCE_CPU_C = 50.0
    TEMP_CORRECTION_A = 0.493
    TEMP_CORRECTION_B = 12.745
    TEMP_CPU_SMOOTHING = 0.05

    def __init__(self):
        self.mics6814 = None
        self.lcd = None
        self._gas_closed = False
        self._lcd_cleared = False
        self._last_sensor_data = {}

        self._proximity_active = False
        self.current_page = self.PAGE_IP
        self.ip_address = self.get_ip_address()
        
        self._smoothed_cpu_temp = None

        self._stop = threading.Event()
        self._sensor_thread = threading.Thread(
            target=self._run_sensor,
            name="aqsSensor",
            daemon=True,
        )
        self._display_thread = threading.Thread(
            target=self._run_display,
            name="aqsDisplay",
            daemon=True,
        )

        try:
            self.bme280 = BME280Sensor()
            self.ltr559 = LTR559Sensor()
            self.mics6814 = MiCS6814Sensor()
            self.lcd = LCDDisplay()
        except BaseException:
            self._cleanup_hardware()
            raise

    # ------------------------------------------------------------------
    # Lifecycle

    def start(self):
        """Start the AQS background threads."""
        self._sensor_thread.start()
        self._display_thread.start()
        print("[AQS] Started background threads.")

    def stop(self, timeout=5.0):
        """Stop polling before cleaning up hardware; return whether it finished."""
        self._stop.set()
        for thread in (self._sensor_thread, self._display_thread):
            if thread.ident is not None:
                thread.join(timeout)
        if any(t.is_alive() for t in (self._sensor_thread, self._display_thread)):
            print("[AQS] Stop timed out; polling is active and hardware is not cleaned up.")
            return False
        cleaned = self._cleanup_hardware()
        print("[AQS] Stopped background threads.")
        return cleaned

    def _cleanup_hardware(self):
        """Attempt both cleanups even if one hardware driver fails."""
        cleaned = True
        if self.mics6814 is not None and not self._gas_closed:
            try:
                self.mics6814.close()
                self._gas_closed = True
            except Exception as exc:
                cleaned = False
                print(f"[AQS] Gas cleanup failed: {exc!r}")
        if self.lcd is not None and not self._lcd_cleared:
            try:
                self.lcd.clear()
                self._lcd_cleared = True
            except Exception as exc:
                cleaned = False
                print(f"[AQS] LCD cleanup failed: {exc!r}")
        return cleaned

    def _run_sensor(self):
        """Continuously read sensors and publish state."""
        previous_error = None
        while not self._stop.is_set():
            try:
                sensor_data = self.read()
                sensor_data["timestamp"] = time.time()
                sensor_data["sensor_status"] = "running"
                sensor_data["sensor_error"] = None
                sensor_data["sensor_last_attempt_timestamp"] = (
                    sensor_data["timestamp"]
                )
                print(
                    f"[AQS] Sensor readings: "
                    f"Env: {sensor_data['temperature_c']:.2f} C "
                    f"(Raw: {sensor_data['temperature_raw_c']:.2f} C, "
                    f"Offset: {sensor_data['temperature_offset_c']:.2f} C) | "
                    f"H: {sensor_data['humidity_percent']:.2f} % | "
                    f"P: {sensor_data['pressure_hpa']:.2f} hPa | "
                    f"Light: {sensor_data['light_lux']:.2f} lux | "
                    f"Proximity: {sensor_data['proximity']}\n"
                    f"[AQS] OX: {sensor_data['oxidising_ohms'] / 1000:.2f} kOhm | "
                    f"RED: {sensor_data['reducing_ohms'] / 1000:.2f} kOhm | "
                    f"NH3: {sensor_data['nh3_ohms'] / 1000:.2f} kOhm\n"
                    f"[AQS] {format_gas_estimates(sensor_data['gas_estimates'])}"
                )
                self._last_sensor_data = sensor_data.copy()
                aqs_state.publish(sensor_data)
            except Exception as exc:
                error = repr(exc)
                if error != previous_error:
                    print(f"[AQS] Sensor read failed: {error}; retrying.")
                previous_error = error
                # Preserve the last successful measurement time on failed reads.
                sensor_data = copy.deepcopy(self._last_sensor_data)
                sensor_data.update(
                    sensor_status="error",
                    sensor_error=error,
                    sensor_last_attempt_timestamp=time.time(),
                )
                estimates = sensor_data.get("gas_estimates")
                if estimates is not None:
                    estimates["status"] = "sensor error"
                    for channel in estimates["channels"].values():
                        channel["estimated_ppm"] = None
                        channel["status"] = "sensor error"
                aqs_state.publish(sensor_data)
                self._stop.wait(self.RETRY_INTERVAL_S)
                continue

            if previous_error is not None:
                print("[AQS] Sensor reads recovered.")
                previous_error = None

            self._stop.wait(self.UPDATE_INTERVAL_SENSOR_S)
            
    def _run_display(self):
        previous_error = None
        while not self._stop.is_set():
            try:
                sensor_data = aqs_state.latest()
                fresh = self._sensor_data_is_fresh(sensor_data)
                requested_page = aqs_state.consume_page_request()

                if requested_page is not None:
                    try:
                        self.set_page(requested_page)
                    except ValueError as exc:
                        print(f"[AQS] Ignoring invalid page request: {exc}")

                    # A fresh active gesture cannot override the web request.
                    if (
                        fresh
                        and sensor_data.get("proximity", 0) >= self.PROXIMITY_TRIGGER
                    ):
                        self._proximity_active = True

                elif fresh:
                    self.handle_proximity(sensor_data.get("proximity", 0))

                camera_image = taip.lcd_image()

                self.update_display(
                    sensor_data=sensor_data,
                    camera_image=camera_image,
                )
            except Exception as exc:
                error = repr(exc)
                if error != previous_error:
                    print(f"[AQS] Display update failed: {error}; retrying.")
                previous_error = error
                self._stop.wait(self.RETRY_INTERVAL_S)
                continue

            if previous_error is not None:
                print("[AQS] Display updates recovered.")
                previous_error = None
            
            self._stop.wait(self.UPDATE_INTERVAL_DISPLAY_S)

    # Sensors

    @classmethod
    def _sensor_data_is_fresh(cls, sensor_data):
        if not sensor_data or sensor_data.get("sensor_status") == "error":
            return False
        timestamp = sensor_data.get("timestamp")
        # Direct read() callers supply an immediate sample without a timestamp.
        return (
            timestamp is None
            or 0 <= time.time() - timestamp <= cls.SENSOR_STALE_AFTER_S
        )

    def read(self):
        """Return the latest readings from all AQS sensors."""
        readings = {}

        readings.update(self.bme280.read())
        readings.update(self.ltr559.read())
        readings.update(self.mics6814.read())

        cpu_temp = self.get_pi_temperature()
        readings["pi_temperature_c"] = cpu_temp

        raw_temp = readings["temperature_c"]
        readings["temperature_raw_c"] = raw_temp

        if cpu_temp is not None:
            # moving average of CPU temperature
            if self._smoothed_cpu_temp is None:
                self._smoothed_cpu_temp = cpu_temp
            else:
                alpha = self.TEMP_CPU_SMOOTHING
                self._smoothed_cpu_temp = (
                    alpha * cpu_temp
                    + (1.0 - alpha) * self._smoothed_cpu_temp
                )

            # temp correction based on cpu temp
            offset = (
                self.TEMP_CORRECTION_A
                * (self._smoothed_cpu_temp - self.TEMP_REFERENCE_CPU_C)
                + self.TEMP_CORRECTION_B
            )

            readings["temperature_c"] = raw_temp - offset
            readings["temperature_offset_c"] = offset
        else:
            readings["temperature_offset_c"] = 0.0

        return readings

    @staticmethod
    def get_pi_temperature():
        """Read the Raspberry Pi CPU temperature in degrees Celsius."""
        try:
            value = Path(
                "/sys/class/thermal/thermal_zone0/temp"
            ).read_text()

            return float(value.strip()) / 1000.0

        except (OSError, ValueError):
            return None

    # Page control

    def handle_proximity(
        self,
        proximity,
        trigger=PROXIMITY_TRIGGER,
        release=PROXIMITY_RELEASE,
    ):
        """Switch page once per gesture and rearm when the hand moves away."""
        if not self._proximity_active and proximity >= trigger:
            self.next_page()
            self._proximity_active = True
            print(f"[AQS] Proximity triggered: {proximity} -> page {self.current_page}")

        elif self._proximity_active and proximity <= release:
            self._proximity_active = False
            print(f"[AQS] Proximity released: {proximity}")

    def set_page(self, page):
        """Select an LCD page."""
        if page not in self.PAGES:
            raise ValueError(f"Invalid LCD page: {page}")

        self.current_page = page
        print(f"[AQS] LCD page set to {self.current_page}")

    def next_page(self):
        """Cycle to the next LCD page."""
        index = self.PAGES.index(self.current_page)
        self.current_page = self.PAGES[
            (index + 1) % len(self.PAGES)
        ]
        print(f"[AQS] LCD page set to {self.current_page}")

    # Display

    def update_display(self, sensor_data=None, camera_image=None):
        """Refresh the currently selected LCD page."""
        if self.current_page == self.PAGE_IP:
            self.update_ip_address()
            self.lcd.show_ip_page(self.ip_address)
            return

        if self.current_page == self.PAGE_CAMERA:
            if sensor_data is None:
                sensor_data = self.read()

            image = self._prepare_camera_image(camera_image)
            fresh = self._sensor_data_is_fresh(sensor_data)

            self.lcd.show_camera_page(
                image=image,
                pi_temperature_c=sensor_data.get("pi_temperature_c") if fresh else None,
                temperature_c=sensor_data.get("temperature_c") if fresh else None,
            )

    def _prepare_camera_image(self, image):
        """Convert a camera image to an RGB PIL image for the LCD."""
        try:
            # IPS currently publishes a H x W x 3 RGB NumPy array.
            if isinstance(image, np.ndarray):
                if image.ndim != 3 or image.shape[2] != 3:
                    raise ValueError(
                        f"Invalid camera image shape: {image.shape}"
                    )

                image = Image.fromarray(
                    image.astype(np.uint8),
                    "RGB",
                )

            elif isinstance(image, Image.Image):
                image = image.convert("RGB")

            else:
                raise TypeError(
                    f"Unsupported camera image type: {type(image).__name__}"
                )

            # Protect the display code if another source supplies a
            # differently sized image in the future.
            if image.size != (160, 80):
                image = image.resize((160, 80))

            return image

        except (TypeError, ValueError) as exc:
            print(f"[AQS] Camera image unavailable: {exc}")
            return self.lcd.invalid_camera_image()

    # Network

    @staticmethod
    def get_ip_address():
        """Get the Pi's IP address on its default network route."""
        try:
            with socket.socket(
                socket.AF_INET,
                socket.SOCK_DGRAM,
            ) as sock:
                # Select a route without actually sending data.
                sock.connect(("8.8.8.8", 80))
                return sock.getsockname()[0]

        except OSError:
            return "Not connected"

    def update_ip_address(self):
        """Refresh the stored network IP address."""
        self.ip_address = self.get_ip_address()
