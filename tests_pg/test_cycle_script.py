"""Тесты scripts/check_alembic_cycle.sh.

Два уровня:

1. Негативные сценарии без PostgreSQL: цель BOOKING_PG_TARGET проверяется
   ДО любого подключения — скрипт обязан отклонять отсутствие цели, dev и
   прочие значения (CycleScriptTargetTest).
2. Тест shell-ЛОГИКИ с имитацией PostgreSQL (ShellLogicSimulationTest):
   проверяет успешную ветку сценария, создание/удаление временных файлов и
   сохранение файлов при сбое. ЭТО НЕ ФАКТИЧЕСКИЙ ТЕСТ POSTGRESQL:
   модули psycopg и alembic подменяются заглушками, реального подключения
   к базе не происходит и реальный PostgreSQL не требуется. Фактические
   live-проверки остаются в tests_pg.test_pg_live (гейт BOOKING_PG_LIVE_TESTS).
"""

import os
import shutil
import subprocess
import tempfile
import unittest

SCRIPT = "scripts/check_alembic_cycle.sh"

FULL_ENV = {
    "BOOKING_PG_TARGET": "test",
    "BOOKING_PG_HOST": "127.0.0.1",
    "BOOKING_PG_PORT": "54329",
    "BOOKING_PG_USER": "booking_migrator",
    "PG_MIGRATOR_PASSWORD": "dummy-local-test-only",
    "BOOKING_PG_DB_TEST": "booking_test",
}


class CycleScriptTargetTest(unittest.TestCase):
    def _run(self, target):
        env = {**os.environ}
        env.pop("BOOKING_PG_TARGET", None)
        if target is not None:
            env["BOOKING_PG_TARGET"] = target
        return subprocess.run(
            ["bash", SCRIPT], capture_output=True, text=True, timeout=30, env=env
        )

    def test_dev_target_rejected_before_connecting(self):
        result = self._run("dev")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("BOOKING_PG_TARGET=test", result.stdout + result.stderr)

    def test_missing_target_rejected_before_connecting(self):
        result = self._run(None)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("BOOKING_PG_TARGET=test", result.stdout + result.stderr)

    def test_wrong_target_value_rejected_before_connecting(self):
        result = self._run("staging")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("BOOKING_PG_TARGET=test", result.stdout + result.stderr)


class CycleScriptFailureBeforeApplyTest(unittest.TestCase):
    # Сбой при недоступном PostgreSQL (реальный psycopg): до создания истории.

    def test_failure_without_postgres_leaves_no_files_and_clears_temp(self):
        env = {
            **os.environ,
            **FULL_ENV,
            "BOOKING_PG_PORT": "59999",  # заведомо закрытый порт
        }
        result = subprocess.run(
            ["bash", SCRIPT], capture_output=True, text=True, timeout=60, env=env
        )
        self.assertNotEqual(result.returncode, 0)
        combined = result.stdout + result.stderr
        self.assertIn("Сбой до создания временной истории", combined)
        self.assertNotIn("СОХРАНЕНО ДЛЯ ВОССТАНОВЛЕНИЯ", combined)


