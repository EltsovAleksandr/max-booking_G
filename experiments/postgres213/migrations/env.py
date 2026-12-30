"""Experimental history only; SQL generation and dev/production forbidden."""

from alembic import context
from experiments.postgres213.guard import engine, target, MIGRATOR, GuardError

if context.is_offline_mode():
    raise GuardError("Offline migration is prohibited: verify the actual database")
t, _ = target(MIGRATOR)
eng = engine(MIGRATOR)
try:
    with eng.connect() as c:
        context.configure(
            connection=c,
            version_table="alembic_version_213",
            version_table_schema=t.schema,
            target_metadata=None,
            transactional_ddl=True,
            transaction_per_migration=True,
        )
        with context.begin_transaction():
            context.run_migrations()
finally:
    eng.dispose()
