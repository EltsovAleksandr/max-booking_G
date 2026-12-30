"""Re-use selected existing real integration scenarios on Alembic-created schema.

Only fixture engine selection is substituted, not database, queries, auth
decisions or assertions. Tests whose old direct DDL/zero-owner behavior is
incompatible are intentionally run separately on the unchanged demo schema.
"""

import os
import argparse
import unittest
from unittest.mock import patch
import test_booking_core as core_tests
import test_booking_core_api as api_tests
import test_booking_core_access as access_tests
from backend.booking_core.service import BookingCore
from experiments.postgres213.guard import engine, target, APP, MIGRATOR


def existing_schema():
    t, _ = target(MIGRATOR)
    # Verify an existing head with the guarded migration role; the application
    # itself has neither access to the version table nor DDL privileges.
    e = engine(MIGRATOR)
    try:
        with e.connect() as c:
            if (
                c.exec_driver_sql(
                    f'SELECT version_num FROM "{t.schema}".alembic_version_213'
                ).scalar_one()
                != "p213_07"
            ):
                raise ValueError("Expected migrated head")
    finally:
        e.dispose()
    return engine(APP), t.schema


def reconnect(schema):
    t, _ = target(APP)
    if schema != t.schema:
        raise ValueError("Wrong migrated namespace")
    return engine(APP)


class MigratedCoreTest(core_tests.PostgreSQLCoreTest):
    @classmethod
    def setUpClass(cls):
        cls.engine, cls.schema = existing_schema()
        cls.core = BookingCore(cls.engine)

    def test_new_engine_preserves_records(self):
        booking = self.booking()
        another = reconnect(self.schema)
        try:
            self.assertEqual(
                BookingCore(another).my_bookings(self.client)[0]["id"], booking["id"]
            )
        finally:
            another.dispose()


class MigratedAPITest(api_tests.BookingCoreAPITest):
    @classmethod
    def setUpClass(cls):
        cls.engine, cls.schema = existing_schema()
        cls.core = BookingCore(cls.engine)


class MigratedAccessTest(access_tests.StaffAccessTest):
    @classmethod
    def setUpClass(cls):
        cls.engine, cls.schema = existing_schema()
        cls.core = BookingCore(cls.engine)


def main():
    if os.getenv("TP213_LIVE") != "1" or os.getenv("BOOKING_CORE_TESTS") != "1":
        raise ValueError("Explicit live flags required")
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--group",
        choices=("core", "api", "access"),
        required=True,
        help="Each group needs its own fresh Alembic namespace, like the original fixture.",
    )
    name = parser.parse_args().group
    groups = {
        "core": (MigratedCoreTest, ["test_schema_create_drop_create"]),
        "api": (
            MigratedAPITest,
            ["test_profile_and_owner_rights_rechecked_after_selection"],
        ),
        "access": (
            MigratedAccessTest,
            ["test_owner_rights_lost_between_read_and_write"],
        ),
    }
    suite = unittest.TestSuite()
    for cls, excluded in [groups[name]]:
        names = unittest.defaultTestLoader.getTestCaseNames(cls)
        suite.addTests(cls(name) for name in names if name not in excluded)
    print(
        "MIGRATED_APP_ROLE selected existing tests:", suite.countTestCases(), flush=True
    )
    with patch.object(api_tests, "test_engine", reconnect):
        result = unittest.TextTestRunner(verbosity=2).run(suite)
    if result.skipped or not result.wasSuccessful():
        raise SystemExit(1)


if __name__ == "__main__":
    main()
