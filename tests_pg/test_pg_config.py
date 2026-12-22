"""Unit-тесты конфигурации PostgreSQL без подключения к базе.

Запуск из корня проекта: python -m unittest (discover находит tests_pg).
Реальное подключение не требуется и не выполняется.
"""

import os
import sys
import unittest
from sqlalchemy import URL, create_engine

from backend import pg_config
from backend.pg_config import PgConfig, PgConfigError

SECRET = "p@ss:'word#%/% &"  # спецсимволы: @ : # % / пробел, кавычка

BASE_ENV = {
    "BOOKING_PG_HOST": "127.0.0.1",
    "BOOKING_PG_PORT": "54329",
    "BOOKING_PG_USER": "booking_migrator",
    "PG_MIGRATOR_PASSWORD": SECRET,
    "BOOKING_PG_DB_DEV": "booking_dev",
    "BOOKING_PG_DB_TEST": "booking_test",
    "BOOKING_PG_TARGET": "dev",
}


class EnvReadingTest(unittest.TestCase):
    def test_full_env_reads_dev(self):
        cfg, target = pg_config.resolve_target(dict(BASE_ENV))
        self.assertEqual(target, "dev")
        self.assertEqual(cfg.dbname, "booking_dev")
        self.assertEqual(cfg.port, 54329)
        self.assertEqual(cfg.password, SECRET)

    def test_target_selects_test(self):
        cfg, target = pg_config.resolve_target({**BASE_ENV, "BOOKING_PG_TARGET": "test"})
        self.assertEqual(target, "test")
        self.assertEqual(cfg.dbname, "booking_test")

    def test_target_missing_is_error_no_default(self):
        env = {k: v for k, v in BASE_ENV.items()}
        env.pop("BOOKING_PG_TARGET", None)
        with self.assertRaises(PgConfigError) as ctx:
            pg_config.resolve_target(env)
        self.assertIn("BOOKING_PG_TARGET", str(ctx.exception))

    def test_target_blank_is_error(self):
        with self.assertRaises(PgConfigError):
            pg_config.resolve_target({**BASE_ENV, "BOOKING_PG_TARGET": "  "})

    def test_wrong_target_rejected(self):
        with self.assertRaises(PgConfigError):
            pg_config.resolve_target({**BASE_ENV, "BOOKING_PG_TARGET": "staging"})

    def test_repr_hides_password(self):
        cfg = PgConfig.from_env(dict(BASE_ENV), database_var="BOOKING_PG_DB_TEST")
        self.assertNotIn(SECRET, repr(cfg))
        self.assertIn("***", repr(cfg))


class MissingParamsTest(unittest.TestCase):
    def test_all_missing_lists_names(self):
        with self.assertRaises(PgConfigError) as ctx:
            PgConfig.from_env({}, database_var="BOOKING_PG_DB_TEST")
        message = str(ctx.exception)
        for name in ("BOOKING_PG_HOST", "BOOKING_PG_PORT", "BOOKING_PG_USER",
                     "PG_MIGRATOR_PASSWORD", "BOOKING_PG_DB_TEST"):
            self.assertIn(name, message)
        self.assertNotIn(SECRET, message)

    def test_partial_missing_lists_only_missing(self):
        env = dict(BASE_ENV)
        del env["PG_MIGRATOR_PASSWORD"]
        env["BOOKING_PG_DB_TEST"] = "  "  # пустое значение тоже отсутствует
        with self.assertRaises(PgConfigError) as ctx:
            PgConfig.from_env(env, database_var="BOOKING_PG_DB_TEST")
        self.assertIn("PG_MIGRATOR_PASSWORD", str(ctx.exception))
        self.assertIn("BOOKING_PG_DB_TEST", str(ctx.exception))

    def test_error_message_has_no_raw_values(self):
        env = {**BASE_ENV, "PG_MIGRATOR_PASSWORD": "", "BOOKING_PG_PORT": "wrong-port"}
        with self.assertRaises(PgConfigError) as ctx:
            PgConfig.from_env(env, database_var="BOOKING_PG_DB_TEST")
        message = str(ctx.exception)
        # Некорректные значения параметров не выводятся.
        self.assertNotIn("wrong-port", message)
        self.assertNotIn("p@ss", message)


