import importlib.util
from pathlib import Path
import sys
import threading
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from PIL import ImageFont


ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from shared.state import AqsState, TaipState


def load_file(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def stub_module(name, **attributes):
    module = ModuleType(name)
    module.__dict__.update(attributes)
    return module


class TestClock:
    def __init__(self):
        self._lock = threading.Lock()
        self._now = 0.0

    def __call__(self):
        with self._lock:
            return self._now

    def set(self, value):
        with self._lock:
            self._now = value


class FakeGas:
    def __init__(self):
        self.fault = threading.Event()
        self._lock = threading.Lock()
        self._readings = dict(reducing=120000.0, oxidising=8000.0, nh3=60000.0)
        self.setup = Mock()
        self.available = Mock(return_value=True)
        self.cleanup = Mock()

    def set_readings(self, readings):
        with self._lock:
            self._readings = dict(readings)

    def read_all(self):
        if self.fault.is_set():
            raise OSError("Simulated gas read failure")
        with self._lock:
            return SimpleNamespace(**self._readings)


class FakeDisplay:
    width = 160
    height = 80

    def __init__(self):
        self.fault = threading.Event()
        self._lock = threading.Lock()
        self._count = 0
        self._failures = 0
        self._image = None

    def begin(self):
        pass

    def display(self, image):
        with self._lock:
            if self.fault.is_set():
                self._failures += 1
                raise OSError("Simulated LCD write failure")
            self._image = image.copy()
            self._count += 1

    def snapshot(self):
        with self._lock:
            image = None if self._image is None else self._image.copy()
            return self._count, self._failures, image


def load_lcd(display):
    factory = Mock(return_value=display)
    with patch.dict(sys.modules, {
        "st7735": stub_module("st7735", ST7735=factory),
        "fonts": stub_module("fonts"),
        "fonts.ttf": stub_module("fonts.ttf", RobotoMedium=None),
    }):
        module = load_file("lcd_render_under_test", "subsystems/aqs/display/lcd.py")
    # Use Pillow's portable font without requiring the Roboto font package.
    module.ImageFont = SimpleNamespace(
        truetype=lambda unused, size: ImageFont.load_default(size=size)
    )
    return module, factory


class SimulatedAqs:
    def __init__(self):
        self.clock = TestClock()
        self.gas = FakeGas()
        self.display = FakeDisplay()
        self.estimates = load_file(
            "simulated_gas_estimates", "subsystems/aqs/sensors/gas_estimates.py"
        )
        with patch.dict(sys.modules, {
            "enviroplus": stub_module("enviroplus", gas=self.gas),
            "subsystems.aqs.sensors.gas_estimates": stub_module(
                "estimates", GasEstimator=lambda: self.estimates.GasEstimator(clock=self.clock)
            ),
        }):
            sensor = load_file("simulated_mics", "subsystems/aqs/sensors/mics6814_sensor.py")
        lcd_module, self.display_factory = load_lcd(self.display)
        self.ltr = Mock()
        self.ltr.read.return_value = {"light_lux": 100.0, "proximity": 0}
        bme = Mock()
        bme.read.return_value = {
            "temperature_c": 25.0, "humidity_percent": 50.0, "pressure_hpa": 1000.0
        }
        with patch.dict(sys.modules, {
            "subsystems.aqs.sensors.bme280_sensor": stub_module("bme", BME280Sensor=lambda: bme),
            "subsystems.aqs.sensors.ltr559_sensor": stub_module("ltr", LTR559Sensor=lambda: self.ltr),
            "subsystems.aqs.sensors.mics6814_sensor": sensor,
            "subsystems.aqs.sensors.gas_estimates": self.estimates,
            "subsystems.aqs.display.lcd": lcd_module,
        }):
            self.module = load_file("simulated_aqs", "subsystems/aqs/aqs.py")
        self.state = self.module.aqs_state = AqsState()
        self.camera = self.module.taip = TaipState()
        cls = self.module.AirQualitySubsystem
        cls.get_ip_address = staticmethod(lambda: "192.168.1.123")
        cls.get_pi_temperature = staticmethod(lambda: 45.0)
        cls.UPDATE_INTERVAL_SENSOR_S = 0.005
        cls.UPDATE_INTERVAL_DISPLAY_S = 0.005
        cls.RETRY_INTERVAL_S = 0.01
        self.aqs = cls()
        self.camera.publish_lcd(np.full((80, 160, 3), (20, 150, 60), dtype=np.uint8))

    def close(self):
        self.gas.fault.clear()
        self.display.fault.clear()
        if not self.aqs.stop(timeout=2.0):
            raise AssertionError("Simulated AQS did not shut down cleanly")
