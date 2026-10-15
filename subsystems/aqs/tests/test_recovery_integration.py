import threading
import time

from shared.state import aqs as aqs_state
from subsystems.aqs.aqs import AirQualitySubsystem


class RecoveryProbe(AirQualitySubsystem):
    def __init__(self):
        self.sensor_fault = threading.Event()
        self.display_fault = threading.Event()
        self._probe_lock = threading.Lock()
        self._display_successes = 0
        self._display_failures = 0
        super().__init__()

    def read(self):
        if self.sensor_fault.is_set():
            raise OSError("Injected AQS integration sensor failure")
        return super().read()

    def update_display(self, sensor_data=None, camera_image=None):
        if self.display_fault.is_set():
            with self._probe_lock:
                self._display_failures += 1
            raise OSError("Injected AQS integration display failure")
        super().update_display(sensor_data=sensor_data, camera_image=camera_image)
        with self._probe_lock:
            self._display_successes += 1

    def display_counts(self):
        with self._probe_lock:
            return self._display_successes, self._display_failures


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def wait_for(probe, description, predicate, timeout=15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        require(
            probe._sensor_thread.is_alive() and probe._display_thread.is_alive(),
            "An AQS worker stopped during " + description,
        )
        data = aqs_state.latest()
        if predicate(data):
            return data
        time.sleep(0.05)
    raise TimeoutError("Timed out waiting for " + description + "; latest state: " + repr(aqs_state.latest()))


def baselines(data):
    return {
        name: channel["r0_ohms"]
        for name, channel in data["gas_estimates"]["channels"].items()
    }


def main():
    print("AQS hardware recovery integration diagnostic")
    print("Run this alone with main.py stopped. Keep the sensor in clean reference air.")
    probe = RecoveryProbe()
    stopped = False
    try:
        probe.start()
        wait_for(probe, "initial sensor and LCD updates", lambda d:
                 d.get("sensor_status") == "running" and probe.display_counts()[0] >= 2)
        print("PASS: real sensor and display workers are publishing.")
        print("Waiting for the normal two-minute warmup and R0 capture...")
        ready = wait_for(probe, "R0 capture", lambda d:
                         d.get("sensor_status") == "running"
                         and d.get("gas_estimates", {}).get("status") == "ready", timeout=180.0)
        original_r0 = baselines(ready)
        require(all(value is not None and value > 0 for value in original_r0.values()),
                "R0 capture did not produce positive baselines.")
        print("PASS: warmup and R0 capture completed on hardware.")

        probe.sensor_fault.set()
        failed = wait_for(probe, "injected sensor error", lambda d:
                          d.get("sensor_status") == "error"
                          and "Injected AQS integration sensor failure" in (d.get("sensor_error") or ""))
        measurement_time = failed["timestamp"]
        attempt_time = failed["sensor_last_attempt_timestamp"]
        display_before = probe.display_counts()[0]
        retried = wait_for(probe, "sensor retry while LCD continues", lambda d:
                           d.get("sensor_status") == "error"
                           and d.get("sensor_last_attempt_timestamp", 0) > attempt_time
                           and probe.display_counts()[0] > display_before)
        require(retried["timestamp"] == measurement_time,
                "A failed read changed the last successful measurement timestamp.")
        require(baselines(retried) == original_r0, "Sensor error changed R0.")
        require(retried["gas_estimates"]["status"] == "sensor error",
                "Gas status did not indicate a sensor error.")
        require(all(c["estimated_ppm"] is None and c["status"] == "sensor error"
                    for c in retried["gas_estimates"]["channels"].values()),
                "Failed sensor data still exposes numeric ppm.")
        print("PASS: read failures retry, retain measurement age/R0 and clear ppm; LCD keeps updating.")

        display_before = probe.display_counts()[0]
        aqs_state.set_page(probe.PAGE_CAMERA)
        wait_for(probe, "page request during sensor error", lambda d:
                 probe.current_page == probe.PAGE_CAMERA
                 and probe.display_counts()[0] > display_before)
        print("PASS: shared-state LCD page requests still work during sensor errors.")

        probe.sensor_fault.clear()
        recovered = wait_for(probe, "real sensor recovery", lambda d:
                             d.get("sensor_status") == "running"
                             and d.get("timestamp", 0) > measurement_time
                             and d.get("gas_estimates", {}).get("status") == "ready")
        require(recovered["sensor_error"] is None, "Recovered sensor error was not cleared.")
        require(baselines(recovered) == original_r0, "Recovery restarted R0 capture.")
        print("PASS: real sensor reads resume with the same R0.")

        successes, failures = probe.display_counts()
        sensor_time = recovered["timestamp"]
        probe.display_fault.set()
        wait_for(probe, "display retries while sensors continue", lambda d:
                 probe.display_counts()[1] >= failures + 2
                 and d.get("sensor_status") == "running"
                 and d.get("timestamp", 0) > sensor_time)
        successes = probe.display_counts()[0]
        print("PASS: display failures retry while real sensor publication continues.")
        probe.display_fault.clear()
        wait_for(probe, "real LCD recovery", lambda d:
                 probe.display_counts()[0] > successes)
        print("PASS: successful LCD updates resume.")
    finally:
        probe.sensor_fault.clear()
        probe.display_fault.clear()
        stopped = probe.stop()
        if not stopped:
            print("FAIL: AQS could not finish shutdown and hardware cleanup.")

    require(stopped, "AQS shutdown or hardware cleanup failed.")
    require(not probe._sensor_thread.is_alive() and not probe._display_thread.is_alive(),
            "An AQS worker is still alive after stop().")
    require(probe._gas_closed and probe._lcd_cleared, "Hardware cleanup was incomplete.")
    require(probe.stop(), "Repeated stop() failed.")
    print("PASS: worker shutdown, gas cleanup, LCD clear and repeated stop().")
    print("ALL RECOVERY INTEGRATION CHECKS PASSED")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nRecovery integration diagnostic interrupted.")
        raise SystemExit(130)
