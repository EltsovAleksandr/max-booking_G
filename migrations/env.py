"""Окружение Alembic MAX Booking.

Строка подключения собирается только через backend/pg_config.py:
alembic.ini секретов не содержит. Целевая база (dev | test) выбирается
строго явно через BOOKING_PG_TARGET — автоматического выбора нет.

Защита базы: имя из конфигурации проверяется на соответствие назначению
(booking_dev / booking_test) ещё до подключения, а фактическое имя базы —
через current_database() сразу после подключения и до любых миграций.
Проверочная транзакция завершается (commit) до context.configure(), чтобы
Alembic управлял транзакцией миграций сам и изменения не откатились
при закрытии соединения.
"""

from alembic import context
from sqlalchemy import create_engine, pool

from backend import pg_config

config = context.config

# sqlalchemy.url из alembic.ini намеренно не используется: движок создаётся
# из объекта URL, собранного pg_config (пароль отдельным полем, не строкой).
config.set_main_option("sqlalchemy.url", "")

pg_config_item, target = pg_config.resolve_target()
if target == "test":
    pg_config.require_test_database(pg_config_item)
else:
    pg_config.require_dev_database(pg_config_item)
expected_db = pg_config.TEST_DB_NAME if target == "test" else pg_config.DEV_DB_NAME

# Целевая metadata для автогенерации миграций.
# TODO(этап 2.3): после создания моделей PostgreSQL v2 — новый модуль
# backend/pg_models.py с Base.metadata целевой схемы — импортировать его сюда:
#   from backend.pg_models import metadata as pg_metadata
#   target_metadata = pg_metadata
# Старые SQLite-модели (backend/models.py) целевой PostgreSQL-схемой не являются
# и не импортируются. Пока моделей нет, autogenerate недоступен; первая
# миграция создаётся вручную по docs/booking-core-v2-schema.md.
target_metadata = None


def run_migrations_offline() -> None:
    """Миграции в режиме --sql: нужен только URL (объект URL, не строка)."""
    context.configure(
        url=pg_config_item.sqlalchemy_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = create_engine(pg_config_item.sqlalchemy_url(), poolclass=pool.NullPool)
    try:
        with connectable.connect() as connection:
            # Защита: сверяем фактическое имя базы немедленно после подключения,
            # до любых изменяющих запросов — для обеих целей (dev и test).
            pg_config.assert_actual_database_sqlalchemy(connection, expected_db)
            # Завершаем проверочную транзакцию, чтобы Alembic начал собственную:
            # в SQLAlchemy 2.x SELECT открывает транзакцию, и если её не закрыть,
            # Alembic считает её внешней — миграции могут не зафиксироваться.
            connection.commit()
            context.configure(connection=connection, target_metadata=target_metadata)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
