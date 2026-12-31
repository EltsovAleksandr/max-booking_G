"""Opt-in regression for the new history on separate registered Docker runs."""

import argparse
import os
from pathlib import Path
import subprocess
import sys
from sqlalchemy import text
from experiments.postgres213 import lab as pg
from experiments.postgres213.guard import APP, MIGRATOR, engine, target, GuardError
from experiments.postgres213.inspection import catalog, data_snapshot, sequence_snapshot
from experiments.postgres213.baseline import fixture
from experiments.account214.guard import HEAD, fixture_start
from experiments.account214.restore_check import load_env, verify_sealed


def snapshot():
    t, _ = target(MIGRATOR)
    e = engine(MIGRATOR)
    try:
        with e.connect() as c:
            tables = (
                c.execute(
                    text(
                        "SELECT tablename FROM pg_tables WHERE schemaname=:s ORDER BY tablename"
                    ),
                    {"s": t.schema},
                )
                .scalars()
                .all()
            )
            # Compare effective ACL entries, not order or NULL versus explicit default.
            rel = c.execute(
                text("""SELECT c.relname,c.relkind,pg_get_userbyid(c.relowner),a.grantor,a.grantee,a.privilege_type,a.is_grantable
              FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
              CROSS JOIN LATERAL aclexplode(coalesce(c.relacl,acldefault(CASE WHEN c.relkind='S' THEN 's'::"char" ELSE 'r'::"char" END,c.relowner))) a
              WHERE n.nspname=:s AND c.relkind IN ('r','S','v') ORDER BY 1,2,3,4,5,6,7"""),
                {"s": t.schema},
            ).all()
            cols = c.execute(
                text("""SELECT c.relname,f.attname,a.grantor,a.grantee,a.privilege_type,a.is_grantable FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_attribute f ON f.attrelid=c.oid
              CROSS JOIN LATERAL aclexplode(CASE WHEN cardinality(f.attacl)>0 THEN f.attacl ELSE NULL END) a WHERE n.nspname=:s AND f.attnum>0 AND NOT f.attisdropped ORDER BY 1,2,3,4,5,6"""),
                {"s": t.schema},
            ).all()
            return (
                catalog(c, t.schema),
                rel,
                cols,
                data_snapshot(c, t.schema, tables),
                sequence_snapshot(c, t.schema),
            )
    finally:
        e.dispose()


def run(source, output):
    output.mkdir(mode=0o700, parents=False, exist_ok=False)
    root = Path(__file__).resolve().parents[2]

    def allocate(disposable=True):
        load_env(pg.allocate(source, disposable=disposable))
        load_env(source / "account.env")

    def command(name, *args, ok=True, flags=None, contains=None):
        r = subprocess.run(
            [
                sys.executable,
                "-m",
                "alembic",
                "-c",
                "experiments/account214/alembic.ini",
                *args,
            ],
            cwd=root,
            env={**os.environ, "TP213_DISPOSABLE": "1", **(flags or {})},
            capture_output=True,
            text=True,
            timeout=120,
        )
        (output / (name + ".log")).write_text(r.stdout + r.stderr)
        assert (r.returncode == 0) == ok, (name, r.returncode)
        if contains:
            assert contains in r.stdout + r.stderr, name
        print(name, "exit", r.returncode, flush=True)

    def version(s):
        return s[3]["alembic_version_213"]

    allocate()
    empty = snapshot()
    assert empty[3] == {}
    for name, args, flags, reason in [
        (
            "no-account-opt-in",
            ("upgrade", "head"),
            {"TP214_ENABLE": "0"},
            "Explicit TP214_ENABLE=1",
        ),
        (
            "wrong-target",
            ("upgrade", "head"),
            {"BOOKING_PG_TARGET": "dev"},
            "BOOKING_PG_TARGET=test",
        ),
        ("wrong-run", ("upgrade", "head"), {"TP213_RUN": "0" * 32}, "Unregistered run"),
        ("offline", ("upgrade", "head", "--sql"), {}, "Offline migration"),
        ("stamp", ("stamp", "head"), {}, "Stamp cannot substitute"),
    ]:
        command(name, *args, ok=False, flags=flags, contains=reason)
        assert snapshot() == empty, name
    command("prior-head", "upgrade", "p213_07")
    early = snapshot()
    assert version(early) == ['{"version_num": "p213_07"}']
    command("account-head", "upgrade", "head")
    head = snapshot()
    assert version(head) == ['{"version_num": "' + HEAD + '"}']
    command("repeat-head", "upgrade", "head")
    assert snapshot() == head
    command(
        "no-disposable-flag",
        "downgrade",
        "p213_07",
        ok=False,
        flags={"TP213_DISPOSABLE": "0"},
        contains="Downgrade requires explicit",
    )
    assert snapshot() == head
    t, _ = target(MIGRATOR)
    e = engine(MIGRATOR, disposable=True)
    try:
        with e.begin() as writer:
            writer.exec_driver_sql(
                f'LOCK TABLE "{t.schema}".account_actions IN ROW EXCLUSIVE MODE'
            )
            command(
                "busy",
                "downgrade",
                "p213_07",
                ok=False,
                contains="Experimental schema is busy",
            )
        assert snapshot() == head
    finally:
        e.dispose()
    command("disposable-empty", "downgrade", "p213_07")
    assert snapshot() == early, "Prior catalog/ACL/rows/sequence differ"
    command("reupgrade", "upgrade", "head")
    assert snapshot() == head, "New catalog/ACL/rows/sequence differ"
    print(
        "PASS empty exact p213_07 → p214_02 → p213_07 → p214_02; no implicit downgrade",
        flush=True,
    )
    allocate(False)
    command("protected-head", "upgrade", "head")
    protected = snapshot()
    command(
        "protected-denied",
        "downgrade",
        "p213_07",
        ok=False,
        contains="registered disposable",
    )
    assert snapshot() == protected
    allocate()
    command("populated-prior", "upgrade", "p213_07")
    app = engine(APP, disposable=True)
    try:
        ids = fixture(app)
        populated = snapshot()
        assert populated[3]["bookings"]
        command("populated-upgrade", "upgrade", "head")
        latest = snapshot()
        assert all(
            latest[3][k] == v
            for k, v in populated[3].items()
            if k != "alembic_version_213"
        )
        from backend.booking_core.service import BookingCore

        b = BookingCore(app).my_bookings(ids["client"])[0]
        assert b["id"] == ids["bid"] and b["version"] == 2
        command(
            "populated-denied",
            "downgrade",
            "p213_07",
            ok=False,
            contains="Experimental schema contains data",
        )
        assert snapshot() == latest
        try:
            fixture_start()
        except GuardError as exc:
            assert "contains data" in str(exc)
        else:
            raise AssertionError("Fixture accepted populated account schema")
        verify_sealed()
    finally:
        app.dispose()
    print(
        "PASS populated upgrade retained all prior rows; populated downgrade, fixture and access denied; protected empty downgrade denied",
        flush=True,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("source", type=Path)
    p.add_argument("output", type=Path)
    a = p.parse_args()
    run(a.source, a.output)