class ShellLogicSimulationTest(unittest.TestCase):
    # Shell-логика сценария с ИМИТАЦИЕЙ PostgreSQL (не фактический тест PG).
    # Подменяются модули psycopg (фейковый курсор) и alembic (фейковая команда,
    # проверяющая наличие файла миграции и переключающая состояние имитации).
    # Реального подключения к базе нет и реальный PostgreSQL не требуется.

    @classmethod
    def setUpClass(cls):
        cls.root = tempfile.mkdtemp(prefix="cycle_sim_repo_")
        cls.fake_env = tempfile.mkdtemp(prefix="cycle_sim_fakes_")
        shutil.copytree("backend", os.path.join(cls.root, "backend"),
                        ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree("scripts", os.path.join(cls.root, "scripts"),
                        ignore=shutil.ignore_patterns("__pycache__"))
        with open(os.path.join(cls.fake_env, "psycopg.py"), "w", encoding="utf-8") as f:
            f.write(_FAKE_PSYCOPG)
        pkg = os.path.join(cls.fake_env, "alembic")
        os.makedirs(pkg)
        open(os.path.join(pkg, "__init__.py"), "w").close()
        with open(os.path.join(pkg, "__main__.py"), "w", encoding="utf-8") as f:
            f.write(_FAKE_ALEMBIC)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.root, ignore_errors=True)
        shutil.rmtree(cls.fake_env, ignore_errors=True)

    def _run(self, fail_stage=""):
        state_path = os.path.join(tempfile.mkdtemp(), "state")
        log_path = os.path.join(tempfile.mkdtemp(), "log")
        env = {
            **os.environ,
            **FULL_ENV,
            "PYTHONPATH": self.fake_env,
            "FAKE_STATE_PATH": state_path,
            "FAKE_LOG_PATH": log_path,
            "FAKE_FAIL_STAGE": fail_stage,
        }
        result = subprocess.run(
            ["bash", os.path.join("scripts", "check_alembic_cycle.sh")],
            capture_output=True, text=True, timeout=120, env=env, cwd=self.root,
        )
        return result, log_path

    @staticmethod
    def _saved_paths(combined):
        history = snapshot = None
        for line in combined.splitlines():
            if line.startswith("Временная история миграций: "):
                history = line.split("Временная история миграций: ", 1)[1].strip()
            elif line.startswith("Снимок состояния базы: "):
                snapshot = line.split("Снимок состояния базы: ", 1)[1].strip()
        return history, snapshot

    @staticmethod
    def _log_calls(log_path):
        with open(log_path, encoding="utf-8") as f:
            return f.read().splitlines()

    def test_happy_path_runs_and_cleans_up_artifacts(self):
        result, log_path = self._run()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        combined = result.stdout + result.stderr
        self.assertIn("Предпроверка: цель test", combined)
        self.assertIn("Конфликтов имён нет.", combined)
        self.assertIn("После upgrade:", combined)
        self.assertIn("собственная таблица версии удалена", combined)
        self.assertIn("Список таблиц public и постоянная история не изменились.", combined)
        self.assertIn("Цикл upgrade/downgrade прошёл успешно", combined)
        calls = self._log_calls(log_path)
        self.assertIn("connect", calls)
        self.assertTrue(any(c.startswith("alembic upgrade") for c in calls))
        self.assertTrue(any(c.startswith("alembic downgrade") for c in calls))
        # DROP затрагивает только собственную таблицу версии этого запуска.
        for c in calls:
            if c.startswith("drop "):
                self.assertIn('DROP TABLE public."tmp_version_cycle_', c)
        self.assertFalse(any(c.startswith("drop ") and "tmp_version_cycle_" not in c
                              for c in calls))
        ini_line = [c for c in calls if c.startswith("alembic upgrade")][0]
        history_dir = ini_line.split()[-1]
        self.assertFalse(os.path.exists(history_dir), "временный каталог не удалён")

    def test_upgrade_failure_saves_files_and_prints_recovery(self):
        result, _ = self._run(fail_stage="upgrade")
        self.assertNotEqual(result.returncode, 0)
        combined = result.stdout + result.stderr
        self.assertIn("СОХРАНЕНО ДЛЯ ВОССТАНОВЛЕНИЯ", combined)
        self.assertIn("Состояние базы недостоверно", combined)
        history, snapshot = self._saved_paths(combined)
        self.assertTrue(history and os.path.isdir(history))
        self.assertTrue(snapshot and os.path.isfile(snapshot))
        self.assertTrue(os.path.isfile(os.path.join(history, "alembic.ini")))
        versions = os.path.join(history, "versions")
        # Каталог versions создан ДО записи файла миграции (замечание 1).
        self.assertTrue(os.path.isdir(versions))
        self.assertEqual(len([f for f in os.listdir(versions) if f.endswith(".py")]), 1)
        self.assertIn("to_regclass", combined)
        self.assertIn("downgrade base", combined)
        # Подчистка за тестом.
        shutil.rmtree(history, ignore_errors=True)
        os.remove(snapshot)

    def test_downgrade_failure_saves_files_and_prints_recovery(self):
        result, _ = self._run(fail_stage="downgrade")
        self.assertNotEqual(result.returncode, 0)
        combined = result.stdout + result.stderr
        self.assertIn("СОХРАНЕНО ДЛЯ ВОССТАНОВЛЕНИЯ", combined)
        self.assertIn("Миграция успела примениться", combined)
        history, snapshot = self._saved_paths(combined)
        self.assertTrue(history and os.path.isdir(history))
        self.assertTrue(snapshot and os.path.isfile(snapshot))
        shutil.rmtree(history, ignore_errors=True)
        os.remove(snapshot)


