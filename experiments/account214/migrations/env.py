"""Account-only opt-in, with the frozen 2.13 revision locations kept separate."""

import os
from alembic import context
from experiments.postgres213.guard import ADMIN, MIGRATOR, GuardError, engine, target

if os.getenv("TP214_ENABLE") != "1":
    raise GuardError("Explicit TP214_ENABLE=1 required before any account migration")
if context.is_offline_mode():
    raise GuardError("Offline migration is prohibited: verify the actual database")
cmd = getattr(context.config.cmd_opts, "cmd", None)
if cmd and getattr(cmd[0], "__name__", "") == "stamp":
    raise GuardError("Stamp cannot substitute for real experimental DDL")
t, _ = target(MIGRATOR)
eng = engine(MIGRATOR)
try:
    with eng.connect() as c:
        # Only account-prepared, registered, exact local PostgreSQL 17.12 lab.
        owner = c.exec_driver_sql(
            """SELECT pg_get_userbyid(c.relowner) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='tp213_control' AND c.relname='account_gates' AND c.relkind='r'"""
        ).scalar_one_or_none()
        if owner != ADMIN:
            raise GuardError("Registered dedicated account gate required")
        c.rollback()
        context.configure(
            connection=c,
            version_table="alembic_version_213",
            version_table_schema=t.schema,
            target_metadata=None,
            transactional_ddl=True,
            transaction_per_migration=False,
        )
        with context.begin_transaction():
            context.run_migrations()
finally:
    eng.dispose()
