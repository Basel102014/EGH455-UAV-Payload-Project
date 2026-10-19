import math
from statistics import linear_regression
import time


# (concentration in ppm, Rs/R0), traced from SGX 1143 rev 8, page 1.
# These are approximate graph samples at continuous power, 25 C, 50% RH.
# Only the sampled concentration interval is used
CURVE_POINTS = {
    # CO's final point is read visually at the plotted 1000 ppm / 0.01 endpoint.
    "reducing": (
        "CO", ((1, 3.71706), (10, 0.54107), (100, 0.07804), (1000, 0.01))
    ),
    "oxidising": (
        "NO2", ((0.05, 0.31592), (0.1, 0.63658), (1, 6.50252), (5, 32.74825))
    ),
    "nh3": ("NH3", ((1, 0.77077), (10, 0.22505), (100, 0.06550))),
}


def fit_curve(points):
    """Fit log10(Rs/R0) = slope * log10(ppm) + intercept."""
    return linear_regression(
        [math.log10(ppm) for ppm, _ in points],
        [math.log10(ratio) for _, ratio in points],
    )


CURVE_FITS = {
    channel: fit_curve(points)
    for channel, (_, points) in CURVE_POINTS.items()
}


def positive_finite(value):
    return isinstance(value, (int, float)) and math.isfinite(value) and value > 0


def estimate_channel(channel, resistance, baseline):
    gas, points = CURVE_POINTS[channel]
    result = {
        "gas": gas,
        "r0_ohms": baseline,
        "rs_r0": None,
        "estimated_ppm": None,
        "status": "invalid resistance",
        "min_ppm": points[0][0],
        "max_ppm": points[-1][0],
    }
    if not positive_finite(resistance) or not positive_finite(baseline):
        return result
    # Subtract logs to avoid overflow for extremely small/large valid values.
    log_ratio = math.log10(resistance) - math.log10(baseline)
    ratio = resistance / baseline
    result["rs_r0"] = ratio if math.isfinite(ratio) else None
    slope, intercept = CURVE_FITS[channel]
    log_ppm = (log_ratio - intercept) / slope
    log_min = math.log10(result["min_ppm"])
    log_max = math.log10(result["max_ppm"])
    # Roundoff in the inverse fit must not exclude the fitted endpoints.
    if math.isclose(log_ppm, log_min, rel_tol=0.0, abs_tol=1e-12):
        log_ppm = log_min
    elif math.isclose(log_ppm, log_max, rel_tol=0.0, abs_tol=1e-12):
        log_ppm = log_max
    if log_ppm < log_min:
        result["status"] = "below fitted range"
    elif log_ppm > log_max:
        result["status"] = "above fitted range"
    else:
        result["estimated_ppm"] = min(
            result["max_ppm"], max(result["min_ppm"], 10 ** log_ppm)
        )
        result["status"] = "estimated"
    return result


class GasEstimator:
    WARMUP_S = 120.0
    BASELINE_SAMPLES = 20
    SAMPLE_INTERVAL_S = 0.5

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._started = clock()
        self._last_sample = None
        self._count = 0
        self._sums = dict.fromkeys(CURVE_POINTS, 0.0)
        self.r0 = None

    def update(self, resistances):
        now = self._clock()
        remaining = max(0.0, self.WARMUP_S - (now - self._started))
        valid = all(
            positive_finite(resistances.get(f"{channel}_ohms"))
            for channel in CURVE_POINTS
        )
        status = "warming up" if remaining else "capturing R0"
        if not remaining and self.r0 is None and valid:
            if (
                self._last_sample is None
                or now - self._last_sample >= self.SAMPLE_INTERVAL_S
            ):
                for channel in CURVE_POINTS:
                    self._sums[channel] += resistances[f"{channel}_ohms"]
                self._count += 1
                self._last_sample = now
                if self._count == self.BASELINE_SAMPLES:
                    self.r0 = {
                        channel: total / self._count
                        for channel, total in self._sums.items()
                    }
        if self.r0 is not None:
            status = "ready"
        elif not remaining and not valid:
            status = "waiting for valid R0 readings"
        channels = {}
        for channel, (gas, points) in CURVE_POINTS.items():
            if self.r0 is not None:
                channels[channel] = estimate_channel(
                    channel,
                    resistances.get(f"{channel}_ohms"),
                    self.r0[channel],
                )
            else:
                channels[channel] = {
                    "gas": gas,
                    "r0_ohms": None,
                    "rs_r0": None,
                    "estimated_ppm": None,
                    "status": status,
                    "min_ppm": points[0][0],
                    "max_ppm": points[-1][0],
                }
        return {
            "status": status,
            "warmup_remaining_s": remaining,
            "baseline_samples": self._count,
            "baseline_samples_required": self.BASELINE_SAMPLES,
            "channels": channels,
        }


def format_gas_estimates(estimates):
    """Format equivalents for AQS logging and the hardware diagnostic."""
    status = estimates["status"]
    if status != "ready":
        if status == "warming up":
            return (
                "Gas estimates: warming up "
                f"({math.ceil(estimates['warmup_remaining_s'])} s remaining)"
            )
        return (
            f"Gas estimates: {status} "
            f"({estimates['baseline_samples']}/"
            f"{estimates['baseline_samples_required']})"
        )
    parts = []
    for channel in estimates["channels"].values():
        ppm = channel["estimated_ppm"]
        text = f"{ppm:.2f} ppm" if ppm is not None else channel["status"]
        ratio = channel["rs_r0"]
        ratio_text = f"{ratio:.3f}" if ratio is not None else "unavailable"
        parts.append(
            f"{channel['gas']} estimated: {text} (Rs/R0 {ratio_text})"
        )
    return " | ".join(parts)
