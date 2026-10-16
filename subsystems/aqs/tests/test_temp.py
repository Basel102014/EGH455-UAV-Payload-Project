import csv
import math
import multiprocessing as mp
import time
from datetime import datetime
from pathlib import Path

from subsystems.aqs.sensors.bme280_sensor import BME280Sensor


SAMPLE_INTERVAL_S = 2.0
STAGE_DURATION_S = 600.0
AMBIENT_REFERENCE_C = 24.0
OUTPUT_DIR = Path("temperature_tests")

STAGES = [
    # ("idle", 0),
    # ("light", 1),
    ("heavy", 4),
]


def get_cpu_temperature():
    """Read Raspberry Pi CPU temperature in Celsius."""
    try:
        raw = Path("/sys/class/thermal/thermal_zone0/temp").read_text()
        return float(raw.strip()) / 1000.0
    except (OSError, ValueError):
        return None


def cpu_worker(stop_event):
    """Generate CPU load until the stop event is set."""
    value = 0.123456789

    while not stop_event.is_set():
        for _ in range(10000):
            value = math.sqrt(value + 1.0)

    return value


def start_workers(count):
    """Start the requested number of CPU load processes."""
    stop_event = mp.Event()
    workers = []

    for _ in range(count):
        process = mp.Process(
            target=cpu_worker,
            args=(stop_event,),
            daemon=True,
        )
        process.start()
        workers.append(process)

    return stop_event, workers


def stop_workers(stop_event, workers):
    """Stop all workload processes."""
    stop_event.set()

    for process in workers:
        process.join(timeout=2.0)

        if process.is_alive():
            process.terminate()
            process.join()


def run_stage(sensor, writer, file, condition, worker_count, start):
    """Run one temperature measurement stage."""

    print(f"\n{'=' * 50}")
    print(f"Starting: {condition.upper()}")
    print(f"CPU workers: {worker_count}")
    print(f"Duration: {STAGE_DURATION_S / 60:.0f} minutes")
    print(f"{'=' * 50}\n")

    stop_event, workers = start_workers(worker_count)

    stage_start = time.monotonic()
    stage_end = stage_start + STAGE_DURATION_S
    next_sample = stage_start
    count = 0

    try:
        while time.monotonic() < stage_end:
            now = time.monotonic()

            if now < next_sample:
                time.sleep(min(next_sample - now, 0.1))
                continue

            readings = sensor.read()

            bme_temp = readings["temperature_c"]
            cpu_temp = get_cpu_temperature()

            elapsed = time.monotonic() - start
            stage_elapsed = time.monotonic() - stage_start

            error = bme_temp - AMBIENT_REFERENCE_C

            writer.writerow([
                datetime.now().isoformat(timespec="seconds"),
                round(elapsed, 2),
                round(stage_elapsed, 2),
                condition,
                worker_count,
                cpu_temp,
                bme_temp,
                AMBIENT_REFERENCE_C,
                error,
            ])

            file.flush()
            count += 1

            cpu_text = (
                f"{cpu_temp:.2f}"
                if cpu_temp is not None
                else "N/A"
            )

            print(
                f"[{condition.upper():5}] "
                f"Stage: {stage_elapsed:6.1f}s | "
                f"CPU: {cpu_text} C | "
                f"BME280: {bme_temp:.2f} C | "
                f"Error: {error:+.2f} C",
                flush=True,
            )

            next_sample += SAMPLE_INTERVAL_S

    finally:
        stop_workers(stop_event, workers)

    print(f"\n{condition.upper()} complete: {count} samples.")


def main():
    print("BME280 Thermal Calibration")
    print("--------------------------")
    print("Ambient reference: 24.0 C")
    print("Sampling interval: 2 seconds")
    print("Total duration: 30 minutes")
    print("Stages: Idle -> Light -> Heavy")
    print()

    sensor = BME280Sensor()

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    filename = OUTPUT_DIR / (
        f"temperature_{datetime.now():%Y%m%d_%H%M%S}.csv"
    )

    print(f"Saving results to: {filename}")
    print("Press Ctrl+C to stop safely.\n")

    start = time.monotonic()

    with filename.open("w", newline="") as file:
        writer = csv.writer(file)

        writer.writerow([
            "timestamp",
            "elapsed_s",
            "stage_elapsed_s",
            "condition",
            "cpu_workers",
            "cpu_temperature_c",
            "bme280_temperature_c",
            "ambient_reference_c",
            "temperature_error_c",
        ])

        try:
            for condition, worker_count in STAGES:
                run_stage(
                    sensor,
                    writer,
                    file,
                    condition,
                    worker_count,
                    start,
                )

            print("\nAll calibration stages completed!")

        except KeyboardInterrupt:
            print("\nTest interrupted by user.")

    print(f"Results saved to: {filename}")


if __name__ == "__main__":
    mp.freeze_support()
    main()
