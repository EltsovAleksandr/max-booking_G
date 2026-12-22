"""Диагностика базы разработки booking_dev: только чтение (этап 2.2).

Запуск из корня проекта (backend доступен как пакет):

    BOOKING_PG_TARGET=dev python -m scripts.check_pg_dev_readonly

Цель задаётся ТОЛЬКО явно: при отсутствии BOOKING_PG_TARGET или при test
выполнение завершается до подключения. Команда открывает подключение
в транзакции READ ONLY, проверяет фактическое имя базы
(current_database()), версию сервера и количество таблиц — никаких DML/DDL:
любая попытка записи в read-only транзакции будет отклонена сервером.
"""

import os
import sys

TARGET = "dev"


def main() -> int:
    # Явная цель: dev требуется, подмена не допускается.
    raw = os.environ.get("BOOKING_PG_TARGET")
    if raw != TARGET:
        print(
            "ОШИБКА: требуется BOOKING_PG_TARGET=dev, задано: "
            + ("нет значения" if raw in (None, "") else "<не выводится>")
            + ". Запуск: BOOKING_PG_TARGET=dev python -m scripts.check_pg_dev_readonly",
            file=sys.stderr,
        )
        return 1

    from backend import pg_config

    try:
        cfg, target = pg_config.resolve_target()
    except pg_config.PgConfigError as exc:
        print(f"ОШИБКА: {exc}", file=sys.stderr)
        return 1

    import psycopg

    try:
        with psycopg.connect(**cfg.connection_params(), connect_timeout=5) as conn:
            # READ ONLY: сервер отклонит любые изменения — гарантия «только чтение».
            conn.execute("BEGIN READ ONLY")
            actual = pg_config.assert_actual_database_psycopg(conn, pg_config.DEV_DB_NAME)
            with conn.cursor() as cur:
                cur.execute("SELECT version()")
                version = cur.fetchone()[0]
                cur.execute(
                    "SELECT count(*) FROM information_schema.tables "
                    "WHERE table_schema = 'public'"
                )
                tables = cur.fetchone()[0]
        # Выход из with с активной read-only транзакцией: psycopg выполняет
        # commit, который для READ ONLY не изменяет данные; зафиксировать
        # нечего — запросы только читали.
    except psycopg.OperationalError:
        print(
            "ОШИБКА: база разработки недоступна: OperationalError. "
            "Проверьте, что запущен docker compose.",
            file=sys.stderr,
        )
        return 1

    print(f"База: {actual}")
    print(f"Сервер: {version.split()[1] if len(version.split()) > 1 else version}")
    print(f"Таблиц в public: {tables}")
    print("Диагностика dev-базы прошла (только чтение).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
