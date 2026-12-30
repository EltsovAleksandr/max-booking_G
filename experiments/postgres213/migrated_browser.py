"""Run the original actual Chromium smoke on a clean Alembic namespace."""

import argparse
from pathlib import Path
from unittest.mock import patch
from scripts import check_booking_core_browser as smoke
from experiments.postgres213.migrated_core_checks import existing_schema, reconnect


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--chrome", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    # Sole substitution is the test fixture provisioner: no create_all.
    with (
        patch.object(smoke, "create_test_schema", existing_schema),
        patch.object(smoke, "test_engine", reconnect),
    ):
        smoke.run(a.chrome, a.output)
    print("MIGRATED APP ROLE REAL CHROMIUM SMOKE PASS", flush=True)


if __name__ == "__main__":
    main()
