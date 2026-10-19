# Air Quality Subsystem (AQS)

The Air Quality Subsystem (AQS) monitors environmental conditions using the
Pimoroni Enviro+ sensor board and provides a local status display on the
160x80 LCD.

The subsystem runs separate sensor and display threads and communicates
with other payload subsystems through `shared.state`.

## Hardware

The AQS runs on the Raspberry Pi 5 using the Pimoroni Enviro+.

Sensors used:

- BME280
  - Temperature
  - Relative humidity
  - Atmospheric pressure

- LTR-559
  - Ambient light
  - Proximity

- MiCS-6814
  - Oxidising gas channel
  - Reducing gas channel
  - NH3 gas channel

Additional measurements:

- Raspberry Pi CPU temperature

## Architecture

`AirQualitySubsystem` owns all AQS hardware access.

Other subsystems should not directly initialise or access the AQS sensors.
Sensor readings are published through:

    from shared.state import aqs

    readings = aqs.latest()

This prevents multiple subsystems from independently accessing the same
physical hardware.

The AQS also reads the IPS LCD image through:

    from shared.state import taip

    image = taip.lcd_image()

## Thread Lifecycle

The subsystem is started and stopped from `main.py`:

    aqs = AirQualitySubsystem()
    aqs.start()

    ...

    aqs.stop()

The sensor thread reads the sensors and publishes shared state. The display
thread consumes that state, handles page requests and proximity gestures,
and refreshes the LCD. Together they perform:

1. Read all environmental sensors.
2. Read the Raspberry Pi CPU temperature.
3. Publish the latest readings to shared state.
4. Process any LCD page request from the web interface.
5. Process the local proximity control if no web request is pending.
6. Retrieve the latest IPS camera image.
7. Update the LCD.
8. Wait until the next update cycle.

The sensor loop waits 0.5 seconds between successful reads; the display loop
waits 0.1 seconds between successful updates. Actual cycle times also include
sensor access and rendering. Failed reads or display updates retry after
1 second without terminating the worker thread. Repeated identical errors
are logged once until the error changes or the worker recovers.

`stop()` requests both workers to finish, then releases the gas hardware and
clears the LCD. It also works before `start()` and can be called repeatedly.
If a driver is still blocking after the join timeout, it returns `False`
without cleaning up hardware that is still in use; retry `stop()` after the
driver returns. Cleanup failures are logged, and both gas and LCD cleanup
are attempted. Partial AQS initialisation also releases acquired gas hardware.

`main.py` registers cleanup as subsystems initialise and start. An AQS start
failure stops an already-started IPS, and one stop exception does not prevent
the other registered cleanup from running.

## LCD

The LCD provides a local fallback interface when the GCS is unavailable or
when the Raspberry Pi IP address needs to be determined without connecting
the Pi to another computer.

Available pages:

- `ip` - Displays the Raspberry Pi IP address.
- `camera` - Displays the IPS camera image and selected AQS information.

Pages can be changed using either:

- The Enviro+ proximity sensor.
- A request from the web interface.

Web requests take priority over proximity input when both occur during the
same update cycle.

## Web Interface

The web subsystem can request an LCD page through shared state:

    from shared.state import aqs

    aqs.set_page("camera")

The AQS thread consumes the request and performs the actual page change.

Valid pages are:

    ip
    camera

## Sensor Data

The latest readings are available using:

    from shared.state import aqs

    data = aqs.latest()

The returned dictionary contains the latest sensor measurements and a Unix
timestamp indicating when the measurements were taken.

### Sensor Recovery And Freshness

Published readings also contain:

| Field | Meaning |
| --- | --- |
| `sensor_status` | `running` after a successful read, or `error` after a failed read |
| `sensor_error` | Error description, or `None` after recovery |
| `sensor_last_attempt_timestamp` | Unix time of the latest successful or failed read attempt |
| `timestamp` | Unix time of the last successful sensor sample; unchanged on failure |

On a failed read, the last successful resistance/environmental values are
retained for reference, but the sensor status is `error`. The gas estimate
status becomes `sensor error`; each channel's `estimated_ppm` becomes `None`
and its status becomes `sensor error`. R0 is retained, and normal estimates
resume after a successful read. Failed reads do not restart calibration.

Before any successful read, error reports have no measurement `timestamp`
or numeric sensor readings. Consumers should display the error rather than
treating retained values as current. Check `sensor_status` and the age of
`timestamp`; do not use `sensor_last_attempt_timestamp` as measurement freshness.

The LCD ignores failed readings and readings older than 4 seconds for
proximity gestures. Stale/failed temperature values show as `--` on the
camera page. Explicit web page requests remain available during sensor errors.

### Gas-Equivalent Estimates

The existing `oxidising_ohms`, `reducing_ohms` and `nh3_ohms` values retain
the Enviro+ ADC-to-resistance calculations. `gas_estimates` adds the warmup
status, R0 capture progress and a `channels` dictionary keyed by `reducing`,
`oxidising` and `nh3`. Each channel contains `gas`, `r0_ohms`, `rs_r0`,
`estimated_ppm`, `status`, `min_ppm` and `max_ppm`.

