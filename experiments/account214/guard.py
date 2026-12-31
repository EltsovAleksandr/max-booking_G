"""Only the registered dedicated account experiment may access auth data."""

from dataclasses import replace
import os
from sqlalchemy import create_engine, event
from sqlalchemy.pool import NullPool
from experiments.postgres213.guard import (
    APP,
    MIGRATOR,
    GuardError,
    target,
    verify_cursor,
    require_empty,
    engine,
)

AUTH = "tp214_auth"
HEAD = "p214_02"


def auth_target(env=None):
    env = os.environ if env is None else env
    if env.get("TP214_ENABLE") != "1" or not env.get("TP214_AUTH_PASSWORD"):
        raise GuardError("Explicit account lab configuration required")
    t, url = target(APP, env)
    return replace(t, role=AUTH), url.set(
        username=AUTH, password=env["TP214_AUTH_PASSWORD"]
    )


def auth_engine(env=None):
    t, url = auth_target(env)
    eng = create_engine(
        url,
        poolclass=NullPool,
        hide_parameters=True,
        isolation_level="READ COMMITTED",
        connect_args={
            "connect_timeout": 5,
            "options": "-c statement_timeout=60000 -c lock_timeout=15000 -c search_path=pg_catalog,public",
        },
    )

    @event.listens_for(eng, "connect")
    def check(conn, _):
        try:
            with conn.cursor() as cur:
                verify_cursor(cur, t)
                cur.execute(
                    "SELECT has_schema_privilege(current_user,%s,'CREATE'), pg_has_role(current_user,%s,'MEMBER')",
                    (t.schema, MIGRATOR),
                )
                if any(cur.fetchone()):
                    raise GuardError("Auth role has unexpected DDL rights")
                cur.execute(
                    "SELECT state FROM tp213_control.account_gates WHERE run_id=%s",
                    (t.run,),
                )
                if cur.fetchone() != ("open",):
                    raise GuardError(
                        "Account lab is sealed; reconcile revocations before access"
                    )
                cur.execute(f'SELECT version_num FROM "{t.schema}".alembic_version_213')
                if cur.fetchall() != [(HEAD,)]:
                    raise GuardError("Wrong account revision")
            conn.rollback()
        except BaseException:
            conn.close()
            raise

    eng._tp214_target = t
    return eng


def fixture_start():
    """Independent new disposable namespace, empty before any synthetic setup."""
    t, _ = target(MIGRATOR)
    mg = engine(MIGRATOR, disposable=True)
    try:
        with mg.begin() as c, c.connection.driver_connection.cursor() as cur:
            require_empty(cur, t)
            cur.execute(f'SELECT version_num FROM "{t.schema}".alembic_version_213')
            if cur.fetchall() != [(HEAD,)]:
                raise GuardError("Expected account experiment head")
    finally:
        mg.dispose()
    return t
