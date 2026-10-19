import copy
import importlib.util
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from shared.state import AqsState, TaipState


def load_file(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def stub_module(name, **attributes):
    module = ModuleType(name)
    module.__dict__.update(attributes)
    return module


class LoopStop:
    """End a synchronous worker loop after a fixed number of waits."""
    def __init__(self, cycles):
        self.cycles = cycles
        self.waits = []
        self.stopped = False

    def is_set(self):
        return self.stopped

    def set(self):
        self.stopped = True

    def wait(self, delay):
        self.waits.append(delay)
        if len(self.waits) >= self.cycles:
            self.set()
        return self.stopped


def sample():
    return {
        "temperature_c": 25.0, "humidity_percent": 50.0,
        "pressure_hpa": 1000.0, "light_lux": 100.0, "proximity": 1500,
        "pi_temperature_c": 45.0,
        "oxidising_ohms": 8000.0, "reducing_ohms": 100000.0,
        "nh3_ohms": 60000.0,
        "gas_estimates": {
            "status": "ready", "channels": {
                "reducing": {"estimated_ppm": 10.0, "status": "estimated"}
            },
        },
    }


class AqsRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.gas = Mock()
        self.lcd = Mock()
        self.lcd_factory = Mock(return_value=self.lcd)
        modules = {
            "numpy": stub_module("numpy", ndarray=type("Array", (), {})),
            "PIL": stub_module("PIL", Image=SimpleNamespace(Image=type("Image", (), {}))),
            "subsystems.aqs.sensors.bme280_sensor": stub_module("bme", BME280Sensor=Mock()),
            "subsystems.aqs.sensors.ltr559_sensor": stub_module("ltr", LTR559Sensor=Mock()),
            "subsystems.aqs.sensors.mics6814_sensor": stub_module("mics", MiCS6814Sensor=Mock(return_value=self.gas)),
            "subsystems.aqs.sensors.gas_estimates": stub_module("estimates", format_gas_estimates=Mock(return_value="estimated gas")),
            "subsystems.aqs.display.lcd": stub_module("lcd", LCDDisplay=self.lcd_factory),
        }
        with patch.dict(sys.modules, modules):
            self.module = load_file("aqs_recovery_under_test", ROOT / "subsystems/aqs/aqs.py")
        self.module.aqs_state = AqsState()
        self.module.taip = TaipState()
        self.print_patch = patch("builtins.print")
        self.printed = self.print_patch.start()
        self.addCleanup(self.print_patch.stop)
        self.ip_patch = patch.object(self.module.AirQualitySubsystem, "get_ip_address", return_value="test-ip")
        self.ip_patch.start()
        self.addCleanup(self.ip_patch.stop)

    def make_aqs(self, cycles=1):
        aqs = self.module.AirQualitySubsystem()
        aqs._stop = LoopStop(cycles)
        return aqs

    def test_sensor_error_preserves_age_invalidates_ppm_and_recovers(self):
        aqs = self.make_aqs(cycles=3)
        aqs.read = Mock(side_effect=[sample(), OSError("I2C failed"), sample()])
        published = []
        original_publish = self.module.aqs_state.publish

        def capture(data):
            published.append(copy.deepcopy(data))
            original_publish(data)

        with patch.object(self.module.aqs_state, "publish", side_effect=capture):
            with patch.object(self.module.time, "time", side_effect=[100.0, 101.0, 102.0]):
                aqs._run_sensor()
        self.assertEqual([d["timestamp"] for d in published], [100.0, 100.0, 102.0])
        self.assertEqual([d["sensor_status"] for d in published], ["running", "error", "running"])
        failed = published[1]
        self.assertEqual(failed["sensor_last_attempt_timestamp"], 101.0)
        self.assertIn("I2C failed", failed["sensor_error"])
        self.assertIsNone(failed["gas_estimates"]["channels"]["reducing"]["estimated_ppm"])
        self.assertEqual(published[2]["gas_estimates"]["channels"]["reducing"]["estimated_ppm"], 10.0)
        self.assertEqual(aqs._stop.waits, [0.5, 1.0, 0.5])
        self.assertIsNone(published[2]["sensor_error"])

    def test_failure_before_first_read_does_not_invent_measurements(self):
        aqs = self.make_aqs()
        aqs.read = Mock(side_effect=OSError("offline"))
        aqs._run_sensor()
        data = self.module.aqs_state.latest()
        self.assertEqual(data["sensor_status"], "error")
        self.assertNotIn("timestamp", data)
        self.assertNotIn("reducing_ohms", data)

    def test_repeated_sensor_error_is_logged_once(self):
        aqs = self.make_aqs(cycles=2)
        aqs.read = Mock(side_effect=OSError("offline"))
        aqs._run_sensor()
        messages = [str(c.args[0]) for c in self.printed.call_args_list]
        self.assertEqual(sum("Sensor read failed" in m for m in messages), 1)

    def test_display_error_retries_and_recovers(self):
        aqs = self.make_aqs(cycles=2)
        self.module.aqs_state.publish(sample())
        aqs.update_display = Mock(side_effect=[OSError("SPI failed"), None])
        aqs._run_display()
        self.assertEqual(aqs.update_display.call_count, 2)
        self.assertEqual(aqs._stop.waits, [1.0, 0.1])
        self.assertTrue(any("Display updates recovered" in str(c) for c in self.printed.call_args_list))

    def test_stale_or_failed_proximity_does_not_switch_pages(self):
        for data in ({**sample(), "timestamp": 90.0}, {**sample(), "sensor_status": "error"}):
            with self.subTest(data=data):
                aqs = self.make_aqs()
                self.module.aqs_state.publish(data)
                aqs.handle_proximity = Mock()
                aqs.update_display = Mock()
                with patch.object(self.module.time, "time", return_value=100.0):
                    aqs._run_display()
                aqs.handle_proximity.assert_not_called()

    def test_stale_temperatures_are_hidden_on_camera_page(self):
        aqs = self.make_aqs()
        aqs.set_page(aqs.PAGE_CAMERA)
        aqs._prepare_camera_image = Mock(return_value="camera")
        with patch.object(self.module.time, "time", return_value=100.0):
            aqs.update_display(sensor_data={**sample(), "timestamp": 90.0})
        self.lcd.show_camera_page.assert_called_once_with(
            image="camera", pi_temperature_c=None, temperature_c=None
        )

    def test_direct_sensor_read_is_usable_by_hardware_diagnostic(self):
        self.assertTrue(self.module.AirQualitySubsystem._sensor_data_is_fresh(sample()))

    def test_stop_before_start_and_repeated_stop_clean_up_once(self):
        aqs = self.make_aqs()
        self.assertTrue(aqs.stop())
        self.assertTrue(aqs.stop())
        self.gas.close.assert_called_once()
        self.lcd.clear.assert_called_once()

    def test_cleanup_failure_still_clears_lcd_and_can_retry(self):
        aqs = self.make_aqs()
        self.gas.close.side_effect = [OSError("cleanup failed"), None]
        self.assertFalse(aqs.stop())
        self.lcd.clear.assert_called_once()
        self.assertTrue(aqs.stop())
        self.assertEqual(self.gas.close.call_count, 2)
        self.lcd.clear.assert_called_once()

    def test_active_worker_defers_cleanup_until_it_stops(self):
        aqs = self.make_aqs()
        aqs._sensor_thread = Mock(ident=1)
        aqs._sensor_thread.is_alive.return_value = True
        self.assertFalse(aqs.stop(timeout=0))
        self.gas.close.assert_not_called()
        self.lcd.clear.assert_not_called()
        aqs._sensor_thread.is_alive.return_value = False
        self.assertTrue(aqs.stop(timeout=0))
        self.gas.close.assert_called_once()

    def test_partial_initialisation_releases_gas_hardware(self):
        self.lcd_factory.side_effect = OSError("LCD unavailable")
        with self.assertRaisesRegex(OSError, "LCD unavailable"):
            self.module.AirQualitySubsystem()
        self.gas.close.assert_called_once()


class MainLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.aqs = Mock()
        self.ips = Mock()
        self.ips_factory = Mock(return_value=self.ips)
        self.web_start = Mock()
        modules = {
            "shared.config": stub_module("config", TAIP=SimpleNamespace(mock=False, mock_image=None)),
            "subsystems.ips": stub_module("ips", IPS=self.ips_factory),
            "subsystems.aqs": stub_module("aqs", AirQualitySubsystem=Mock(return_value=self.aqs)),
            "web": stub_module("web", start_server=self.web_start),
        }
        with patch.dict(sys.modules, modules):
            self.module = load_file("main_lifecycle_under_test", ROOT / "main.py")
        self.argv_patch = patch.object(sys, "argv", ["main.py"])
        self.argv_patch.start()
        self.addCleanup(self.argv_patch.stop)
        self.print_patch = patch("builtins.print")
        self.print_patch.start()
        self.addCleanup(self.print_patch.stop)

    def test_normal_interrupt_stops_both_subsystems(self):
        with patch.object(self.module.time, "sleep", side_effect=KeyboardInterrupt):
            self.module.main()
        self.web_start.assert_called_once_with()
        self.aqs.stop.assert_called_once()
        self.ips.stop.assert_called_once()

    def test_ips_initialisation_failure_releases_aqs(self):
        self.ips_factory.side_effect = RuntimeError("IPS init failed")
        with self.assertRaisesRegex(RuntimeError, "IPS init failed"):
            self.module.main()
        self.aqs.stop.assert_called_once()
        self.ips.stop.assert_not_called()

    def test_ips_start_failure_releases_aqs(self):
        self.ips.start.side_effect = RuntimeError("IPS start failed")
        with self.assertRaisesRegex(RuntimeError, "IPS start failed"):
            self.module.main()
        self.aqs.stop.assert_called_once()
        self.ips.stop.assert_not_called()

    def test_aqs_start_failure_stops_both_subsystems(self):
        self.aqs.start.side_effect = RuntimeError("AQS start failed")
        with self.assertRaisesRegex(RuntimeError, "AQS start failed"):
            self.module.main()
        self.aqs.stop.assert_called_once()
        self.ips.stop.assert_called_once()

    def test_one_stop_failure_does_not_skip_other_cleanup(self):
        self.ips.stop.side_effect = OSError("IPS stop failed")
        with patch.object(self.module.time, "sleep", side_effect=KeyboardInterrupt):
            with self.assertRaisesRegex(OSError, "IPS stop failed"):
                self.module.main()
        self.aqs.stop.assert_called_once()

    def test_web_start_failure_stops_both_subsystems(self):
        self.web_start.side_effect = RuntimeError("Web start failed")
        with self.assertRaisesRegex(RuntimeError, "Web start failed"):
            self.module.main()
        self.aqs.stop.assert_called_once()
        self.ips.stop.assert_called_once()

    def test_startup_and_cleanup_order(self):
        calls = Mock()
        calls.attach_mock(self.ips.start, "ips_start")
        calls.attach_mock(self.aqs.start, "aqs_start")
        calls.attach_mock(self.web_start, "web_start")
        calls.attach_mock(self.ips.stop, "ips_stop")
        calls.attach_mock(self.aqs.stop, "aqs_stop")
        with patch.object(self.module.time, "sleep", side_effect=KeyboardInterrupt):
            self.module.main()
        self.assertEqual([c[0] for c in calls.mock_calls],
                         ["ips_start", "aqs_start", "web_start", "ips_stop", "aqs_stop"])

    def test_mock_camera_argument_is_forwarded(self):
        with patch.object(sys, "argv", ["main.py", "--mock", "test-image.png"]):
            with patch.object(self.module.time, "sleep", side_effect=KeyboardInterrupt):
                self.module.main()
        self.assertTrue(self.module.TAIP.mock)
        self.assertEqual(self.module.TAIP.mock_image, "test-image.png")


if __name__ == "__main__":
    unittest.main()
