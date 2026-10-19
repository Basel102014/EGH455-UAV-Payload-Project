import math
import threading
import time
import unittest
from unittest.mock import patch

from hardware_free_support import SimulatedAqs


class ThreadedAqsTests(unittest.TestCase):
    def setUp(self):
        self.print_patch = patch("builtins.print")
        self.print_patch.start()
        self.addCleanup(self.print_patch.stop)
        self.env = SimulatedAqs()
        self.addCleanup(self.env.close)
        self.aqs = self.env.aqs
        self.aqs.start()

    def wait_for(self, predicate, description, timeout=3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.assertTrue(self.aqs._sensor_thread.is_alive(), "Sensor worker exited")
            self.assertTrue(self.aqs._display_thread.is_alive(), "Display worker exited")
            data = self.env.state.latest()
            if predicate(data):
                return data
            time.sleep(0.002)
        self.fail(f"Timed out: {description}; state={self.env.state.latest()!r}")

    def calibrate(self):
        self.wait_for(lambda d: d.get("gas_estimates", {}).get("status") == "warming up",
                      "initial warmup")
        estimator = self.aqs.mics6814.estimator
        for index in range(estimator.BASELINE_SAMPLES):
            self.env.clock.set(estimator.WARMUP_S + index * estimator.SAMPLE_INTERVAL_S)
            data = self.wait_for(
                lambda d: d.get("gas_estimates", {}).get("baseline_samples", 0) == index + 1,
                f"baseline sample {index + 1}",
            )
        self.assertEqual(data["gas_estimates"]["status"], "ready")
        return data

    def expose_known_equivalents(self):
        readings, expected = {}, {}
        for channel, (_, points) in self.env.estimates.CURVE_POINTS.items():
            ppm = math.sqrt(points[0][0] * points[-1][0])
            slope, intercept = self.env.estimates.CURVE_FITS[channel]
            readings[channel] = self.aqs.mics6814.estimator.r0[channel] * (
                10 ** (slope * math.log10(ppm) + intercept)
            )
            expected[channel] = ppm
        self.env.gas.set_readings(readings)
        data = self.wait_for(
            lambda d: all(
                math.isclose(c.get("estimated_ppm") or 0, expected[name], rel_tol=1e-8)
                for name, c in d.get("gas_estimates", {}).get("channels", {}).items()
            ) and len(d.get("gas_estimates", {}).get("channels", {})) == 3,
            "known gas equivalents",
        )
        for channel, ppm in expected.items():
            self.assertAlmostEqual(data["gas_estimates"]["channels"][channel]["estimated_ppm"], ppm)
            self.assertEqual(data[f"{channel}_ohms"], readings[channel])
        return data

    def test_warmup_baseline_ppm_and_real_lcd_rendering(self):
        data = self.calibrate()
        self.assertEqual(data["gas_estimates"]["baseline_samples_required"], 20)
        self.assertEqual(self.aqs.mics6814.estimator.r0,
                         {"reducing": 120000.0, "oxidising": 8000.0, "nh3": 60000.0})
        self.expose_known_equivalents()
        count = self.env.display.snapshot()[0]
        self.env.state.set_page("camera")
        self.wait_for(lambda d: self.aqs.current_page == "camera"
                      and self.env.display.snapshot()[0] > count, "camera page rendering")
        image = self.env.display.snapshot()[2]
        self.assertEqual(image.size, (160, 80))
        self.assertIsNotNone(image.getbbox())

    def test_repeated_faults_recover_without_losing_r0_or_threads(self):
        self.calibrate()
        good = self.expose_known_equivalents()
        original_r0 = self.aqs.mics6814.estimator.r0.copy()
        for cycle in range(10):
            with self.subTest(cycle=cycle):
                count = self.env.display.snapshot()[0]
                self.env.gas.fault.set()
                failed = self.wait_for(lambda d: d.get("sensor_status") == "error", "gas failure")
                timestamp = failed["timestamp"]
                attempt = failed["sensor_last_attempt_timestamp"]
                retried = self.wait_for(
                    lambda d: d.get("sensor_status") == "error"
                    and d["sensor_last_attempt_timestamp"] > attempt
                    and self.env.display.snapshot()[0] > count, "retry with live LCD",
                )
                self.assertGreaterEqual(timestamp, good["timestamp"])
                self.assertEqual(retried["timestamp"], timestamp)
                for channel, values in retried["gas_estimates"]["channels"].items():
                    self.assertIsNone(values["estimated_ppm"])
                    self.assertEqual(values["status"], "sensor error")
                    self.assertEqual(values["r0_ohms"], original_r0[channel])
                self.env.state.set_page("camera" if cycle % 2 == 0 else "ip")
                self.env.gas.fault.clear()
                good = self.wait_for(lambda d: d.get("sensor_status") == "running"
                                     and d["timestamp"] > timestamp, "sensor recovery")
                self.assertEqual(self.aqs.mics6814.estimator.r0, original_r0)
                self.assertTrue(all(c["estimated_ppm"] is not None
                                    for c in good["gas_estimates"]["channels"].values()))

                failures = self.env.display.snapshot()[1]
                self.env.display.fault.set()
                self.wait_for(lambda d: self.env.display.snapshot()[1] >= failures + 2
                              and d["timestamp"] > good["timestamp"], "LCD retries with live sensors")
                count = self.env.display.snapshot()[0]
                self.env.display.fault.clear()
                self.wait_for(lambda d: self.env.display.snapshot()[0] > count, "LCD recovery")
        self.assertTrue(self.aqs.stop())
        self.assertFalse(self.aqs._sensor_thread.is_alive())
        self.assertFalse(self.aqs._display_thread.is_alive())
        self.env.gas.cleanup.assert_called_once()
        self.assertTrue(self.aqs.stop())
        self.env.gas.cleanup.assert_called_once()

    def test_failure_during_baseline_retains_samples_and_resumes(self):
        self.env.clock.set(120)
        self.wait_for(lambda d: d.get("gas_estimates", {}).get("baseline_samples") == 1,
                      "first baseline sample")
        self.env.gas.fault.set()
        self.wait_for(lambda d: d.get("sensor_status") == "error", "baseline read failure")
        self.env.clock.set(125)
        self.env.gas.fault.clear()
        data = self.wait_for(lambda d: d.get("sensor_status") == "running"
                             and d["gas_estimates"]["baseline_samples"] == 2,
                             "baseline resumes")
        self.assertEqual(data["gas_estimates"]["status"], "capturing R0")
        self.assertIsNone(self.aqs.mics6814.estimator.r0)

    def test_web_page_request_wins_over_held_proximity_gesture(self):
        self.env.ltr.read.return_value = {"light_lux": 100.0, "proximity": 1500}
        self.wait_for(lambda d: self.aqs.current_page == "camera", "first gesture")
        self.env.state.set_page("ip")
        self.wait_for(lambda d: self.aqs.current_page == "ip", "web page request")
        count = self.env.display.snapshot()[0]
        self.wait_for(lambda d: self.env.display.snapshot()[0] >= count + 3, "held gesture")
        self.assertEqual(self.aqs.current_page, "ip")
        self.env.ltr.read.return_value = {"light_lux": 100.0, "proximity": 0}
        self.wait_for(lambda d: not self.aqs._proximity_active, "gesture release")
        self.env.ltr.read.return_value = {"light_lux": 100.0, "proximity": 1500}
        self.wait_for(lambda d: self.aqs.current_page == "camera", "new gesture")

    def test_shutdown_interrupts_long_retry_wait(self):
        self.aqs.RETRY_INTERVAL_S = 60.0
        self.env.gas.fault.set()
        self.wait_for(lambda d: d.get("sensor_status") == "error", "sensor retry")
        self.assertTrue(self.aqs.stop(timeout=1.0))
        self.assertFalse(self.aqs._sensor_thread.is_alive())
        self.assertFalse(self.aqs._display_thread.is_alive())

    def test_blocked_driver_defers_cleanup_until_worker_returns(self):
        entered, release = threading.Event(), threading.Event()
        original_read = self.env.gas.read_all

        def blocked_read():
            entered.set()
            if not release.wait(timeout=5.0):
                raise TimeoutError("Test did not release fake driver")
            return original_read()

        with patch.object(self.env.gas, "read_all", side_effect=blocked_read):
            try:
                self.assertTrue(entered.wait(timeout=3.0), "Worker did not enter fake driver")
                self.assertFalse(self.aqs.stop(timeout=0))
                self.env.gas.cleanup.assert_not_called()
                self.assertFalse(self.aqs._lcd_cleared)
            finally:
                release.set()
                self.assertTrue(self.aqs.stop(timeout=2.0))
        self.env.gas.cleanup.assert_called_once()


if __name__ == "__main__":
    unittest.main()
