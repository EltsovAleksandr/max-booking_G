"""Fail-closed, opt-in connection guard for the isolated Alembic experiment."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass

from psycopg import sql
from psycopg.errors import LockNotAvailable
from sqlalchemy import create_engine, event
from sqlalchemy.engine import URL, Engine
from sqlalchemy.pool import NullPool

from backend.pg_config import PgConfig, require_test_database

MIGRATOR = "tp213_migrator"
APP = "tp213_app"
ADMIN = "tp213_admin"
GUARD_SCHEMA = "tp213_control"
IDENT = re.compile(r"[0-9a-f]{32}")


class GuardError(ValueError):
    pass


@dataclass(frozen=True)
class Target:
    instance: str
    run: str
    port: int
    role: str

    @property
    def schema(self) -> str:
        return "tp213_" + self.run


def target(role: str, env=None) -> tuple[Target, URL]:
    env = os.environ if env is None else env
    if env.get("TP213_ENABLE") != "1" or env.get("BOOKING_PG_TARGET") != "test":
        raise GuardError("Explicit TP213_ENABLE=1 and BOOKING_PG_TARGET=test required")
    if role not in (MIGRATOR, APP):
        raise GuardError("Invalid experiment role")
    instance, run = env.get("TP213_INSTANCE", ""), env.get("TP213_RUN", "")
    if not IDENT.fullmatch(instance) or not IDENT.fullmatch(run):
        raise GuardError("A registered experiment instance and run are required")
    # Use the existing PgConfig construction/validation, with separate
    # credentials; legacy PG_MIGRATOR_PASSWORD is never reused for 2.13.
    label = "TP213_MIGRATOR_PASSWORD" if role == MIGRATOR else "TP213_APP_PASSWORD"
    values = {
        "BOOKING_PG_HOST": env.get("TP213_HOST"),
        "BOOKING_PG_PORT": env.get("TP213_PORT"),
        "BOOKING_PG_DB_TEST": env.get("BOOKING_PG_DB_TEST"),
        "BOOKING_PG_USER": role,
        "PG_MIGRATOR_PASSWORD": env.get(label),
    }
    cfg = PgConfig.from_env(values, database_var="BOOKING_PG_DB_TEST")
    require_test_database(cfg)
    if cfg.host != "127.0.0.1":
        raise GuardError("Experiment permits only a dedicated IPv4 loopback server")
    return Target(instance, run, cfg.port, role), cfg.sqlalchemy_url()


def verify_cursor(cur, t: Target, *, require_disposable=False):
    """Read-only identity check performed on every physical connection."""
    cur.execute(
        "SELECT current_database(), current_user, session_user, current_setting('server_version_num')::int"
    )
    db, actual, session, version = cur.fetchone()
    if (db, actual, session) != ("booking_test", t.role, t.role) or version != 170012:
        raise GuardError("Wrong database, user or PostgreSQL version")
    cur.execute(
        """
        SELECT r.disposable, n.nspowner = (SELECT oid FROM pg_roles WHERE rolname=%s),
               i.instance_id
        FROM tp213_control.runs r
        JOIN tp213_control.instance i ON i.singleton
        JOIN pg_namespace n ON n.nspname=r.schema_name
        WHERE r.run_id=%s AND r.schema_name=%s
        """,
        (MIGRATOR, t.run, t.schema),
    )
    record = cur.fetchone()
    if record is None or not record[1] or record[2] != t.instance:
        raise GuardError("Unregistered run, wrong schema ownership or wrong instance")
    if require_disposable and not record[0]:
        raise GuardError("Operation requires a registered disposable run")
    cur.execute("""
        SELECT rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls,
            has_database_privilege(current_user,current_database(),'CREATE'),
            has_database_privilege(current_user,current_database(),'TEMP'),
            has_schema_privilege(current_user,'public','CREATE')
        FROM pg_roles WHERE rolname=current_user
        """)
    if any(cur.fetchone()):
        raise GuardError("Experiment role has unexpected elevated privileges")
    cur.execute(
        "SELECT EXISTS(SELECT 1 FROM pg_auth_members WHERE member=(SELECT oid FROM pg_roles WHERE rolname=current_user))"
    )
    if cur.fetchone()[0]:
        raise GuardError("Experiment login must not inherit other roles")
    cur.execute(
        "SELECT pg_has_role(current_user,%s,'MEMBER'), has_schema_privilege(current_user,%s,'CREATE')",
        (MIGRATOR, t.schema),
    )
    member, create = cur.fetchone()
    if t.role == APP and (member or create):
        raise GuardError("Application role must not own or create schema objects")
    if t.role == MIGRATOR and not create:
        raise GuardError("Migrator does not own the registered schema")
    return record[0]


def require_empty(cur, t: Target):
    """Check all ordinary data tables, even those outside the core model.

    Called by the migrator inside its transaction, after verify_cursor.
    Keep locks until commit. Never inspect a foreign relation or its children.
    """
    cur.execute(
        """
        SELECT c.relname, c.relkind
          FROM pg_catalog.pg_class c
          JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
         WHERE n.nspname=%s AND c.relkind IN ('r','p','f','m')
         ORDER BY c.relname
        """,
        (t.schema,),
    )
    for name, kind in cur.fetchall():
        if kind != "r":
            raise GuardError("Unexpected relation in experimental schema")
        if name == "alembic_version_213":
            continue
        table = sql.Identifier(t.schema, name)
        try:
            cur.execute(
                sql.SQL("LOCK TABLE ONLY {} IN SHARE ROW EXCLUSIVE MODE NOWAIT").format(
                    table
                )
            )
        except LockNotAvailable as exc:
            raise GuardError("Experimental schema is busy") from exc
        cur.execute(
            sql.SQL("SELECT EXISTS (SELECT FROM ONLY {} LIMIT 1)").format(table)
        )
        if cur.fetchone()[0]:
            raise GuardError("Experimental schema contains data")


def check_fixture_start():
    """Only for the first setup of a test group. Reconnects may have data."""
    t, _ = target(MIGRATOR)
    migrator = engine(MIGRATOR, disposable=True)
    try:
        with (
            migrator.begin() as conn,
            conn.connection.driver_connection.cursor() as cur,
        ):
            require_empty(cur, t)
            cur.execute(
                sql.SQL("SELECT version_num FROM {}").format(
                    sql.Identifier(t.schema, "alembic_version_213")
                )
            )
            if cur.fetchall() != [("p213_07",)]:
                raise GuardError("Expected migrated head")
    finally:
        migrator.dispose()
    return t


def engine(role: str, env=None, *, disposable=False) -> Engine:
    t, url = target(role, env)
    eng = create_engine(
        url,
        poolclass=NullPool,
        hide_parameters=True,
        isolation_level="READ COMMITTED",
        execution_options={"schema_translate_map": {"booking_core": t.schema}},
        connect_args={
            "connect_timeout": 5,
            "options": "-c statement_timeout=60000 -c lock_timeout=15000 -c search_path=pg_catalog,public",
        },
    )

    @event.listens_for(eng, "connect")
    def check(conn, _):
        try:
            with conn.cursor() as cur:
                verify_cursor(cur, t, require_disposable=disposable)
            conn.rollback()  # Alembic owns the later DDL transaction.
        except BaseException:
            conn.close()
            raise

    eng._tp213_target = t  # internal fixture marker; actual DB verified per connection
    return eng
