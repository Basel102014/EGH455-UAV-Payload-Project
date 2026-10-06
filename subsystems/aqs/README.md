# Air Quality Subsystem (AQS)

The Air Quality Subsystem (AQS) monitors environmental conditions using the
Pimoroni Enviro+ sensor board and provides a local status display on the
160x80 LCD.

The subsystem runs in its own background thread and communicates with other
payload subsystems through `shared.state`.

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

The AQS thread performs the following operations once per update cycle:

1. Read all environmental sensors.
2. Read the Raspberry Pi CPU temperature.
3. Publish the latest readings to shared state.
4. Process any LCD page request from the web interface.
5. Process the local proximity control if no web request is pending.
6. Retrieve the latest IPS camera image.
7. Update the LCD.
8. Wait until the next update cycle.

The current update interval is 1 second.

A 1 second interval provides sensor data at four times the required 4 second
availability while avoiding unnecessary sensor polling and processor usage.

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
    │   └── mics6814_sensor.py
    ├── display/
    │   └── lcd.py
    └── tests/
        ├── __init__.py
        ├── test_aqs.py
        ├── test_bme280.py
        ├── test_lcd.py
        ├── test_ltr559.py
        └── test_mics6814.py

## Testing

The AQS includes standalone diagnostic scripts in the project `tests/`
directory. These can be run individually to verify specific hardware
components or the complete subsystem.

Available tests:

- `test_aqs.py` - Full AQS integration and hardware diagnostic.
- `test_bme280.py` - Tests BME280 temperature, humidity and pressure readings.
- `test_ltr559.py` - Tests LTR-559 light and proximity readings.
- `test_mics6814.py` - Tests MiCS-6814 gas sensor readings.
- `test_lcd.py` - Tests the Enviro+ LCD independently.

Run tests from the repository root, for example:

    python -m tests.test_bme280
    python -m tests.test_ltr559
    python -m tests.test_mics6814
    python -m tests.test_lcd
    python -m tests.test_aqs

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