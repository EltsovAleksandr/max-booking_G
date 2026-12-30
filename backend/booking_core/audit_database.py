"""Explicit synthetic PostgreSQL contour; never targets dev or SQLite."""

from __future__ import annotations

import os
import re
import uuid
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.pool import NullPool
from backend.pg_config import (
    PgConfig,
    require_test_database,
    assert_actual_database_sqlalchemy,
)
from .schema import SCHEMA, metadata

SCHEMA_RE = re.compile(r"booking_core_[0-9a-f]{12}")


def test_engine(schema: str, env: dict[str, str] | None = None) -> Engine:
    env = dict(os.environ) if env is None else env
    if env.get("BOOKING_CORE_TESTS") != "1" or env.get("BOOKING_PG_TARGET") != "test":
        raise ValueError("Explicit isolated booking core test target is required")
    if not SCHEMA_RE.fullmatch(schema):
        raise ValueError("Invalid isolated schema")
    cfg = PgConfig.from_env(env, database_var="BOOKING_PG_DB_TEST")
    require_test_database(cfg)
    if cfg.host != "127.0.0.1":
        raise ValueError(
            "Only a dedicated loopback PostgreSQL test server is permitted"
        )
    return create_engine(
        cfg.sqlalchemy_url(),
        poolclass=NullPool,
        hide_parameters=True,
        isolation_level="READ COMMITTED",
        execution_options={"schema_translate_map": {SCHEMA: schema}},
        connect_args={
            "connect_timeout": 5,
            "options": "-c statement_timeout=30000 -c lock_timeout=15000",
        },
    )


def create_test_schema(env: dict[str, str] | None = None) -> tuple[Engine, str]:
    schema = "booking_core_" + uuid.uuid4().hex[:12]
    engine = test_engine(schema, env)
    try:
        with engine.begin() as conn:
            assert_actual_database_sqlalchemy(conn, "booking_test")
            # No IF NOT EXISTS: never reuse or overwrite an existing namespace.
            conn.execute(text(f'CREATE SCHEMA "{schema}"'))
            metadata.create_all(conn, checkfirst=False)
    except BaseException:
        engine.dispose()
        raise
    return engine, schema


def verify_existing_test_schema(engine: Engine, schema: str) -> None:
    if not SCHEMA_RE.fullmatch(schema):
        raise ValueError("Invalid isolated schema")
    with engine.connect() as conn:
        assert_actual_database_sqlalchemy(conn, "booking_test")
        current = conn.execute(
            text("SELECT nspname FROM pg_namespace WHERE nspname=:name"),
            {"name": schema},
        ).scalar_one_or_none()
        if current is None:
            raise ValueError("Isolated schema does not exist")