_FAKE_PSYCOPG = """
# Заглушка psycopg для теста shell-логики (НЕ фактический PostgreSQL).
import os


class OperationalError(Exception):
    pass


def _state():
    path = os.environ.get("FAKE_STATE_PATH")
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return "none"


def _log(line):
    path = os.environ.get("FAKE_LOG_PATH")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + os.linesep)


class Cursor:
    def __init__(self):
        self._rows = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, query, params=None):
        q = " ".join(str(query).split())
        state = _state()
        if q == "SELECT current_database()":
            self._rows = [("booking_test",)]
        elif q == "SELECT to_regclass(%s)":
            base = str(params[0]).split("public.", 1)[1]
            if state == "upgraded" and base.startswith("__tmp_probe_"):
                self._rows = [(base,)]
            elif state in ("upgraded", "downgraded") and base.startswith("tmp_version_cycle_"):
                self._rows = [(base,)]
            else:
                self._rows = [(None,)]
        elif q.startswith("SELECT tablename FROM pg_tables"):
            self._rows = []
        elif q.startswith("SELECT version_num FROM public."):
            rev = q.split("tmp_version_cycle_", 1)[1].strip('"')
            self._rows = [(rev,)] if state == "upgraded" else []
        elif q.startswith("SELECT version_num FROM"):
            self._rows = []
        elif q.startswith("SELECT count(*) FROM"):
            self._rows = [(0,)] if state == "downgraded" else [(1,)]
        elif q.startswith("DROP TABLE"):
            _log("drop " + q)
            self._rows = []
        else:
            raise AssertionError("fake psycopg: неизвестный запрос: " + q)

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows


class Connection:
    def __init__(self, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def cursor(self):
        return Cursor()

    def commit(self):
        pass

    def close(self):
        pass


def connect(**kwargs):
    _log("connect")
    return Connection(**kwargs)
"""


_FAKE_ALEMBIC = """
# Заглушка alembic для теста shell-логики (НЕ фактическая миграция).
import configparser
import glob
import os
import sys


def main():
    args = sys.argv[1:]
    if "-c" not in args:
        print("FAKE alembic: ожидается -c <ini>", file=sys.stderr)
        return 1
    ini = args[args.index("-c") + 1]
    if not os.path.isfile(ini):
        print("FAKE alembic: нет файла конфигурации", file=sys.stderr)
        return 1
    cp = configparser.ConfigParser()
    cp.read(ini)
    script_location = cp["alembic"]["script_location"]
    versions = os.path.join(script_location, "versions")
    # Проверка: каталог versions существует и содержит ровно один файл миграции.
    files = sorted(glob.glob(os.path.join(versions, "*.py")))
    if len(files) != 1:
        print("FAKE alembic: в versions ожидается один файл миграции", file=sys.stderr)
        return 1
    mode = args[-2]
    log = os.environ.get("FAKE_LOG_PATH")
    if log:
        with open(log, "a", encoding="utf-8") as f:
            f.write("alembic " + mode + " " + script_location + os.linesep)
    fail_stage = os.environ.get("FAKE_FAIL_STAGE", "")
    if fail_stage == mode:
        print("FAKE alembic: эмулированный сбой", file=sys.stderr)
        return 1
    state_path = os.environ.get("FAKE_STATE_PATH")
    with open(state_path, "w", encoding="utf-8") as f:
        f.write("upgraded" if mode == "upgrade" else "downgraded")
    return 0


sys.exit(main())
"""


if __name__ == "__main__":
    unittest.main()
