"""Actual Docker restart and pg_dump/pg_restore. Independent synthetic volumes only."""

import argparse
import os
import shlex
import subprocess
import sys
from pathlib import Path
from uuid import uuid4
from experiments.postgres213 import lab as pg
from experiments.account214 import lab
from experiments.account214.fixtures import Fixture
from experiments.account214.security import Account, Rules, Denied
from experiments.account214.guard import auth_engine, fixture_start
from experiments.postgres213.guard import GuardError
from datetime import timedelta


def load_env(path):
    for line in path.read_text().splitlines():
        if line.startswith("export "):
            k, v = line[7:].split("=", 1)
            os.environ[k] = shlex.split(v)[0]


def migrate(revision="head"):
    subprocess.run(
        [
            sys.executable,
            "-m",
            "alembic",
            "-c",
            "experiments/account214/alembic.ini",
            "upgrade",
            revision,
        ],
        check=True,
    )


def refused(fn, kind, part=None):
    try:
        fn()
    except kind as exc:
        if part is not None and part not in str(exc):
            raise
        return
    raise AssertionError("Expected refusal")


def verify_sealed():
    e = auth_engine()
    try:
        refused(e.connect, GuardError, "sealed")
    finally:
        e.dispose()


def run(root):
    root.mkdir(mode=0o700, parents=False, exist_ok=False)
    source = root / "source"
    stale = root / "stale"
    fresh = root / "fresh"
    started = []
    f = None
    try:
        pg.start(source, empty=True)
        started.append(source)
        lab.prepare(source)
        senv = pg.allocate(source, disposable=True)
        load_env(senv)
        load_env(source / "account.env")
        run = os.environ["TP213_RUN"]
        migrate("p213_07")
        migrate()
        migrate()
        lab.open_empty(source, run)
        fixture_start()
        f = Fixture()
        o = f.person("superadmin")
        peer = f.person()
        org, staff, svc, start = f.business(o, peer)
        quote = f.core.offer_for(o.id, org, staff, svc)["token"]
        b = f.core.create_booking(
            o.id,
            org,
            staff,
            svc,
            start,
            "Synthetic booking",
            None,
            str(uuid4()),
            f.clock(),
            offer_token=quote,
        )
        b = f.core.cancel(o.id, org, b["id"], b["version"], str(uuid4()), f.clock())
        m = f.login(o)
        f.act(o, m, "issue_codes")
        t = f.a.request_login(o.credential, "Desktop", uuid4())
        pg.backup(source, run)
        # Source revocation occurs strictly after the first backup.
        f.act(o, m, "block")
        old = m.token
        f.clock.advance()
        f.a.recover_known(o.credential, uuid4(), otp=o.otp(f.clock()))
        live = f.login(o)
        pending = f.a.request_login(o.credential, "Tablet", uuid4())
        pg.start(stale, empty=True)
        started.append(stale)
        lab.prepare(stale, source)
        tenv = pg.restore(source, stale, run)
        load_env(tenv)
        load_env(stale / "account.env")
        verify_sealed()
        refused(
            lambda: lab.reconcile(source, stale, run),
            ValueError,
            "Stale restored snapshot",
        )
        verify_sealed()
        print(
            "PASS stale backup rejected before access (source revoked after dump)",
            flush=True,
        )
        # Preserve the first dump and hash; take a new backup without writing source rows.
        for suffix in ("dump", "json"):
            (source / f"backup-{run}.{suffix}").rename(
                source / f"backup-{run}.stale.{suffix}"
            )
        load_env(senv)
        load_env(source / "account.env")
        pg.restart(source)
        load_env(senv)
        f.a.db.dispose()
        f.a.app.dispose()
        f.mg.dispose()
        f.app.dispose()
        check = Account(
            f.provider,
            vault=f.vault,
            clock=f.clock,
            rules=Rules(session=timedelta(hours=2)),
        )
        assert check.dashboard(live.token)["profile"] == o.id
        refused(lambda: check.dashboard(old), Denied, "login_required")
        refused(lambda: check.redeem(t.token, uuid4()), Denied, "request_inactive")
        check.db.dispose()
        check.app.dispose()
        print(
            "PASS physical PostgreSQL container restart retained revocation", flush=True
        )
        pg.backup(source, run)
        d = pg.docker()
        schema = "tp213_" + run
        with pg.admin(d, pg.load(source)) as c:
            before = lab.locked_snapshot(c, schema)
        pg.start(fresh, empty=True)
        started.append(fresh)
        lab.prepare(fresh, source)
        newenv = pg.restore(source, fresh, run)
        load_env(newenv)
        load_env(fresh / "account.env")
        verify_sealed()
        lab.reconcile(source, fresh, run)
        final = Account(
            f.provider,
            vault=f.vault,
            clock=f.clock,
            rules=Rules(session=timedelta(hours=2)),
        )
        try:
            refused(lambda: final.dashboard(old), Denied, "login_required")
            refused(lambda: final.dashboard(live.token), Denied, "login_required")
            refused(
                lambda: final.redeem(pending.token, uuid4()), Denied, "request_inactive"
            )
            f.clock.advance()
            new = final.login(o.credential, "Recovery", uuid4(), otp=o.otp(f.clock()))
            assert final.dashboard(new.token)["codes_remaining"] == 0
            from backend.booking_core.service import BookingCore

            core = BookingCore(final.app)
            assert [x["kind"] for x in core.booking_history(o.id, org, b["id"])] == [
                "created",
                "cancelled",
            ]
            assert final.owner_check(new.token, org)
            with pg.admin(d, pg.load(fresh)) as c:
                reconciled = c.execute(
                    "SELECT sessions_revoked,requests_revoked,sets_revoked FROM tp213_control.account_reconciliations WHERE run_id=%s",
                    (run,),
                ).fetchone()
                assert reconciled[0] >= 1 and reconciled[2] >= 1
        finally:
            final.db.dispose()
            final.app.dispose()
        with pg.admin(d, pg.load(source)) as c:
            assert lab.locked_snapshot(c, schema) == before
        print(
            "PASS fresh independent pg_restore, source snapshot unchanged, original sessions/requests/sets retired, fresh MFA, booking history preserved",
            flush=True,
        )
    finally:
        if f:
            f.close()
        for path in reversed(started):
            pg.stop(path)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("root", type=Path)
    run(p.parse_args().root)
