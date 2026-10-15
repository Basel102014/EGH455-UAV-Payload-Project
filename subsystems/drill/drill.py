"""
Soil-sampling punch servo (SG-5010 on GPIO18, Raspberry Pi 5, hardware PWM).

Functions for the camera thread:
    home_servo()          Call once at startup. Snaps the servo to 0 degrees (raised).
    run_drill_sequence()  Starts descent / hold / ascent in its own thread and returns
                          immediately. Returns False if a sequence is already running.

Optional helpers:
    is_busy()             True while a drill sequence is running.
    shutdown()            Waits for any running sequence, then stops the PWM output.

One-time setup (Raspberry Pi OS Bookworm):
    1. Add this line to /boot/firmware/config.txt and reboot:
           dtoverlay=pwm,pin=18,func=2
    2. `ls /sys/class/pwm` should list pwmchip2 (if the number differs, set PWM_CHIP).
    3. pip install rpi-hardware-pwm
    gpiozero is no longer used for this pin.
"""
import math
import threading
import time
import traceback

from rpi_hardware_pwm import HardwarePWM

# ---------------- Hardware ----------------
PWM_CHIP = 2            # Pi 5: pwmchip2
PWM_CHANNEL = 2         # GPIO18 is channel 2 on the Pi 5
PWM_HZ = 50
MIN_PULSE_US = 500      # pulse width at servo 0 degrees
MAX_PULSE_US = 2500     # pulse width at servo 180 degrees
SERVO_RANGE_DEG = 180.0

# ---------------- Mechanism ----------------
CRANK_MM = 60.0         # pivot to pivot
RAISED_ELEV_DEG = 38.1  # crank angle above the x-axis when raised (servo = 0 deg)
DROP_MM = 33.0          # vertical travel of the punch  <-- set to your measured value

# ---------------- Timing ----------------
DESCENT_S = 2.0
HOLD_S = 1.0
ASCENT_S = 2.0
FRAME_S = 1.0 / PWM_HZ  # one new command per PWM frame; the servo can't see faster updates

_TOP_Y_MM = CRANK_MM * math.sin(math.radians(RAISED_ELEV_DEG))


def _servo_angle_for_progress(s):
    """s = 0 (raised) .. 1 (fully down) at constant vertical speed -> servo angle in degrees."""
    y = _TOP_Y_MM - DROP_MM * s
    elevation = math.degrees(math.asin(y / CRANK_MM))
    return RAISED_ELEV_DEG - elevation


END_ANGLE_DEG = _servo_angle_for_progress(1.0)


def _duty_percent(angle_deg):
    angle_deg = max(0.0, min(SERVO_RANGE_DEG, angle_deg))
    pulse_us = MIN_PULSE_US + (angle_deg / SERVO_RANGE_DEG) * (MAX_PULSE_US - MIN_PULSE_US)
    return pulse_us / (1_000_000.0 / PWM_HZ) * 100.0


_pwm = None
_motion_lock = threading.Lock()  # held for the whole duration of any servo motion


def _ensure_pwm():
    """Create/start the PWM output at 0 degrees. Call only while holding _motion_lock."""
    global _pwm
    if _pwm is None:
        _pwm = HardwarePWM(pwm_channel=PWM_CHANNEL, hz=PWM_HZ, chip=PWM_CHIP)
        _pwm.start(_duty_percent(0.0))


def _set_angle(angle_deg):
    _pwm.change_duty_cycle(_duty_percent(angle_deg))


def _ease(u):
    """Time shaping, u in 0..1. Linear = constant speed. For a softer start/stop use
    u * u * (3.0 - 2.0 * u)."""
    return u


def _sweep(s_from, s_to, duration):
    """Move between two progress values over `duration` seconds, one update per PWM frame.
    Position comes from the clock, not from counting sleeps, so timing can't drift."""
    t0 = time.perf_counter()
    while True:
        elapsed = time.perf_counter() - t0
        u = min(elapsed / duration, 1.0)
        s = s_from + (s_to - s_from) * _ease(u)
        _set_angle(_servo_angle_for_progress(s))
        if u >= 1.0:
            return
        next_frame = t0 + (math.floor(elapsed / FRAME_S) + 1) * FRAME_S
        time.sleep(max(0.0, next_frame - time.perf_counter()))


def _drill_worker():
    try:
        _ensure_pwm()
        _sweep(0.0, 1.0, DESCENT_S)
        time.sleep(HOLD_S)  # PWM keeps sending the final position while we wait
        _sweep(1.0, 0.0, ASCENT_S)
    except Exception:
        traceback.print_exc()
        try:
            _set_angle(0.0)  # best effort: retract
        except Exception:
            pass
    finally:
        _motion_lock.release()  # always freed, even after an error


def home_servo(settle_s=0.7):
    """Snap the servo to 0 degrees and wait for it to arrive.
    Returns False (and does nothing) if a drill sequence is running."""
    if not _motion_lock.acquire(blocking=False):
        return False
    try:
        _ensure_pwm()
        _set_angle(0.0)
        time.sleep(settle_s)
        return True
    finally:
        _motion_lock.release()


def run_drill_sequence():
    """Start descent -> hold -> ascent in a worker thread and return immediately.
    Returns True if started, False if a sequence is already running."""
    if not _motion_lock.acquire(blocking=False):
        return False
    try:
        # Not a daemon thread: if the program exits mid-sequence, Python waits for the
        # punch to retract instead of killing the thread with it still in the sand.
        threading.Thread(target=_drill_worker, name="drill-sequence").start()
    except Exception:
        _motion_lock.release()
        raise
    return True


def is_busy():
    return _motion_lock.locked()


def shutdown():
    """Wait for any running motion to finish, then stop the PWM signal."""
    global _pwm
    with _motion_lock:
        if _pwm is not None:
            _pwm.stop()
            _pwm = None
