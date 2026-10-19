import argparse
import os
from pathlib import Path
import sys
import unittest


SUITES = (
    "test_gas_estimates",
    "test_recovery",
    "test_simulation",
    "test_display_rendering",
    "test_shared_state",
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--render-dir", type=Path, help="Also save LCD preview PNGs in this directory")
    args = parser.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    if args.render_dir:
        os.environ["AQS_RENDER_DIR"] = str(args.render_dir.resolve())
    suite = unittest.defaultTestLoader.loadTestsFromNames(SUITES)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
