"""Reproducible real migration cycle, including deliberate DDL conflict.

Uses only a newly registered disposable run; never changes the source conformance
schema, and leaves evidence in the explicitly supplied external directory.
"""

from __future__ import annotations
import argparse
import os
import subprocess
import sys
from pathlib import Path
from sqlalchemy import text
from experiments.postgres213.guard import engine, target, MIGRATOR
from experiments.postgres213.inspection import catalog, acl_snapshot


def run(output: Path):
    output.mkdir(parents=True, exist_ok=False)
    t, _ = target(MIGRATOR)
    e = engine(MIGRATOR, disposable=True)
    s = f'"{t.schema}"'

    def alembic(name, *args, expected=0, flags=None):
        env = {**os.environ, "TP213_DISPOSABLE": "1", **(flags or {})}
        r = subprocess.run(
            [
                sys.executable,
                "-m",
                "alembic",
                "-c",
                "experiments/postgres213/alembic.ini",
                *args,
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        (output / (name + ".log")).write_text(r.stdout + r.stderr)
        if expected == 0:
            assert r.returncode == 0, (name, r.returncode)
        else:
            assert r.returncode != 0, (name, r.returncode)
        print(name, "exit", r.returncode, flush=True)
        return r

    def version(c):
        return (
            c.exec_driver_sql(f"select version_num from {s}.alembic_version_213")
            .scalars()
            .all()
        )

    def state():
        with e.connect() as c:
            return catalog(c, t.schema), acl_snapshot(c, t.schema), version(c)

    try:
        # Guard refuses wrong target before touching any object.
        alembic(
            "wrong-target",
            "upgrade",
            "head",
            expected=1,
            flags={"BOOKING_PG_TARGET": "dev"},
        )
        alembic("no-enable", "upgrade", "head", expected=1, flags={"TP213_ENABLE": "0"})
        alembic("offline", "upgrade", "head", "--sql", expected=1)
        alembic(
            "wrong-run", "upgrade", "head", expected=1, flags={"TP213_RUN": "0" * 32}
        )
        alembic("stamp-not-migration", "stamp", "head", expected=1)
        with e.connect() as c:
            assert not c.execute(
                text("select tablename from pg_tables where schemaname=:s"),
                {"s": t.schema},
            ).all()
        alembic("early", "upgrade", "p213_03")
        with e.begin() as c:
            # Conflict occurs after multiple statements of p213_04 have already run.
            c.exec_driver_sql(
                f"CREATE TABLE {s}.security_factors(synthetic_probe integer)"
            )
        before = state()
        assert before[2] == ["p213_03"]
        r = alembic("injected-ddl-conflict", "upgrade", "head", expected=1)
        assert "already exists" in (r.stdout + r.stderr)
        assert state() == before, "Failed migration leaked DDL or version"
        with e.connect() as c:
            assert (
                c.execute(
                    text("select to_regclass(:name)"),
                    {"name": t.schema + ".profile_sessions"},
                ).scalar_one()
                is None
            )
            assert (
                c.execute(
                    text(
                        "select count(*) from information_schema.columns where table_schema=:s and table_name='channel_links' and column_name='verified_at'"
                    ),
                    {"s": t.schema},
                ).scalar_one()
                == 0
            )
        print(
            "ROLLBACK: version p213_03, full catalog+ACL identical, no partial security DDL",
            flush=True,
        )
        # Exact synthetic probe only, after independently verifying rollback.
        with e.begin() as c:
            c.exec_driver_sql(f"DROP TABLE {s}.security_factors")
        alembic("retry", "upgrade", "head")
        head = state()
        assert head[2] == ["p213_07"]
        alembic("repeat-head", "upgrade", "head")
        assert state() == head
        alembic(
            "downgrade-no-flag",
            "downgrade",
            "base",
            expected=1,
            flags={"TP213_DISPOSABLE": "0"},
        )
        assert state() == head
        alembic("downgrade", "downgrade", "base")
        with e.connect() as c:
            tables = (
                c.execute(
                    text("select tablename from pg_tables where schemaname=:s"),
                    {"s": t.schema},
                )
                .scalars()
                .all()
            )
            assert tables == ["alembic_version_213"], tables
            assert version(c) == []
        alembic("re-upgrade", "upgrade", "head")
        assert state() == head
        print(
            "CYCLE PASS: empty → head → repeat → explicit downgrade base → head; catalog+ACL exact",
            flush=True,
        )
    finally:
        e.dispose()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--output", type=Path, required=True)
    run(p.parse_args().output)