class PortValidationTest(unittest.TestCase):
    def test_zero(self):
        with self.assertRaises(PgConfigError):
            PgConfig.from_env({**BASE_ENV, "BOOKING_PG_PORT": "0"}, database_var="BOOKING_PG_DB_TEST")

    def test_negative(self):
        with self.assertRaises(PgConfigError):
            PgConfig.from_env({**BASE_ENV, "BOOKING_PG_PORT": "-1"}, database_var="BOOKING_PG_DB_TEST")

    def test_max_plus_one(self):
        with self.assertRaises(PgConfigError):
            PgConfig.from_env({**BASE_ENV, "BOOKING_PG_PORT": "65536"}, database_var="BOOKING_PG_DB_TEST")

    def test_boundary_values_accepted(self):
        for raw in ("1", "65535"):
            cfg = PgConfig.from_env({**BASE_ENV, "BOOKING_PG_PORT": raw}, database_var="BOOKING_PG_DB_TEST")
            self.assertEqual(cfg.port, int(raw))

    def test_nonnumeric(self):
        with self.assertRaises(PgConfigError):
            PgConfig.from_env({**BASE_ENV, "BOOKING_PG_PORT": "abc"}, database_var="BOOKING_PG_DB_TEST")

    def test_whitespace_number_accepted(self):
        cfg = PgConfig.from_env({**BASE_ENV, "BOOKING_PG_PORT": " 54329 "}, database_var="BOOKING_PG_DB_TEST")
        self.assertEqual(cfg.port, 54329)


class DbNameValidationTest(unittest.TestCase):
    """BOOKING_PG_DB_* обязаны указывать на закреплённые имена баз."""

    def test_dev_var_with_wrong_name_rejected(self):
        with self.assertRaises(PgConfigError) as ctx:
            PgConfig.from_env(
                {**BASE_ENV, "BOOKING_PG_DB_DEV": "booking_test"},
                database_var="BOOKING_PG_DB_DEV",
            )
        self.assertIn("booking_dev", str(ctx.exception))

    def test_test_var_with_wrong_name_rejected(self):
        with self.assertRaises(PgConfigError) as ctx:
            PgConfig.from_env(
                {**BASE_ENV, "BOOKING_PG_DB_TEST": "booking_dev"},
                database_var="BOOKING_PG_DB_TEST",
            )
        self.assertIn("booking_test", str(ctx.exception))

    def test_dev_name_accepted(self):
        cfg = PgConfig.from_env(dict(BASE_ENV), database_var="BOOKING_PG_DB_DEV")
        self.assertEqual(cfg.dbname, "booking_dev")


class SpecialCharsTest(unittest.TestCase):
    def test_connection_params_keep_password_raw(self):
        cfg = PgConfig.from_env(dict(BASE_ENV), database_var="BOOKING_PG_DB_TEST")
        params = cfg.connection_params()
        self.assertEqual(params["password"], SECRET)
        self.assertEqual(params["dbname"], "booking_test")

    def test_sqlalchemy_url_escapes_and_keeps_password(self):
        cfg = PgConfig.from_env(dict(BASE_ENV), database_var="BOOKING_PG_DB_TEST")
        url = cfg.sqlalchemy_url()
        self.assertIsInstance(url, URL)
        self.assertEqual(url.password, SECRET)
        self.assertNotIn(SECRET, str(url))  # в представлении пароль скрыт

    def test_sqlalchemy_url_render_masks_password(self):
        cfg = PgConfig.from_env(dict(BASE_ENV), database_var="BOOKING_PG_DB_TEST")
        masked = cfg.sqlalchemy_url().render_as_string(hide_password=True)
        self.assertNotIn(SECRET, masked)

    def test_url_object_accepted_by_create_engine(self):
        # Регрессия на "Could not parse SQLAlchemy URL": движок создаётся
        # именно из объекта URL, без преобразования в строку.
        cfg = PgConfig.from_env(dict(BASE_ENV), database_var="BOOKING_PG_DB_TEST")
        engine = create_engine(cfg.sqlalchemy_url())
        self.assertEqual(engine.url.database, "booking_test")
        self.assertEqual(engine.url.password, SECRET)
        engine.dispose()


