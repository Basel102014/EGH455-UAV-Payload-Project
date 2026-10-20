"""
UAV payload entry point. Run from the repo root:
    python main.py            # real camera
    python main.py --mock     # no camera: IPS produces fake detections (for developing other subsystems)

Each subsystem runs in its own thread and shares data through shared.state.
"""
import argparse
from contextlib import ExitStack
import time

from shared.config import TAIP
from shared.state import taip
from subsystems.drill import drill
from subsystems.ips import IPS
from subsystems.aqs import AirQualitySubsystem
import web


def main() -> None:
    p = argparse.ArgumentParser(description="EGH455 UAV payload")
    p.add_argument(
        "--mock",
        nargs="?",
        const="",
        default=None,
        metavar="IMAGE",
        help="Run IPS without a camera (optionally over IMAGE).",
    )
    a = p.parse_args()

    if a.mock is not None:
        TAIP.mock = True
        TAIP.mock_image = a.mock or None

    with ExitStack() as cleanup:
        try:
            aqs = AirQualitySubsystem()
            cleanup.callback(aqs.stop)

            ips = IPS(TAIP)
            ips.start()
            cleanup.callback(ips.stop)
            aqs.start()
            web.start_server()      # dashboard on http://<pi-ip>:5000 (see web/README.md)

            # drill.initialize_mechanism()     # lock the servo retracted at start
            # drilled = False

            while True:
                # drill_ok = gauge confirmed under 2 bar. it stays True once set,
                # so the flag makes the drill run only once
                # analysis = taip.latest().get("analysis") or {}
                # if not drilled and analysis.get("drill_ok"):
                #     drill.trigger_drilling_thread()
                #     drilled = True
                time.sleep(1)

        except KeyboardInterrupt:
            print("\nStopping...")


if __name__ == "__main__":
    main()
