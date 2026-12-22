"""Гейт live-тестов PostgreSQL.

Логика включения live-тестов вынесена отдельно, чтобы её можно было
проверять unit-тестами без реального сервера:

- BOOKING_PG_LIVE_TESTS не задан (или не "1") -> skip — live-тесты отключены;
- BOOKING_PG_LIVE_TESTS=1, но BOOKING_PG_TARGET не равен явно "test" ->
  error (fail, не skip); цель не подменяется;
- BOOKING_PG_LIVE_TESTS=1, но конфигурация неполна -> error (fail, не skip);
- BOOKING_PG_LIVE_TESTS=1 и конфигурация полна -> run (фактическое подключение).

Недоступность PostgreSQL проверяется уже в setUp live-тестов и завершается
ошибкой (fail), а не пропуском.
"""

from backend import pg_config


def evaluate(env) -> tuple:
    flag = env.get("BOOKING_PG_LIVE_TESTS")
    if flag != "1":
        return "skip", None, (
            "live-тесты PostgreSQL отключены: задайте BOOKING_PG_LIVE_TESTS=1 "
            "и заполните переменные в .env"
        )
    raw = (env.get("BOOKING_PG_TARGET") or "").strip()
    if raw != "test":
        return "error", None, (
            "BOOKING_PG_LIVE_TESTS=1 требует явной BOOKING_PG_TARGET=test: "
            "live-тесты подключаются только к тестовой базе. Задано: "
            + ("нет значения" if raw == "" else "<не выводится>")
            + ". Цель не подменяется автоматически."
        )
    try:
        cfg = pg_config.PgConfig.from_env(env, database_var="BOOKING_PG_DB_TEST")
    except pg_config.PgConfigError as exc:
        return "error", None, (
            "BOOKING_PG_LIVE_TESTS=1, но конфигурация PostgreSQL неполна: " + str(exc)
        )
    return "run", cfg, ""
