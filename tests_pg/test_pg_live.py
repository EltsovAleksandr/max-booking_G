"""Live-тесты PostgreSQL (этап 2.2): только тестовая база booking_test.

Запуск из корня проекта на машине с запущенной средой (цель — только явно):

    BOOKING_PG_TARGET=test BOOKING_PG_LIVE_TESTS=1 python -m unittest tests_pg.test_pg_live -v

Логика включения — tests_pg/live_gate.py:
- BOOKING_PG_LIVE_TESTS не задан -> skip;
- BOOKING_PG_LIVE_TESTS=1 без явной BOOKING_PG_TARGET=test (нет цели или dev)
  -> FAIL (не skip), цель не подменяется;
- BOOKING_PG_LIVE_TESTS=1 без полной конфигурации -> FAIL (не skip);
- BOOKING_PG_LIVE_TESTS=1, PostgreSQL недоступен -> FAIL (не skip).

Live-тесты подключаются ТОЛЬКО к базе из BOOKING_PG_DB_TEST (booking_test):
фактическое имя сверяется через current_database() для каждого нового
подключения. Негативные сценарии несовпадения имени базы покрыты unit-тестами
в tests_pg/test_pg_config.py (подменные соединения). Доступность dev-базы
проверяет отдельная команда:

    BOOKING_PG_TARGET=dev python -m scripts.check_pg_dev_readonly
"""

import os
import subprocess
import sys
import unittest
import uuid

import psycopg

from backend import pg_config
from tests_pg import live_gate


class LivePostgresTest(unittest.TestCase):
    def setUp(self):
        status, cfg, message = live_gate.evaluate(dict(os.environ))
        if status == "skip":
            self.skipTest(message)
        if status == "error":
            self.fail(message)
        self.cfg = cfg
        # PostgreSQL недоступен -> ошибка, не пропуск.
        try:
            conn = psycopg.connect(**cfg.connection_params(), connect_timeout=5)
        except psycopg.OperationalError:
            self.fail(
                "BOOKING_PG_LIVE_TESTS=1, но PostgreSQL недоступен: OperationalError. "
                "Проверьте, что запущен docker compose."
            )
        else:
            with conn.cursor() as cur:
                cur.execute("SELECT current_database()")
                actual = cur.fetchone()[0]
            conn.close()
            if actual != pg_config.TEST_DB_NAME:
                self.fail(
                    f"Фактическая база {actual!r} не является тестовой "
                    f"{pg_config.TEST_DB_NAME!r}."
                )

    def test_connect_test_and_guard(self):
        with psycopg.connect(**self.cfg.connection_params()) as conn:
            actual = pg_config.assert_actual_database_psycopg(conn, pg_config.TEST_DB_NAME)
            self.assertEqual(actual, "booking_test")

    def test_transaction_boundary_survives_close(self):
        # Регрессия на внешнюю транзакцию Alembic: после проверки базы
        # транзакция завершается commit, и изменения фиксируются независимо
        # от закрытия соединения. Таблица уникальна для запуска теста.
        import sqlalchemy

        table = f"__tmp_txn_{uuid.uuid4().hex[:16]}"
        engine = sqlalchemy.create_engine(
            self.cfg.sqlalchemy_url(), poolclass=sqlalchemy.pool.NullPool
        )

        def drop_table_if_exists():
            # Очистка собственной таблицы даже при неудачной проверке.
            # Перед изменяющим DROP — сверка фактической базы (новое соединение).
            with psycopg.connect(**self.cfg.connection_params()) as conn:
                with conn.cursor() as cur:
                    pg_config.assert_actual_database_psycopg(conn, pg_config.TEST_DB_NAME)
                    cur.execute(
                        "SELECT to_regclass(%s)", (f"public.{table}",)
                    )
                    if cur.fetchone()[0] is not None:
                        cur.execute(f'DROP TABLE public."{table}"')
                conn.commit()

        self.addCleanup(drop_table_if_exists)
        try:
            with engine.connect() as conn:
                pg_config.assert_actual_database_sqlalchemy(conn, pg_config.TEST_DB_NAME)
                conn.commit()  # как в migrations/env.py
                conn.execute(sqlalchemy.text(f'CREATE TABLE "{table}" (id integer)'))
                conn.commit()
        finally:
            engine.dispose()
        # Новое независимое подключение: сверяем базу и наличие таблицы.
        with psycopg.connect(**self.cfg.connection_params()) as conn:
            pg_config.assert_actual_database_psycopg(conn, pg_config.TEST_DB_NAME)
            with conn.cursor() as cur:
                cur.execute("SELECT to_regclass(%s)", (f"public.{table}",))
                self.assertIsNotNone(cur.fetchone()[0])
                cur.execute(f'DROP TABLE public."{table}"')
            conn.commit()

    def test_alembic_current_succeeds_on_test(self):
        # Проверяем фактическое выполнение команды (exit 0), а не текст вывода.
        result = subprocess.run(
            [sys.executable, "-m", "alembic", "current"],
            capture_output=True, text=True, timeout=60,
            env={**os.environ, "BOOKING_PG_LIVE_TESTS": "1"},
        )
        self.assertEqual(
            result.returncode, 0,
            "alembic current завершился с ошибкой: " + (result.stdout + result.stderr),
        )

    def test_cycle_script_two_runs(self):
        # Два последовательных запуска цикла: каждый завершается успешно,
        # второй — без конфликтов имён (уникальные имена и таблица версии).
        env = {**os.environ, "BOOKING_PG_LIVE_TESTS": "1"}
        for attempt in (1, 2):
            result = subprocess.run(
                ["bash", "scripts/check_alembic_cycle.sh"],
                capture_output=True, text=True, timeout=180, env=env,
            )
            self.assertEqual(
                result.returncode, 0,
                f"запуск {attempt}: check_alembic_cycle.sh завершился с ошибкой: "
                + (result.stdout + result.stderr),
            )



if __name__ == "__main__":
    unittest.main()