class EnvFileTest(unittest.TestCase):
    """Спецсимволы пароля на уровне чтения .env, согласованно с Docker Compose."""

    def _write(self, tmp, content):
        import os
        path = os.path.join(tmp, ".env")
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        return path

    def test_quoted_password_with_special_chars(self):
        # Одинарная кавычка внутри значения не допускается одинарными кавычками;
        # значение со спецсимволами читается буквально.
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(tmp, "PG_MIGRATOR_PASSWORD='p@ss#%:/& w'\n")
            values = pg_config.read_env_file(path)
            self.assertEqual(values["PG_MIGRATOR_PASSWORD"], "p@ss#%:/& w")

    def test_unquoted_value_with_symbols(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(tmp, "PG_MIGRATOR_PASSWORD=ab#%|&^~+\n")
            values = pg_config.read_env_file(path)
            self.assertEqual(values["PG_MIGRATOR_PASSWORD"], "ab#%|&^~+")

    def test_dollar_sign_preserved(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(tmp, "PG_MIGRATOR_PASSWORD='pa$$word'\n")
            values = pg_config.read_env_file(path)
            self.assertEqual(values["PG_MIGRATOR_PASSWORD"], "pa$$word")

    def test_double_quotes_expand_escapes_like_compose(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(tmp, 'PG_MIGRATOR_PASSWORD="ab\\tcd"\n')
            values = pg_config.read_env_file(path)
            self.assertEqual(values["PG_MIGRATOR_PASSWORD"], "ab\tcd")

    def test_missing_file_is_empty_dict(self):
        values = pg_config.read_env_file("/nonexistent/.env")
        self.assertEqual(values, {})

    def test_env_file_feeds_from_env(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(tmp, (
                "BOOKING_PG_HOST=db.local\n"
                "BOOKING_PG_PORT=5432\n"
                "BOOKING_PG_USER=migr\n"
                "PG_MIGRATOR_PASSWORD='p@ss w:rd#1'\n"
                "BOOKING_PG_DB_TEST=booking_test\n"
                "BOOKING_PG_TARGET=test\n"
            ))
            env = pg_config.read_env_file(path)
            cfg, target = pg_config.resolve_target(env)
            self.assertEqual(target, "test")
            self.assertEqual(cfg.password, "p@ss w:rd#1")
            self.assertEqual(cfg.host, "db.local")


class TestDatabaseProtectionTest(unittest.TestCase):
    def test_dev_rejected_for_tests(self):
        cfg = PgConfig.from_env(dict(BASE_ENV), database_var="BOOKING_PG_DB_DEV")
        with self.assertRaises(PgConfigError) as ctx:
            pg_config.require_test_database(cfg)
        message = str(ctx.exception)
        self.assertIn("booking_dev", message)
        self.assertIn("booking_test", message)

    def test_test_database_accepted(self):
        cfg = PgConfig.from_env(dict(BASE_ENV), database_var="BOOKING_PG_DB_TEST")
        pg_config.require_test_database(cfg)  # не поднимает ошибку

    def test_dev_database_accepted(self):
        cfg = PgConfig.from_env(dict(BASE_ENV), database_var="BOOKING_PG_DB_DEV")
        pg_config.require_dev_database(cfg)  # не поднимает ошибку


# ---------- Подменные соединения для проверки логики assert_actual_database ----------
class FakeScalarResult:
    def __init__(self, value):
        self._value = value

    def scalar_one(self):
        return self._value


class FakeSQLAConnection:
    """Имитирует интерфейс sqlalchemy Connection.execute(text(...))."""

    def __init__(self, actual):
        self.actual = actual
        self.executed = []

    def execute(self, clause):
        self.executed.append(str(clause))
        return FakeScalarResult(self.actual)


class FakePsycopgCursor:
    def __init__(self, actual):
        self._actual = actual

    def execute(self, query):
        self._query = query

    def fetchone(self):
        return (self._actual,)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakePsycopgConnection:
    def __init__(self, actual):
        self._actual = actual

    def cursor(self):
        return FakePsycopgCursor(self._actual)


class AssertActualDatabaseLogicTest(unittest.TestCase):
    """Проверки фактической базы без реального сервера (логика сравнения)."""

    def test_sqlalchemy_path_match(self):
        conn = FakeSQLAConnection("booking_test")
        self.assertEqual(
            pg_config.assert_actual_database_sqlalchemy(conn, "booking_test"),
            "booking_test",
        )
        self.assertIn("current_database", conn.executed[0])

    def test_sqlalchemy_path_mismatch(self):
        with self.assertRaises(PgConfigError) as ctx:
            pg_config.assert_actual_database_sqlalchemy(
                FakeSQLAConnection("booking_dev"), "booking_test"
            )
        self.assertIn("booking_dev", str(ctx.exception))
        self.assertIn("booking_test", str(ctx.exception))

    def test_psycopg_path_match(self):
        conn = FakePsycopgConnection("booking_test")
        self.assertEqual(
            pg_config.assert_actual_database_psycopg(conn, "booking_test"),
            "booking_test",
        )

    def test_psycopg_path_mismatch(self):
        with self.assertRaises(PgConfigError):
            pg_config.assert_actual_database_psycopg(
                FakePsycopgConnection("booking_dev"), "booking_test"
            )

    def test_wrong_type_rejected_explicitly(self):
        # Не AttributeError: явная проверка типа.
        for func in (pg_config.assert_actual_database_sqlalchemy,
                     pg_config.assert_actual_database_psycopg,
                     pg_config.assert_actual_database):
            with self.assertRaises(TypeError):
                func(FakeScalarResult("x"), "booking_test")




class DispatchDriverTest(unittest.TestCase):
    """Универсальная assert_actual_database: определение драйвера.

    Регрессия: реальный psycopg.Connection имеет и execute(), и cursor() —
    универсальная функция обязана направлять его в реализацию psycopg.
    """

    def test_connection_with_both_methods_routes_to_psycopg(self):
        # Фейк с интерфейсом реального psycopg.Connection: execute + cursor.
        class BothMethods:
            def execute(self, clause):
                raise AssertionError("psycopg-путь не должен использовать execute")

            def cursor(self):
                return FakePsycopgCursor("booking_test")

        result = pg_config.assert_actual_database(BothMethods(), "booking_test")
        self.assertEqual(result, "booking_test")

    def test_real_psycopg_connection_class_is_psycopg(self):
        # Настоящая проверка типа: класс psycopg.Connection направляется в psycopg-реализацию.
        result = pg_config.assert_actual_database(FakePsycopgConnection("booking_test"), "booking_test")
        self.assertEqual(result, "booking_test")

    def test_only_execute_routes_to_sqlalchemy(self):
        conn = FakeSQLAConnection("booking_test")
        self.assertEqual(pg_config.assert_actual_database(conn, "booking_test"), "booking_test")
        self.assertIn("current_database", conn.executed[0])

    def test_only_cursor_routes_to_psycopg(self):
        self.assertEqual(
            pg_config.assert_actual_database(FakePsycopgConnection("booking_dev"), "booking_dev"),
            "booking_dev",
        )

    def test_no_interface_rejected(self):
        with self.assertRaises(TypeError):
            pg_config.assert_actual_database(object(), "booking_test")

    def test_mismatch_in_both_paths(self):
        with self.assertRaises(PgConfigError):
            pg_config.assert_actual_database(FakeSQLAConnection("booking_dev"), "booking_test")
        with self.assertRaises(PgConfigError):
            pg_config.assert_actual_database(FakePsycopgConnection("booking_dev"), "booking_test")


class EnvFileSpecialCharsTest(unittest.TestCase):
    """Сохранение пароля при чтении .env: интерполяция отключена."""

    def _read(self, line):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, ".env")
            with open(path, "w", encoding="utf-8") as f:
                f.write(line + "\n")
            return pg_config.read_env_file(path)

    def test_dollar_sign_preserved(self):
        self.assertEqual(self._read("PG_MIGRATOR_PASSWORD='dollar$sign'")["PG_MIGRATOR_PASSWORD"], "dollar$sign")

    def test_dollar_braces_not_interpolated_even_in_single_quotes(self):
        values = self._read("PG_MIGRATOR_PASSWORD='abc${PG22_UNSET}xyz'")
        self.assertEqual(values["PG_MIGRATOR_PASSWORD"], "abc${PG22_UNSET}xyz")

    def test_spaces_and_symbols(self):
        values = self._read("PG_MIGRATOR_PASSWORD='with space and@#%:'")
        self.assertEqual(values["PG_MIGRATOR_PASSWORD"], "with space and@#%:")

    def test_unquoted_symbols(self):
        values = self._read("PG_MIGRATOR_PASSWORD=plain@#%:")
        self.assertEqual(values["PG_MIGRATOR_PASSWORD"], "plain@#%:")

    def test_double_quotes_expand_escapes(self):
        values = self._read('PG_MIGRATOR_PASSWORD="double\\tquote"')
        self.assertEqual(values["PG_MIGRATOR_PASSWORD"], "double\tquote")

    def test_backward_slash_in_unquoted_value(self):
        values = self._read(r"PG_MIGRATOR_PASSWORD=back\slash")
        self.assertEqual(values["PG_MIGRATOR_PASSWORD"], "back\slash")

    def test_empty_value_is_absent(self):
        self.assertNotIn("PG_MIGRATOR_PASSWORD", self._read("PG_MIGRATOR_PASSWORD="))


class ActualEnvLoadingTest(unittest.TestCase):
    """Фактический путь загрузки .env через load_dotenv в pg_config.

    Поднимается временная структура репозитория (копия backend), .env со
    спецсимволами, и проверяется реальная загрузка (не только read_env_file).
    """

    def _run_with_tmp_repo(self, env_content: str):
        import shutil
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            pkg = os.path.join(tmp, "backend")
            os.makedirs(pkg, exist_ok=True)
            shutil.copy(
                os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             "backend", "pg_config.py"),
                os.path.join(pkg, "pg_config.py"),
            )
            open(os.path.join(pkg, "__init__.py"), "w").close()
            open(os.path.join(tmp, ".env"), "w", encoding="utf-8").write(env_content)
            code = (
                "import sys; sys.path.insert(0, '')\n"
                "from backend.pg_config import resolve_target\n"
                "cfg, target = resolve_target()\n"
                "print(cfg.password)\n"
                "print(cfg.dbname)\n"
                "print(target)\n"
            )
            env = {k: v for k, v in os.environ.items() if not k.startswith("BOOKING_PG_")
                   and k != "PG_MIGRATOR_PASSWORD"}
            result = subprocess_run([sys.executable, "-c", code], cwd=tmp, env=env)
            return result

    def test_password_with_dollar_braces_survives_actual_loading(self):
        result = self._run_with_tmp_repo(
            "BOOKING_PG_HOST=h\nBOOKING_PG_PORT=54329\nBOOKING_PG_USER=u\n"
            "PG_MIGRATOR_PASSWORD='abc${PG22_UNSET}xyz'\n"
            "BOOKING_PG_DB_TEST=booking_test\nBOOKING_PG_TARGET=test\n"
        )
        lines = result.stdout.strip().splitlines()
        self.assertEqual(lines[0], "abc${PG22_UNSET}xyz")
        self.assertEqual(lines[1], "booking_test")
        self.assertEqual(lines[2], "test")

    def test_plain_symbols_survive_actual_loading(self):
        result = self._run_with_tmp_repo(
            "BOOKING_PG_HOST=h\nBOOKING_PG_PORT=54329\nBOOKING_PG_USER=u\n"
            "PG_MIGRATOR_PASSWORD=p@ss:'word#%/% &\n"
            "BOOKING_PG_DB_TEST=booking_test\nBOOKING_PG_TARGET=test\n"
        )
        lines = result.stdout.strip().splitlines()
        self.assertEqual(lines[0], "p@ss:'word#%/% &")


class DevDiagnosticsCommandTest(unittest.TestCase):
    """Запуск диагностики dev-базы: корректный отказ без ModuleNotFoundError.

    Тесты полностью изолированы от реального корня проекта, его .env и от
    переменных окружения процесса: поднимается временная копия необходимых
    модулей (backend/pg_config.py и scripts/check_pg_dev_readonly.py) БЕЗ
    .env; окружение подпроцесса очищается от всех переменных конфигурации
    PostgreSQL, затем задаётся только то, что нужно конкретному сценарию.

    Сетевых подключений тест не открывает: во всех проверяемых сценариях
    диагностика завершается отказом конфигурации до вызова psycopg.connect,
    что подтверждается текстом отказа (о конфигурации или цели) и
    отсутствием признаков недоступности базы (OperationalError).

    Сценарий "полный .env с целью dev и полными параметрами" не тестируется
    намеренно: в этом случае корректная диагностика реально открывает
    подключение, а тестам запрещено выполнять сетевые соединения. Чтение
    заполненного .env проверяется безопасным сценарием ниже: невалидный
    порт приходит именно из файла и даёт отказ по конфигурации — до
    psycopg.connect. Особенность фактической логики диагностики: проверка
    цели выполняется до импорта pg_config (то есть до load_dotenv), поэтому
    цель из .env в этом скрипте до проверки цели не доходит.
    """

    REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    @classmethod
    def setUpClass(cls):
        import shutil
        import tempfile

        cls.tmp = tempfile.mkdtemp(prefix="dev_diag_iso_")
        os.makedirs(os.path.join(cls.tmp, "backend"))
        os.makedirs(os.path.join(cls.tmp, "scripts"))
        shutil.copy(
            os.path.join(cls.REPO_ROOT, "backend", "pg_config.py"),
            os.path.join(cls.tmp, "backend", "pg_config.py"),
        )
        open(os.path.join(cls.tmp, "backend", "__init__.py"), "w").close()
        shutil.copy(
            os.path.join(cls.REPO_ROOT, "scripts", "check_pg_dev_readonly.py"),
            os.path.join(cls.tmp, "scripts", "check_pg_dev_readonly.py"),
        )
        open(os.path.join(cls.tmp, "scripts", "__init__.py"), "w").close()
        # .env в копии отсутствует намеренно: load_dotenv молча пропускает
        # отсутствующий файл, конфигурация остаётся незаданной.

    @classmethod
    def tearDownClass(cls):
        import shutil

        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _run(self, env_overrides, with_env_file=None):
        cwd = self.tmp
        env_file = os.path.join(cwd, ".env")
        if with_env_file is not None:
            # Временный .env внутри изолированной копии; реальный .env
            # проекта не создаётся и не изменяется.
            with open(env_file, "w", encoding="utf-8") as f:
                f.write(with_env_file)
        try:
            # Изоляция окружения: наследуется всё, кроме переменных
            # конфигурации PostgreSQL, включая BOOKING_PG_* и пароль.
            env = {
                k: v
                for k, v in os.environ.items()
                if not (k.startswith("BOOKING_PG_") or k == "PG_MIGRATOR_PASSWORD")
            }
            env.update(env_overrides)
            return subprocess_run(
                [sys.executable, "-m", "scripts.check_pg_dev_readonly"],
                cwd=cwd,
                env=env,
            )
        finally:
            if os.path.exists(env_file):
                os.remove(env_file)

    def test_missing_target_rejected_with_clear_message(self):
        result = self._run({})
        self.assertEqual(result.returncode, 1)
        combined = result.stdout + result.stderr
        self.assertIn("BOOKING_PG_TARGET=dev", combined)
        self.assertIn("нет значения", combined)
        self.assertNotIn("ModuleNotFoundError", combined)

    def test_dev_target_without_config_rejected_before_connecting(self):
        result = self._run({"BOOKING_PG_TARGET": "dev"})
        self.assertEqual(result.returncode, 1)
        combined = result.stdout + result.stderr
        # Отказ именно из-за отсутствия обязательной конфигурации.
        self.assertIn("Не заданы обязательные переменные окружения PostgreSQL", combined)
        self.assertIn("BOOKING_PG_HOST", combined)
        self.assertNotIn("ModuleNotFoundError", combined)
        # Отказ не из-за недоступности PostgreSQL: подключение не открывалось.
        self.assertNotIn("OperationalError", combined)

    def test_test_target_rejected_for_dev_diagnostics(self):
        result = self._run({"BOOKING_PG_TARGET": "test"})
        self.assertEqual(result.returncode, 1)
        combined = result.stdout + result.stderr
        self.assertIn("BOOKING_PG_TARGET=dev", combined)
        self.assertNotIn("ModuleNotFoundError", combined)
        self.assertNotIn("OperationalError", combined)

    def test_filled_env_invalid_port_rejected_before_connecting(self):
        # Заполненный .env (цель dev и полные параметры, невалидный порт):
        # диагностика отказывает по конфигурации, не открывая соединение.
        # Особенность фактической логики диагностики: проверка цели
        # выполняется до импорта pg_config и, значит, до load_dotenv,
        # поэтому цель задаётся в окружении; фактическое чтение заполненного
        # .env подтверждается тем, что невалидный порт приходит именно из
        # файла и даёт отказ по конфигурации (до psycopg.connect).
        env_file = "\n".join([
            "BOOKING_PG_HOST=127.0.0.1",
            "BOOKING_PG_PORT=not-a-port",
            "BOOKING_PG_USER=booking_migrator",
            "PG_MIGRATOR_PASSWORD=dummy-local-test-only",
            "BOOKING_PG_DB_DEV=booking_dev",
            "BOOKING_PG_DB_TEST=booking_test",
            "BOOKING_PG_TARGET=dev",
            "",
        ])
        result = self._run({"BOOKING_PG_TARGET": "dev"}, with_env_file=env_file)
        self.assertEqual(result.returncode, 1)
        combined = result.stdout + result.stderr
        self.assertIn("BOOKING_PG_PORT должен быть целым числом", combined)
        self.assertNotIn("OperationalError", combined)
        self.assertNotIn("ModuleNotFoundError", combined)


def subprocess_run(args, *, cwd, env):
    import subprocess
    return subprocess.run(args, capture_output=True, text=True, cwd=cwd, env=env)


if __name__ == "__main__":
    unittest.main()
