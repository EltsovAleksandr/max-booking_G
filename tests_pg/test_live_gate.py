"""Unit-тесты гейта live-тестов (tests_pg/live_gate.py) — без PostgreSQL.

Проверяют только логику включения: флаг, явная цель test, полнота
конфигурации. Фактическое подключение — в tests_pg.test_pg_live.
"""

import unittest

from backend import pg_config
from tests_pg import live_gate

FULL_ENV = {
    "BOOKING_PG_LIVE_TESTS": "1",
    "BOOKING_PG_TARGET": "test",
    "BOOKING_PG_HOST": "127.0.0.1",
    "BOOKING_PG_PORT": "54329",
    "BOOKING_PG_USER": "booking_migrator",
    "PG_MIGRATOR_PASSWORD": "dummy-local-test-only",
    "BOOKING_PG_DB_TEST": "booking_test",
}


class LiveGateTest(unittest.TestCase):
    def test_no_flag_skips(self):
        status, _, _ = live_gate.evaluate({"BOOKING_PG_TARGET": "test"})
        self.assertEqual(status, "skip")

    def test_flag_requires_explicit_test_target(self):
        env = {**FULL_ENV}
        env.pop("BOOKING_PG_TARGET", None)
        status, _, message = live_gate.evaluate(env)
        self.assertEqual(status, "error")
        self.assertIn("BOOKING_PG_TARGET=test", message)

    def test_flag_with_dev_target_errors(self):
        status, _, message = live_gate.evaluate({**FULL_ENV, "BOOKING_PG_TARGET": "dev"})
        self.assertEqual(status, "error")
        self.assertIn("BOOKING_PG_TARGET=test", message)

    def test_flag_with_full_config_runs(self):
        status, cfg, message = live_gate.evaluate(FULL_ENV)
        self.assertEqual(status, "run", message)
        self.assertIsInstance(cfg, pg_config.PgConfig)


if __name__ == "__main__":
    unittest.main()
