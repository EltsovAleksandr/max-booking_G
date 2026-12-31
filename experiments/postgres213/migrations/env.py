"""Experimental history only; SQL generation and dev/production forbidden."""

from alembic import context

from experiments.postgres213.guard import MIGRATOR, GuardError, engine, target

if context.is_offline_mode():
    raise GuardError("Offline migration is prohibited: verify the actual database")
cmd = getattr(context.config.cmd_opts, "cmd", None)
command_name = getattr(cmd[0], "__name__", "") if cmd else ""
if command_name == "stamp":
    raise GuardError("Stamp cannot substitute for real experimental DDL")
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
            # Keep the CLI downgrade and the empty-table locks atomic.
            # Upgrades retain their historical per-revision rollback boundary.
            transaction_per_migration=command_name != "downgrade",
        )
        with context.begin_transaction():
            context.run_migrations()
finally:
    eng.dispose()