Startup waits at least 120 seconds after sensor setup, then averages 20 valid
readings at least 0.5 seconds apart to capture R0 for all three channels.
Keep the sensor in clean reference air during startup. R0 remains fixed for
the session; restarting the process repeats warmup and baseline capture.
Other environmental readings and display updates continue during warmup.

Approximate sensitivity points come from the uploaded SGX Sensortech
MiCS-6814 datasheet `1143_Datasheet-MiCS-6814-rev-8.pdf`, page 1, revision 8.
The curves specify continuous power, 25 C and 50% RH. Interior points were
traced from the PDF vector curves; the CO endpoint at 1000 ppm / 0.01 was
read visually. The points are recorded in `sensors/gas_estimates.py`:

| Channel | Representative gas | Approximate (ppm, Rs/R0) samples |
| --- | --- | --- |
| RED | CO | (1, 3.71706), (10, 0.54107), (100, 0.07804), (1000, 0.01) |
| OX | NO2 | (0.05, 0.31592), (0.1, 0.63658), (1, 6.50252), (5, 32.74825) |
| NH3 | Ammonia | (1, 0.77077), (10, 0.22505), (100, 0.06550) |

The code fits `log10(Rs/R0) = m * log10(ppm) + b` by linear regression,
then computes `ppm = 10 ** ((log10(Rs/R0) - b) / m)`. No invented curve
coefficients or environmental corrections are used.

Only the sampled intervals are used: CO 1-1000 ppm, NO2 0.05-5 ppm and
NH3 1-100 ppm. These are fitted intervals, not the sensor's full detection
ranges. Out-of-range readings return `estimated_ppm: None` with an explicit
below/above-range status. Warmup, R0 capture and invalid resistance also
produce no numeric ppm. Missing values never imply zero concentration.

The AQS console and hardware diagnostics show explicitly estimated gas
equivalents and Rs/R0 alongside resistance. The LCD retains its IP and
camera pages. The estimates are also available through shared state:

    data = aqs.latest()
    co = data.get("gas_estimates", {}).get("channels", {}).get("reducing", {})
    estimated_ppm = co.get("estimated_ppm")

These are approximate gas equivalents: each channel also responds to other
gases, and startup ambient air is a field reference rather than the
datasheet's controlled synthetic-air baseline. Rs/R0 = 1 does not force a
zero-ppm result from these fits. Hardware validation remains necessary.

## IPS Integration

The IPS publishes a 160x80 RGB image for the AQS LCD.

The AQS retrieves this using:

    camera_image = taip.lcd_image()

Valid NumPy RGB arrays are converted to PIL images before being passed to the
LCD driver.

If the camera image is unavailable or invalid, the LCD displays a fallback
camera-unavailable image instead of terminating the AQS.

## Directory Structure

    subsystems/aqs/
    ├── __init__.py
    ├── aqs.py
    ├── sensors/
    │   ├── bme280_sensor.py
    │   ├── ltr559_sensor.py
    │   ├── gas_estimates.py
    │   └── mics6814_sensor.py
    ├── display/
    │   └── lcd.py
    └── tests/
        ├── __init__.py
        ├── test_aqs.py
        ├── test_bme280.py
        ├── test_lcd.py
        ├── test_ltr559.py
        ├── test_gas_estimates.py
        ├── test_recovery.py
        ├── test_recovery_integration.py
        ├── hardware_free_support.py
        ├── run_hardware_free.py
        ├── test_simulation.py
        ├── test_display_rendering.py
        ├── test_shared_state.py
        └── test_mics6814.py

## Testing

The AQS includes standalone diagnostic scripts in `subsystems/aqs/tests/`
directory. These can be run individually to verify specific hardware
components or the complete subsystem.

Available tests:

- `test_aqs.py` - Full AQS integration and hardware diagnostic.
- `test_bme280.py` - Tests BME280 temperature, humidity and pressure readings.
- `test_ltr559.py` - Tests LTR-559 light and proximity readings.
- `test_mics6814.py` - Tests MiCS-6814 gas sensor readings.
- `test_gas_estimates.py` - Hardware-free gas estimation and sensor wrapper checks.
- `test_recovery.py` - Hardware-free sensor/display recovery and startup/shutdown checks.
- `test_recovery_integration.py` - Pi hardware diagnostic for recovery with real AQS worker threads.
- `test_lcd.py` - Tests the Enviro+ LCD independently.
- `test_simulation.py` - Hardware-free AQS worker threads, real gas estimator and LCD rendering with fake devices.
- `test_display_rendering.py` - Hardware-free LCD layout, image conversion and stale-data rendering checks.
- `test_shared_state.py` - AQS shared-state copying, concurrent readers/writer and LCD page requests.

### All Hardware-Free Tests

From the repository root, run:

    python -B subsystems/aqs/tests/run_hardware_free.py

This runner explicitly selects the hardware-free suites. Do not use unrestricted
test discovery in this directory: the other diagnostic scripts import real Pi
drivers. Desktop testing needs NumPy and Pillow (10.1 or newer for the portable
test font), but does not need Enviro+, ST7735, the Roboto font package, camera
drivers, Flask or servo drivers. Missing dependencies fail the run rather than
silently skipping checks.

