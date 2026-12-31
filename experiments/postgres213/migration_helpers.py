"""Frozen-DDL executor; only schema placeholder interpolation, no app models."""

import os

from alembic import op

from experiments.postgres213.guard import (
    APP,
    MIGRATOR,
    GuardError,
    require_empty,
    target,
    verify_cursor,
)


def namespace():
    t, _ = target(MIGRATOR)
    return t.schema


def execute(*statements):
    c = op.get_bind()
    schema = namespace()
    for stmt in statements:
        c.exec_driver_sql(stmt.replace("booking_core.", f'"{schema}".'))


def grant(names, *, append_only=(), deletable=()):
    for name in names:
        perms = "SELECT,INSERT" if name in append_only else "SELECT,INSERT,UPDATE"
        if name in deletable:
            perms += ",DELETE"
        execute(f"GRANT {perms} ON booking_core.{name} TO {APP}")
    # Identities use sequences; no DDL or schema ownership granted.
    execute(f'GRANT USAGE,SELECT ON ALL SEQUENCES IN SCHEMA "{namespace()}" TO {APP}')


def allow_downgrade():
    if os.environ.get("TP213_DISPOSABLE") != "1":
        raise GuardError("Downgrade requires explicit TP213_DISPOSABLE=1")
    t, _ = target(MIGRATOR)
    conn = op.get_bind().connection.driver_connection
    with conn.cursor() as cur:
        verify_cursor(cur, t, require_disposable=True)
        require_empty(cur, t)
