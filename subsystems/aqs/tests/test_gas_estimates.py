import importlib.util
import math
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

# Load the pure estimator without the AQS package's eager hardware imports.
SENSORS = Path(__file__).resolve().parents[1] / "sensors"
spec = importlib.util.spec_from_file_location(
    "gas_estimates_under_test", SENSORS / "gas_estimates.py"
)
gas_estimates = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gas_estimates)
CURVE_FITS = gas_estimates.CURVE_FITS
CURVE_POINTS = gas_estimates.CURVE_POINTS
GasEstimator = gas_estimates.GasEstimator
estimate_channel = gas_estimates.estimate_channel
fit_curve = gas_estimates.fit_curve
format_gas_estimates = gas_estimates.format_gas_estimates


class GasEstimateTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.estimator = GasEstimator(clock=lambda: self.now)
        self.resistances = {"reducing_ohms": 120000, "oxidising_ohms": 8000, "nh3_ohms": 60000}

    def calibrate(self):
        self.now = 120.0
        for _ in range(GasEstimator.BASELINE_SAMPLES):
            result = self.estimator.update(self.resistances)
            self.now += GasEstimator.SAMPLE_INTERVAL_S
        return result

    def test_known_power_law_fit_and_inverse(self):
        slope, intercept = fit_curve(((1, 10), (10, 1), (100, 0.1)))
        self.assertAlmostEqual(slope, -1)
        self.assertAlmostEqual(intercept, 1)
        for channel in CURVE_POINTS:
            slope, intercept = CURVE_FITS[channel]
            minimum, maximum = CURVE_POINTS[channel][1][0][0], CURVE_POINTS[channel][1][-1][0]
            ppm = math.sqrt(minimum * maximum)
            ratio = 10 ** (slope * math.log10(ppm) + intercept)
            result = estimate_channel(channel, 10000 * ratio, 10000)
            self.assertAlmostEqual(result["estimated_ppm"], ppm)

    def test_warmup_boundary_and_minimum_baseline_spacing(self):
        self.now = 119.999
        result = self.estimator.update(self.resistances)
        self.assertEqual(result["status"], "warming up")
        self.assertEqual(result["baseline_samples"], 0)
        self.now = 120
        result = self.estimator.update(self.resistances)
        self.assertEqual(result["status"], "capturing R0")
        for _ in range(50):
            result = self.estimator.update(self.resistances)
        self.assertEqual(result["baseline_samples"], 1)
        self.assertIsNone(self.estimator.r0)

    def test_fitted_ratios_stay_close_to_datasheet_samples(self):
        for channel, (_, points) in CURVE_POINTS.items():
            slope, intercept = CURVE_FITS[channel]
            for ppm, source_ratio in points:
                fitted_ratio = 10 ** (slope * math.log10(ppm) + intercept)
                self.assertLess(abs(fitted_ratio / source_ratio - 1), 0.05)

    def test_baseline_is_average_and_remains_fixed(self):
        self.now = 120
        for index in range(20):
            sample = {key: value * (1 + index / 100) for key, value in self.resistances.items()}
            result = self.estimator.update(sample)
            self.now += 0.5
        self.assertEqual(result["status"], "ready")
        baseline = self.estimator.r0.copy()
        for channel, value in baseline.items():
            self.assertAlmostEqual(value, self.resistances[f"{channel}_ohms"] * 1.095)
        self.estimator.update(self.resistances)
        self.assertEqual(self.estimator.r0, baseline)

    def test_invalid_values_do_not_contaminate_r0(self):
        self.now = 120
        for invalid in (0, -1, math.nan, math.inf, None):
            readings = {**self.resistances, "reducing_ohms": invalid}
            result = self.estimator.update(readings)
            self.now += 1
            self.assertEqual(result["baseline_samples"], 0)
            self.assertIsNone(result["channels"]["reducing"]["estimated_ppm"])
        self.assertIsNone(self.estimator.r0)

    def test_range_direction_and_invalid_readings_after_calibration(self):
        self.calibrate()
        for channel in CURVE_POINTS:
            for ratio in (1e-100, 1e100):
                result = estimate_channel(channel, ratio * 10000, 10000)
                self.assertIsNone(result["estimated_ppm"])
                self.assertIn(result["status"], ("below fitted range", "above fitted range"))
            result = estimate_channel(channel, 0, 10000)
            self.assertEqual(result["status"], "invalid resistance")
        self.assertEqual(estimate_channel("oxidising", 1e6, 10000)["status"], "above fitted range")
        self.assertEqual(estimate_channel("reducing", 1e6, 10000)["status"], "below fitted range")

    def test_format_explicitly_labels_estimates_and_warmup(self):
        result = self.estimator.update(self.resistances)
        self.assertIn("warming up", format_gas_estimates(result))
        result = self.calibrate()
        text = format_gas_estimates(result)
        self.assertIn("CO estimated:", text)
        self.assertIn("NO2 estimated:", text)
        self.assertIn("NH3 estimated:", text)
        self.assertIn("Rs/R0", text)

    def test_sensor_keeps_existing_resistance_values(self):
        enviroplus = ModuleType("enviroplus")
        enviroplus.gas = SimpleNamespace(
            setup=lambda: None, available=lambda: True,
            read_all=lambda: SimpleNamespace(oxidising=8000.5, reducing=120000.25, nh3=60000.75),
        )
        with patch.dict(sys.modules, {
            "enviroplus": enviroplus,
            "subsystems.aqs.sensors.gas_estimates": gas_estimates,
        }):
            spec = importlib.util.spec_from_file_location(
                "sensor_under_test", SENSORS / "mics6814_sensor.py"
            )
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            readings = module.MiCS6814Sensor().read()
        self.assertEqual(readings["oxidising_ohms"], 8000.5)
        self.assertEqual(readings["reducing_ohms"], 120000.25)
        self.assertEqual(readings["nh3_ohms"], 60000.75)
        self.assertEqual(readings["gas_estimates"]["status"], "warming up")

    def test_invalid_channel_during_baseline_preserves_previous_samples(self):
        self.now = 120
        self.estimator.update(self.resistances)
        self.now += 0.5
        invalid = {**self.resistances, "nh3_ohms": None}
        result = self.estimator.update(invalid)
        self.assertEqual(result["status"], "waiting for valid R0 readings")
        self.assertEqual(result["baseline_samples"], 1)
        for _ in range(19):
            self.now += 0.5
            result = self.estimator.update(self.resistances)
        self.assertEqual(result["status"], "ready")
        for channel, value in self.estimator.r0.items():
            self.assertEqual(value, self.resistances[f"{channel}_ohms"])

    def test_one_invalid_channel_after_calibration_does_not_invalidate_others(self):
        self.calibrate()
        baseline = self.estimator.r0.copy()
        result = self.estimator.update({**self.resistances, "oxidising_ohms": None})
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["channels"]["oxidising"]["status"], "invalid resistance")
        self.assertIsNone(result["channels"]["oxidising"]["estimated_ppm"])
        self.assertEqual(result["channels"]["reducing"]["status"], "estimated")
        self.assertEqual(self.estimator.r0, baseline)

    def test_output_mutation_cannot_change_calibration(self):
        result = self.calibrate()
        baseline = self.estimator.r0.copy()
        result["channels"]["reducing"]["r0_ohms"] = 1
        result["channels"].clear()
        self.assertEqual(self.estimator.r0, baseline)
        self.assertEqual(len(self.estimator.update(self.resistances)["channels"]), 3)

    def test_fitted_range_boundaries_and_nearby_values(self):
        for channel, (_, points) in CURVE_POINTS.items():
            slope, intercept = CURVE_FITS[channel]
            for endpoint, outside in ((points[0][0], "below fitted range"),
                                      (points[-1][0], "above fitted range")):
                for baseline in (1, 8000, 10000, 60000, 120000):
                    for factor in (0.999999, 1.0, 1.000001):
                        ppm = endpoint * factor
                        resistance = baseline * 10 ** (slope * math.log10(ppm) + intercept)
                        result = estimate_channel(channel, resistance, baseline)
                        with self.subTest(channel=channel, endpoint=endpoint,
                                          baseline=baseline, factor=factor):
                            if factor == 1.0:
                                self.assertEqual(result["status"], "estimated")
                                self.assertAlmostEqual(result["estimated_ppm"], endpoint)
                            elif ppm < points[0][0] or ppm > points[-1][0]:
                                self.assertEqual(result["status"], outside)
                                self.assertIsNone(result["estimated_ppm"])
                            else:
                                self.assertEqual(result["status"], "estimated")
                            if result["estimated_ppm"] is not None:
                                self.assertGreaterEqual(result["estimated_ppm"], result["min_ppm"])
                                self.assertLessEqual(result["estimated_ppm"], result["max_ppm"])


class GasLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.gas = SimpleNamespace(
            setup=Mock(), available=Mock(return_value=True), cleanup=Mock()
        )
        enviroplus = ModuleType("enviroplus")
        enviroplus.gas = self.gas
        with patch.dict(sys.modules, {
            "enviroplus": enviroplus,
            "subsystems.aqs.sensors.gas_estimates": gas_estimates,
        }):
            spec = importlib.util.spec_from_file_location(
                "sensor_lifecycle_under_test", SENSORS / "mics6814_sensor.py"
            )
            self.module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(self.module)

    def test_unavailable_sensor_cleans_up_after_setup(self):
        self.gas.available.return_value = False
        with self.assertRaisesRegex(RuntimeError, "not connected"):
            self.module.MiCS6814Sensor()
        self.gas.cleanup.assert_called_once()

    def test_interrupted_setup_preserves_error_and_attempts_cleanup(self):
        self.gas.setup.side_effect = KeyboardInterrupt
        self.gas.cleanup.side_effect = OSError("cleanup failed")
        with patch("builtins.print"):
            with self.assertRaises(KeyboardInterrupt):
                self.module.MiCS6814Sensor()
        self.gas.cleanup.assert_called_once()

    def test_close_retries_failure_and_is_idempotent_after_success(self):
        sensor = self.module.MiCS6814Sensor()
        self.gas.cleanup.side_effect = [OSError("cleanup failed"), None]
        with self.assertRaises(OSError):
            sensor.close()
        sensor.close()
        sensor.close()
        self.assertEqual(self.gas.cleanup.call_count, 2)


if __name__ == "__main__":
    unittest.main()