To also save LCD preview images:

    python -B subsystems/aqs/tests/run_hardware_free.py --render-dir logs/aqs-test-previews

The previews cover the IP/disconnected pages, landscape/portrait camera images,
missing/invalid camera input and unavailable temperatures. They use Pillow's
portable font rather than the Pi's Roboto font, so exact glyph spacing still
needs checking on the device. Preview files are in the ignored `logs/` directory.

The threaded simulation runs the real AQS workers, MiCS sensor wrapper, gas
estimator and Pillow LCD drawing. Only hardware calls, CPU-temperature/network
lookups and the estimator clock are replaced. The clock is advanced through the
normal 120-second warmup and all 20 baseline samples; production timing and
curve coefficients are not shortened or replaced. Worker polling/retry delays
are accelerated in the isolated test instance.

Coverage includes known gas-equivalent values, preservation of resistance/R0,
calibration interrupted by read failures, ten repeated sensor/LCD failure and
recovery cycles, page selection during a held proximity gesture, interruptible
shutdown and deferred cleanup while a fake driver is blocked. Separate tests
exercise concurrent shared-state access, output-copy isolation, fitted-range
endpoints and nearby out-of-range values, and `main.py` startup/cleanup order.

These are short simulations, not a long-duration soak or a measurement of real
scheduling, physical gas accuracy, bus recovery or mechanical/display orientation.
All original Pi diagnostics remain available and still need to be run on hardware.

Run tests from the repository root, for example:

    python -m subsystems.aqs.tests.test_bme280
    python -m subsystems.aqs.tests.test_ltr559
    python -m subsystems.aqs.tests.test_mics6814
    python -m subsystems.aqs.tests.test_lcd
    python -m subsystems.aqs.tests.test_aqs

Run the gas estimation checks without Raspberry Pi hardware:

    python subsystems/aqs/tests/test_gas_estimates.py

Run the AQS recovery and main lifecycle checks without hardware:

    python subsystems/aqs/tests/test_recovery.py

Run the gas hardware diagnostic on the Pi:

    python -m subsystems.aqs.tests.test_mics6814

The gas diagnostic runs for 150 readings at a one-second interval to cover
the two-minute warmup, baseline capture and subsequent estimates.

### Recovery Integration Diagnostic

Run this on the Raspberry Pi with Enviro+ attached, from the repository root:

    python -m subsystems.aqs.tests.test_recovery_integration

Run it alone with `main.py` and other hardware diagnostics stopped. Keep the
sensor in clean reference air during startup and keep your hand away from
the proximity sensor. No OAK-D camera or web server is required.

The diagnostic normally takes about 2-3 minutes. It uses the real sensor and
LCD drivers, AQS background threads, shared-state publication and shutdown.
It waits for the normal two-minute warmup and R0 capture before injecting
temporary sensor-read and display-update exceptions in software. There is
no need to unplug hardware or change the gas calculation constants.

Checks cover:

- Initial sensor publication and successful LCD updates.
- Warmup and capture of positive R0 values for all three channels.
- Sensor failures publishing an error, retaining the last measurement time
  and R0, clearing numeric ppm, and retrying while the LCD keeps updating.
- A shared-state LCD page request during the sensor failure.
- Real sensor reads resuming after fault injection ends, without recalibration.
- Display failures retrying while sensor readings keep updating.
- Successful real LCD updates resuming after the display fault ends.
- Both workers stopping, gas cleanup and LCD clear completing, and a second
  `stop()` remaining successful.

Each completed check prints `PASS`. A successful run ends with
`ALL RECOVERY INTEGRATION CHECKS PASSED`. A failed check or timeout exits
with an error; `Ctrl+C` interrupts the test and attempts cleanup. Injected
faults are always disabled before shutdown. The test also attempts cleanup
if a check fails.

This exercises software recovery around real hardware calls. It does not
simulate an electrically disconnected bus or a permanently blocked driver,
validate physical gas concentrations, or test IPS/main.py startup.

### Full AQS Diagnostic

`test_aqs.py` performs an end-to-end diagnostic of the Air Quality
Subsystem using the connected Enviro+ hardware.

The diagnostic verifies:

- AQS initialisation.
- LCD page selection and page wraparound.
- Rejection of invalid LCD pages.
- Proximity gesture latching and release behaviour.
- BME280 sensor readings.
- LTR-559 sensor readings.
- MiCS-6814 sensor readings.
- Raspberry Pi CPU temperature.
- IP address LCD page.
- Camera LCD page and temperature overlay.
- Camera image scaling and display.
- Continuous proximity-controlled page switching.

The camera portion uses a generated test image with a moving simulated
detection box. This allows the AQS LCD functionality to be tested
independently of the IPS and OAK-D Lite camera.

Press `Ctrl+C` to stop the continuous diagnostic.

The test performs gas sensor cleanup and clears the LCD when it exits.

## Dependencies

AQS Python dependencies are included in the project-level
`requirements.txt`.

Install them from the repository root with:

    python -m pip install -r requirements.txt
