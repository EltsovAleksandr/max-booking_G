"""Единая конфигурация подключения к PostgreSQL (этап 2.2).

Единственный источник параметров подключения для приложения, Alembic и
тестов уровня PostgreSQL. Дублировать конфигурацию в других модулях нельзя.

Подключение собирается из отдельных параметров (host, port, dbname, user,
password) — без URI-строки, поэтому пароли со специальными символами
поддерживаются без ручного URL-кодирования. Для SQLAlchemy URL создаётся
через sqlalchemy.engine.URL.create, который экранирует значения сам.
URI-переменные BOOKING_PG_DSN_* текущей реализацией не поддерживаются и
из .env.example удалены.

Переменные окружения (см. .env.example):
  BOOKING_PG_HOST       хост (обязательно)
  BOOKING_PG_PORT       порт, целое число 1..65535 (обязательно)
  BOOKING_PG_USER       имя роли (обязательно)
  PG_MIGRATOR_PASSWORD  пароль миграционной роли (обязателен, в Git не хранится)
  BOOKING_PG_DB_DEV     имя базы разработки (только booking_dev)
  BOOKING_PG_DB_TEST    имя базы тестов (только booking_test)
  BOOKING_PG_TARGET     цель: dev | test — строго обязательна, автоматического
                        выбора по умолчанию нет

Пароль никогда не попадает в логи, сообщения об ошибках и repr.
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import dotenv_values, load_dotenv

# interpolate=False: значения .env читаются буквально, конструкция ${...}
# не раскрывается. Это согласовано с Docker Compose, где значения из .env
# не интерполируются; иначе пароль вида 'abc${X}def' был бы искажён.
load_dotenv(Path(__file__).resolve().parent.parent / ".env", interpolate=False)

DEV_DB_NAME = "booking_dev"
TEST_DB_NAME = "booking_test"

# database_var -> единственное допустимое имя базы.
DATABASE_VARS = {
    "BOOKING_PG_DB_DEV": DEV_DB_NAME,
    "BOOKING_PG_DB_TEST": TEST_DB_NAME,
}


class PgConfigError(Exception):
    """Понятная ошибка конфигурации или защиты базы.

    Текст исключения не содержит значений секретов и некорректных значений
    параметров (кроме имён баз, которые секретами не являются).
    """


class PgConfig:
    """Параметры одного подключения к PostgreSQL."""

    __slots__ = ("host", "port", "dbname", "user", "password")

    def __init__(self, host: str, port: int, dbname: str, user: str, password: str):
        self.host = host
        self.port = port
        self.dbname = dbname
        self.user = user
        self.password = password

    @classmethod
    def from_env(cls, env=None, *, database_var: str) -> "PgConfig":
        """Собирает конфигурацию из окружения.

        database_var задаёт имя базы явно. Ничего не подставляется по
        умолчанию: автоматического переключения между dev, test и SQLite нет.
        Имя базы обязано соответствовать своему назначению: BOOKING_PG_DB_DEV
        — booking_dev, BOOKING_PG_DB_TEST — booking_test.
        """
        env = os.environ if env is None else env
        names = [
            "BOOKING_PG_HOST",
            "BOOKING_PG_PORT",
            "BOOKING_PG_USER",
            "PG_MIGRATOR_PASSWORD",
            database_var,
        ]
        values = {name: env.get(name) for name in names}
        missing = [name for name in names if not (values[name] or "").strip()]
        if missing:
            raise PgConfigError(
                "Не заданы обязательные переменные окружения PostgreSQL: "
                + ", ".join(missing)
                + ". Заполните их в .env (образец — .env.example)."
            )
        try:
            port = int(values["BOOKING_PG_PORT"].strip())
        except ValueError:
            raise PgConfigError(
                "BOOKING_PG_PORT должен быть целым числом от 1 до 65535."
            ) from None
        if not 1 <= port <= 65535:
            raise PgConfigError("BOOKING_PG_PORT должен быть целым числом от 1 до 65535.")
        dbname = values[database_var].strip()
        expected = DATABASE_VARS.get(database_var)
        if expected is not None and dbname != expected:
            raise PgConfigError(
                f"{database_var} должен указывать на {expected!r}, "
                f"указана база {dbname!r}."
            )
        return cls(
            host=values["BOOKING_PG_HOST"].strip(),
            port=port,
            dbname=dbname,
            user=values["BOOKING_PG_USER"].strip(),
            password=values["PG_MIGRATOR_PASSWORD"],
        )

    def connection_params(self) -> dict:
        """Параметры для psycopg.connect(): пароль отдельным параметром."""
        return {
            "host": self.host,
            "port": self.port,
            "dbname": self.dbname,
            "user": self.user,
            "password": self.password,
        }

    def sqlalchemy_url(self):
        """SQLAlchemy URL для Alembic; спецсимволы экранирует URL.create."""
        from sqlalchemy import URL

        return URL.create(
            "postgresql+psycopg",
            username=self.user,
            password=self.password,
            host=self.host,
            port=self.port,
            database=self.dbname,
        )

    def __repr__(self) -> str:  # пароль намеренно скрыт
        return (
            f"PgConfig(host={self.host!r}, port={self.port}, "
            f"dbname={self.dbname!r}, user={self.user!r}, password=***)"
        )


def read_env_file(path) -> dict:
    """Читает .env без исполнения (dotenv_values), возвращая только заданные ключи.

    Интерполяция отключена (interpolate=False): значения читаются буквально,
    конструкция ${...} внутри значения сохраняется как есть. Это согласовано
    с Docker Compose, где значения из .env не интерполируются. Кавычки:
    одинарные — значение буквально; двойные — раскрывают escape-последовательности
    (например, \t), как в Docker Compose.
    """
    values = dotenv_values(path, interpolate=False)
    # Пустые значения и отсутствующие ключи считаются незаданными —
    # так же, как PgConfig.from_env обрабатывает пустые значения окружения.
    return {
        key: value
        for key, value in values.items()
        if value is not None and value != ""
    }


def resolve_target(env=None) -> tuple:
    """Выбирает базу строго по явно заданной BOOKING_PG_TARGET (dev | test).

    Автоматический выбор dev при отсутствии переменной запрещён. Имя базы
    проверяется на соответствие назначению ещё до подключения.
    """
    env = os.environ if env is None else env
    raw = env.get("BOOKING_PG_TARGET")
    if not (raw or "").strip():
        raise PgConfigError(
            "Не задана BOOKING_PG_TARGET (dev или test). Автоматический выбор "
            "целевой базы запрещён: укажите цель явно в .env или в командной строке."
        )
    target = raw.strip().lower()
    if target not in ("dev", "test"):
        raise PgConfigError(
            "BOOKING_PG_TARGET должен быть dev или test; автоматический выбор запрещён."
        )
    database_var = "BOOKING_PG_DB_DEV" if target == "dev" else "BOOKING_PG_DB_TEST"
    return PgConfig.from_env(env, database_var=database_var), target


def require_test_database(config: PgConfig) -> None:
    """Отказ, если конфигурация указывает не на тестовую базу.

    Выполняется до подключения и до любых изменяющих запросов.
    """
    if config.dbname != TEST_DB_NAME:
        raise PgConfigError(
            f"Тесты PostgreSQL выполняются только на базе {TEST_DB_NAME!r}; "
            f"конфигурация указывает на {config.dbname!r}. "
            "Проверьте BOOKING_PG_DB_TEST в .env и цель BOOKING_PG_TARGET."
        )


def require_dev_database(config: PgConfig) -> None:
    """Отказ, если конфигурация указывает не на базу разработки."""
    if config.dbname != DEV_DB_NAME:
        raise PgConfigError(
            f"Команды разработки работают только с базой {DEV_DB_NAME!r}; "
            f"конфигурация указывает на {config.dbname!r}."
        )


def assert_actual_database_sqlalchemy(connection, expected: str) -> str:
    """Проверка фактической базы для SQLAlchemy Connection (SELECT current_database()).

    Ошибка поднимается немедленно — вызов предназначен для исполнения сразу
    после подключения, до любых изменяющих запросов.
    """
    import sqlalchemy

    # Явная проверка интерфейса (не перехват ошибок): sqlalchemy-соединение
    # умеет execute() и возвращает результат со scalar_one().
    if getattr(connection, "execute", None) is None:
        raise TypeError(
            "assert_actual_database_sqlalchemy ожидает SQLAlchemy Connection "
            f"(интерфейс execute), получен {type(connection).__name__}."
        )
    actual = connection.execute(
        sqlalchemy.text("SELECT current_database()")
    ).scalar_one()
    return _check(actual, expected)


def assert_actual_database_psycopg(connection, expected: str) -> str:
    """Проверка фактической базы для psycopg Connection (SELECT current_database()).

    Ошибка поднимается немедленно — вызов предназначен для исполнения сразу
    после подключения, до любых изменяющих запросов.
    """
    import psycopg

    # Явная проверка интерфейса (не перехват ошибок): psycopg-соединение
    # умеет cursor() — контекстный менеджер с execute/fetchone.
    cursor = getattr(connection, "cursor", None)
    if cursor is None:
        raise TypeError(
            "assert_actual_database_psycopg ожидает psycopg Connection "
            f"(интерфейс cursor), получен {type(connection).__name__}."
        )
    with cursor() as cur:
        cur.execute("SELECT current_database()")
        actual = cur.fetchone()[0]
    return _check(actual, expected)


def assert_actual_database(connection, expected: str) -> str:
    """Универсальная проверка: направляет соединение в реализацию драйвера.

    psycopg.Connection обладает одновременно методами execute() и cursor(),
    поэтому сначала проверяется настоящий тип psycopg.Connection (isinstance),
    затем sqlalchemy.engine.Connection. Подменные соединения unit-тестов
    (не принадлежащие реальным классам) распознаются по интерфейсу, причём
    соединение с обоими методами направляется в реализацию psycopg.
    Перехват произвольных ошибок для определения драйвера не используется.
    """
    import psycopg
    import sqlalchemy

    if isinstance(connection, psycopg.Connection):
        return assert_actual_database_psycopg(connection, expected)
    if isinstance(connection, sqlalchemy.engine.Connection):
        return assert_actual_database_sqlalchemy(connection, expected)
    # Фолбэк для подменных соединений unit-тестов: по интерфейсу.
    if getattr(connection, "cursor", None) is not None:
        return assert_actual_database_psycopg(connection, expected)
    if getattr(connection, "execute", None) is not None:
        return assert_actual_database_sqlalchemy(connection, expected)
    raise TypeError(
        "assert_actual_database поддерживает psycopg.Connection и "
        f"sqlalchemy.engine.Connection; получен {type(connection).__name__}."
    )


def _check(actual, expected: str) -> str:
    if actual != expected:
        raise PgConfigError(
            f"Подключение открыто к неожиданной базе {actual!r}, "
            f"ожидалась {expected!r}. Выполнение остановлено до изменений."
        )
    return actual
