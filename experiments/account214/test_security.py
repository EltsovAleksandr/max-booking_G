"""Real PostgreSQL regressions for the local account prototype; no live data."""

from datetime import timedelta
import multiprocessing as mp
import os
import unittest
from uuid import uuid4
from sqlalchemy import event
from sqlalchemy.exc import DBAPIError
from experiments.account214.fixtures import Fixture
from experiments.account214.guard import fixture_start
from experiments.account214.security import (
    Account,
    Denied,
    Principal,
    SyntheticProvider,
    Vault,
    Rules,
)
from experiments.account214.recovery import RecoveryStore
from experiments.recovery.trusted import Policy, Recovery, Proof, Review
from experiments.postgres213.operations import VariantCore


def setUpModule():
    if os.getenv("TP214_LIVE") == "1":
        fixture_start()


POLICY = Policy(maturity=timedelta(seconds=30), waiting=timedelta(seconds=30))


def race_worker(queue, barrier, now, person, which, args, owner, reviewers):
    """Independent spawn process; only safe status/PID written to IPC."""
    a = None
    pids = []
    try:
        vault = Vault(os.environ["TP214_KEY"])
        provider = SyntheticProvider(vault)
        provider._principals[vault.digest("provider", person.credential)] = Principal(
            person.id, person.link
        )
        a = Account(
            provider,
            vault=vault,
            clock=lambda: now,
            rules=Rules(session=timedelta(hours=2)),
        )

        @event.listens_for(a.db, "begin")
        def pid(c):
            pids.append(c.exec_driver_sql("SELECT pg_backend_pid()").scalar_one())

        barrier.wait(timeout=20)
        if which == "act":
            a.act(*args)
        elif which == "login":
            a.login(person.credential, "Recovery", args[0], **args[1])
        elif which == "trusted":
            RecoveryStore(a, owner, reviewers, policy=POLICY).apply(*args)
        else:
            raise AssertionError("Unknown test worker")
        queue.put(("ok", pids[0], None))
    except Denied as exc:
        queue.put(("refused", pids[0] if pids else None, exc.code))
    except Exception as exc:
        queue.put(("error", pids[0] if pids else None, type(exc).__name__))
    finally:
        if a:
            a.db.dispose()
            a.app.dispose()


class FixtureCase(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.a = self.f.a

    def tearDown(self):
        self.f.close()

    def denied(self, fn, code=None):
        with self.assertRaises(Denied) as exc:
            fn()
        if code:
            self.assertEqual(exc.exception.code, code)

    def count(self, table, p, field="profile_id", extra=""):
        return self.f.q(
            f"SELECT count(*) FROM S.{table} WHERE {field}=:p {extra}", p=p
        )[0][0]

    def owner(self):
        return self.f.person("superadmin")

    def ticket(self, p, m):
        t = self.a.request_login(p.credential, "Desktop", uuid4())
        self.f.act(p, m, "approve", str(t.public_id))
        return t

    def redeem(self, p, t, op=None):
        self.f.clock.advance()
        return self.a.redeem(t.token, op or uuid4(), otp=p.otp(self.f.clock()))

    def parallel(self, specs, owner=None, reviewers=()):
        ctx = mp.get_context("spawn")
        q = ctx.Queue()
        barrier = ctx.Barrier(len(specs))
        procs = [
            ctx.Process(
                target=race_worker,
                args=(
                    q,
                    barrier,
                    self.f.clock(),
                    person,
                    kind,
                    args,
                    owner,
                    tuple(reviewers),
                ),
            )
            for person, kind, args in specs
        ]
        results = []
        try:
            for p in procs:
                p.start()
            for _ in procs:
                results.append(q.get(timeout=40))
            for p in procs:
                p.join(15)
                self.assertEqual(p.exitcode, 0)
        finally:
            for p in procs:
                if p.is_alive():
                    p.terminate()
                    p.join(5)
            q.close()
        self.assertNotIn("error", [r[0] for r in results], results)
        self.assertEqual(len({r[1] for r in results}), len(specs), results)
        print(
            "RACE",
            self._testMethodName,
            "independent_pids=",
            len({r[1] for r in results}),
            "outcomes=",
            sorted((r[0], r[2] or "") for r in results),
            flush=True,
        )
        return results


@unittest.skipUnless(
    os.getenv("TP214_LIVE") == "1", "Explicit account live flag required"
)
class AccountTests(FixtureCase):
    def test_owner_requires_second_factor(self):
        p = self.owner()
        self.denied(lambda: self.f.login(p, mfa=False), "second_factor_required")

    def test_owner_without_platform_role_and_email_phone_require_mfa(self):
        owner = self.f.person()
        self.f.business(owner, self.f.person())
        admin_email = self.f.person("superadmin", channel="email")
        admin_phone = self.f.person("superadmin", channel="phone")
        for p in (owner, admin_email, admin_phone):
            self.denied(lambda: self.f.login(p, mfa=False), "second_factor_required")
            session = self.f.login(p)
            self.assertTrue(self.a.dashboard(session.token)["mfa"])
        self.denied(lambda: self.a.platform_check(self.f.login(owner).token), "denied")

    def test_optional_client_role_promotion_no_escalation(self):
        p = self.f.person()
        s = self.f.login(p, mfa=False)
        org, *_ = self.f.business(p, self.f.person())
        self.denied(lambda: self.a.owner_check(s.token, org), "second_factor_required")
        self.f.q(
            "INSERT INTO S.account_platform_roles VALUES(:p,'superadmin',true)", p=p.id
        )
        self.denied(lambda: self.a.platform_check(s.token), "second_factor_required")
        new = self.f.login(p)
        self.assertTrue(self.a.owner_check(new.token, org))
        self.assertTrue(self.a.platform_check(new.token))

    def test_primary_mapping_no_phone_or_name_merge(self):
        a = self.f.person()
        b = self.f.person()
        a2 = self.f.secondary(a)
        self.assertEqual(self.a.dashboard(self.f.login(a2).token)["profile"], a.id)
        self.assertNotEqual(self.a.dashboard(self.f.login(b).token)["profile"], a.id)
        self.denied(
            lambda: self.a.login("not a credential", "Desktop", uuid4()),
            "invalid_primary",
        )

    def test_otp_reuse_and_expiry(self):
        p = self.owner()
        self.f.clock.advance()
        otp = p.otp(self.f.clock())
        self.a.login(p.credential, "Mobile", uuid4(), otp=otp)
        self.denied(
            lambda: self.a.login(p.credential, "Desktop", uuid4(), otp=otp),
            "factor_invalid_or_used",
        )
        self.f.clock.advance(60)
        self.denied(
            lambda: self.a.login(p.credential, "Desktop", uuid4(), otp=otp),
            "factor_invalid_or_used",
        )

    def test_login_loss_of_response(self):
        p = self.owner()
        self.f.clock.advance()
        otp = p.otp(self.f.clock())
        op = uuid4()
        a = self.a.login(p.credential, "Desktop", op, otp=otp)
        b = self.a.login(p.credential, "Desktop", op, otp=otp)
        self.assertEqual(a, b)
        self.assertEqual(self.count("profile_sessions", p.id), 1)
        self.assertEqual(
            self.count("account_audit", p.id, "owner_id", "AND action='login'"), 1
        )
        self.denied(
            lambda: self.a.login(p.credential, "Tablet", op, otp=otp),
            "operation_conflict",
        )
        self.assertNotIn(a.token, repr(a))

    def test_specific_request_and_second_factor(self):
        p = self.owner()
        m = self.f.login(p)
        a = self.a.request_login(p.credential, "Desktop", uuid4())
        b = self.a.request_login(p.credential, "Tablet", uuid4())
        self.f.act(p, m, "approve", str(a.public_id))
        self.denied(lambda: self.a.redeem(b.token, uuid4()), "request_pending")
        self.denied(lambda: self.a.redeem(a.token, uuid4()), "second_factor_required")
        c = self.redeem(p, a)
        self.assertNotEqual(c.id, m.id)
        self.assertEqual(self.a.dashboard(c.token)["profile"], p.id)
        self.denied(lambda: self.redeem(p, a), "request_inactive")
        self.assertNotIn(a.token, repr(a))

    def test_request_redeem_replay_and_revocation(self):
        p = self.owner()
        m = self.f.login(p)
        t = self.ticket(p, m)
        self.f.clock.advance()
        otp = p.otp(self.f.clock())
        op = uuid4()
        d = self.a.redeem(t.token, op, otp=otp)
        self.assertEqual(d, self.a.redeem(t.token, op, otp=otp))
        self.f.act(p, m, "revoke_session", str(d.id))
        self.denied(lambda: self.a.redeem(t.token, op, otp=otp), "login_required")

    def test_foreign_request_approval_and_wrong_proof(self):
        p = self.owner()
        q = self.f.person()
        m = self.f.login(p)
        n = self.f.login(q)
        t = self.a.request_login(p.credential, "Desktop", uuid4())
        self.denied(
            lambda: self.f.act(q, n, "approve", str(t.public_id)), "request_inactive"
        )
        proof = self.f.proof(p, m, "approve", str(t.public_id))
        self.denied(
            lambda: self.a.act(m.token, "reject", str(t.public_id), proof, uuid4()),
            "confirm_again",
        )
        self.a.act(m.token, "approve", str(t.public_id), proof, uuid4())
        self.assertIsNotNone(self.redeem(p, t))

    def test_expired_request_and_session(self):
        p = self.owner()
        m = self.f.login(p)
        t = self.a.request_login(p.credential, "Desktop", uuid4())
        self.f.clock.advance(121)
        self.denied(
            lambda: self.f.act(p, m, "approve", str(t.public_id)), "request_inactive"
        )
        self.f.clock.advance(7201)
        self.denied(lambda: self.a.dashboard(m.token), "login_required")

    def test_expired_and_consumed_step(self):
        p = self.owner()
        m = self.f.login(p)
        pr = self.f.proof(p, m, "issue_codes")
        self.f.clock.advance(301)
        self.denied(
            lambda: self.a.act(m.token, "issue_codes", "", pr, uuid4()), "confirm_again"
        )
        pr = self.f.proof(p, m, "issue_codes")
        op = uuid4()
        result = self.a.act(m.token, "issue_codes", "", pr, op)
        self.assertEqual(len(result["codes"]), 10)
        retry = self.a.act(m.token, "issue_codes", "", pr, op)
        self.assertNotIn("codes", retry)
        self.denied(
            lambda: self.a.act(m.token, "issue_codes", "", pr, uuid4()), "confirm_again"
        )

    def test_used_stepup_cannot_be_reset_even_by_direct_write(self):
        p = self.owner()
        m = self.f.login(p)
        proof = self.f.proof(p, m, "issue_codes")
        self.a.act(m.token, "issue_codes", "", proof, uuid4())
        with self.assertRaises(DBAPIError) as err:
            self.f.q("UPDATE S.account_stepups SET used_at=NULL WHERE id=:id", id=proof)
        self.assertEqual(err.exception.orig.sqlstate, "23514")
        self.denied(
            lambda: self.a.act(m.token, "issue_codes", "", proof, uuid4()),
            "confirm_again",
        )

    def test_code_reissue_and_storage_no_plaintext(self):
        p = self.owner()
        m = self.f.login(p)
        a = self.f.act(p, m, "issue_codes")["codes"]
        b = self.f.act(p, m, "issue_codes")["codes"]
        self.assertEqual(len(set(a + b)), 20)
        self.denied(
            lambda: self.a.login(p.credential, "Recovery", uuid4(), backup=a[0]),
            "factor_invalid_or_used",
        )
        self.a.login(p.credential, "Recovery", uuid4(), backup=b[0])
        self.denied(
            lambda: self.a.login(p.credential, "Recovery", uuid4(), backup=b[0]),
            "factor_invalid_or_used",
        )
        self.assertEqual(self.a.dashboard(m.token)["codes_remaining"], 9)
        for table in (
            "account_actions",
            "account_audit",
            "account_outbox",
            "login_events",
            "account_factor_material",
        ):
            data = str(self.f.q(f"SELECT row_to_json(t)::text FROM S.{table} t"))
            for secret in a + b + [p.secret, p.credential, m.token]:
                self.assertNotIn(secret, data)

    def test_block_recover_preserves_history_roles(self):
        p = self.owner()
        q = self.f.person()
        org, staff, svc, start = self.f.business(p, q)
        org2, *_ = self.f.business(p, q)
        offer = self.f.core.offer_for(p.id, org, staff, svc)["token"]
        b = self.f.core.create_booking(
            p.id,
            org,
            staff,
            svc,
            start,
            "Synthetic booking",
            None,
            str(uuid4()),
            self.f.clock(),
            offer_token=offer,
        )
        b = self.f.core.cancel(
            p.id, org, b["id"], b["version"], str(uuid4()), self.f.clock()
        )
        m = self.f.login(p)
        d = self.redeem(p, self.ticket(p, m))
        pending = self.a.request_login(p.credential, "Tablet", uuid4())
        VariantCore(self.f.app).transfer_primary(p.id, org, p.id, q.id, self.f.clock())
        self.denied(lambda: self.a.owner_check(d.token, org), "denied")
        self.assertTrue(self.a.owner_check(d.token, org2))
        self.f.act(p, m, "block")
        self.denied(lambda: self.a.dashboard(m.token), "login_required")
        self.denied(lambda: self.a.dashboard(d.token), "login_required")
        self.f.clock.advance()
        self.a.recover_known(p.credential, uuid4(), otp=p.otp(self.f.clock()))
        new = self.f.login(p)
        self.denied(lambda: self.a.redeem(pending.token, uuid4()), "request_inactive")
        self.denied(lambda: self.a.dashboard(m.token), "login_required")
        self.denied(lambda: self.a.owner_check(new.token, org), "denied")
        self.assertTrue(self.a.owner_check(new.token, org2))
        self.assertEqual(
            [x["kind"] for x in self.f.core.booking_history(p.id, org, b["id"])],
            ["created", "cancelled"],
        )

    def test_revoke_all_is_not_block_and_never_revives_requests(self):
        p = self.owner()
        m = self.f.login(p)
        d = self.redeem(p, self.ticket(p, m))
        pending = self.a.request_login(p.credential, "Tablet", uuid4())
        self.f.act(p, m, "revoke_all")
        for old in (m, d):
            self.denied(lambda: self.a.dashboard(old.token), "login_required")
        self.denied(lambda: self.redeem(p, pending), "request_inactive")
        self.assertEqual(
            self.f.q("SELECT is_active FROM S.user_profiles WHERE id=:p", p=p.id),
            [(True,)],
        )
        self.assertEqual(
            self.count("profile_sessions", p.id, extra="AND revoked_at IS NULL"), 0
        )
        self.assertEqual(
            self.count("account_audit", p.id, "owner_id", "AND action='revoke_all'"), 1
        )
        self.assertEqual(
            self.count("account_outbox", p.id, "recipient_id", "AND kind='revoke_all'"),
            1,
        )
        new = self.f.login(p)
        self.assertTrue(self.a.platform_check(new.token))
        self.denied(lambda: self.a.dashboard(d.token), "login_required")

    def test_unlink_and_relink_do_not_revive_request(self):
        p = self.owner()
        p2 = self.f.secondary(p)
        m = self.f.login(p2)
        old = self.f.login(p)
        t = self.a.request_login(p.credential, "Desktop", uuid4())
        self.f.act(p2, m, "unlink", str(p.link))
        self.denied(lambda: self.a.dashboard(old.token), "login_required")
        self.denied(lambda: self.a.redeem(t.token, uuid4()), "invalid_primary")
        self.f.q("UPDATE S.channel_links SET is_active=true WHERE id=:l", l=p.link)
        self.denied(lambda: self.a.redeem(t.token, uuid4()), "request_inactive")
        self.denied(lambda: self.a.dashboard(old.token), "login_required")

    def test_direct_channel_change_retires_unapproved_ticket(self):
        p = self.owner()
        self.f.secondary(p)
        t = self.a.request_login(p.credential, "Desktop", uuid4())
        self.f.q("UPDATE S.channel_links SET is_active=false WHERE id=:l", l=p.link)
        self.f.q("UPDATE S.channel_links SET is_active=true WHERE id=:l", l=p.link)
        m = self.f.login(p)
        self.denied(
            lambda: self.f.act(p, m, "approve", str(t.public_id)), "request_inactive"
        )

    def test_rollback_after_state_before_audit(self):
        p = self.owner()
        m = self.f.login(p)
        proof = self.f.proof(p, m, "issue_codes")
        op = uuid4()

        def boom():
            raise RuntimeError("synthetic fault")

        self.a.fault = boom
        with self.assertRaises(RuntimeError):
            self.a.act(m.token, "issue_codes", "", proof, op)
        self.assertEqual(self.count("recovery_code_sets", p.id), 0)
        self.assertEqual(
            self.count("account_audit", p.id, "owner_id", "AND action='issue_codes'"), 0
        )
        self.a.fault = lambda: None
        self.assertEqual(
            len(self.a.act(m.token, "issue_codes", "", proof, op)["codes"]), 10
        )

    def test_recovery_with_remaining_backup_requires_new_login(self):
        p = self.owner()
        m = self.f.login(p)
        codes = self.f.act(p, m, "issue_codes")["codes"]
        self.f.act(p, m, "block")
        op = uuid4()
        self.a.recover_known(p.credential, op, backup=codes[0])
        self.a.recover_known(p.credential, op, backup=codes[0])
        self.assertEqual(
            self.count("profile_sessions", p.id, extra="AND revoked_at IS NULL"), 0
        )
        self.denied(
            lambda: self.a.login(p.credential, "Recovery", uuid4(), backup=codes[0]),
            "factor_invalid_or_used",
        )
        new = self.a.login(p.credential, "Recovery", uuid4(), backup=codes[1])
        self.assertTrue(self.a.platform_check(new.token))

    def test_factor_revoke_stops_existing_sessions(self):
        p = self.owner()
        m = self.f.login(p)
        self.f.q(
            "UPDATE S.security_factors SET revoked_at=greatest(created_at,:now) WHERE profile_id=:p",
            p=p.id,
            now=self.f.clock(),
        )
        self.denied(lambda: self.a.dashboard(m.token), "login_required")

    def test_superadmin_feed_only_safe_fields(self):
        p = self.owner()
        s = self.f.login(p)
        d = self.a.dashboard(s.token)
        self.assertEqual(d["history"][0]["approximate_location"], None)
        self.assertEqual(
            set(d["links"][0]), {"id", "channel", "is_active", "verified_at"}
        )
        self.assertNotIn(s.token, str(d))

    def test_code_race_processes(self):
        p = self.owner()
        m = self.f.login(p)
        code = self.f.act(p, m, "issue_codes")["codes"][0]
        r = self.parallel(
            [
                (p, "login", (uuid4(), {"backup": code})),
                (p, "login", (uuid4(), {"backup": code})),
            ]
        )
        self.assertEqual(sorted(x[0] for x in r), ["ok", "refused"])
        self.assertEqual(self.count("profile_sessions", p.id), 2)
        self.assertEqual(
            self.f.q(
                "SELECT count(*) FROM S.recovery_codes c JOIN S.recovery_code_sets z ON z.id=c.set_id WHERE z.profile_id=:p AND c.used_at IS NOT NULL",
                p=p.id,
            )[0][0],
            1,
        )
        self.assertEqual(
            self.count("account_audit", p.id, "owner_id", "AND action='login'"), 2
        )
        self.assertEqual(
            self.count("account_outbox", p.id, "recipient_id", "AND kind='login'"), 2
        )

    def test_login_retry_same_operation_processes(self):
        p = self.owner()
        self.f.clock.advance()
        op = uuid4()
        otp = p.otp(self.f.clock())
        args = (op, {"otp": otp})
        r = self.parallel([(p, "login", args), (p, "login", args)])
        self.assertEqual(sorted(x[0] for x in r), ["ok", "ok"])
        self.assertEqual(self.count("profile_sessions", p.id), 1)
        self.assertEqual(
            self.count("account_audit", p.id, "owner_id", "AND action='login'"), 1
        )
        self.assertEqual(
            self.count("account_outbox", p.id, "recipient_id", "AND kind='login'"), 1
        )

    def test_block_versus_login_processes(self):
        p = self.owner()
        m = self.f.login(p)
        proof = self.f.proof(p, m, "block")
        self.f.clock.advance()
        otp = p.otp(self.f.clock())
        r = self.parallel(
            [
                (p, "act", (m.token, "block", "", proof, uuid4())),
                (p, "login", (uuid4(), {"otp": otp})),
            ]
        )
        self.assertIn("ok", [x[0] for x in r])
        self.assertEqual(
            self.count("profile_sessions", p.id, extra="AND revoked_at IS NULL"), 0
        )
        self.assertEqual(
            self.f.q("SELECT is_active FROM S.user_profiles WHERE id=:p", p=p.id),
            [(False,)],
        )
        self.assertEqual(
            self.count("account_audit", p.id, "owner_id", "AND action='block'"), 1
        )
        self.assertEqual(
            self.count("account_outbox", p.id, "recipient_id", "AND kind='block'"), 1
        )
        self.assertEqual(
            self.count("account_audit", p.id, "owner_id", "AND action='login'"),
            self.count("profile_sessions", p.id),
        )
        self.assertEqual(
            self.count("account_outbox", p.id, "recipient_id", "AND kind='login'"),
            self.count("profile_sessions", p.id),
        )

    def test_approval_versus_revoke_processes(self):
        p = self.owner()
        m = self.f.login(p)
        other = self.f.login(p, "Tablet")
        t = self.a.request_login(p.credential, "Desktop", uuid4())
        ap = self.f.proof(p, m, "approve", str(t.public_id))
        rv = self.f.proof(p, other, "revoke_session", str(m.id))
        r = self.parallel(
            [
                (p, "act", (m.token, "approve", str(t.public_id), ap, uuid4())),
                (p, "act", (other.token, "revoke_session", str(m.id), rv, uuid4())),
            ]
        )
        self.assertIn("ok", [x[0] for x in r])
        approved = sum(x[0] == "ok" for x in r) - 1
        # If revoke linearizes first, no approval exists to revoke; the ticket
        # remains pending but the old device and its proof cannot approve it.
        # If approval linearizes first, the revocation trigger retires it.
        self.denied(
            lambda: self.redeem(p, t),
            "request_inactive" if approved else "request_pending",
        )
        self.denied(
            lambda: self.a.act(m.token, "approve", str(t.public_id), ap, uuid4()),
            "login_required",
        )
        self.assertEqual(
            self.count(
                "account_audit", p.id, "owner_id", "AND action='revoke_session'"
            ),
            1,
        )
        self.assertEqual(
            self.f.q(
                "SELECT count(*) FROM S.login_requests WHERE profile_id=:p AND revoked_at IS NOT NULL",
                p=p.id,
            )[0][0],
            approved,
        )
        self.assertEqual(
            self.f.q(
                "SELECT approved_session_id,consumed_at FROM S.login_requests WHERE profile_id=:p",
                p=p.id,
            ),
            [(m.id if approved else None, None)],
        )
        self.assertEqual(
            self.count("account_audit", p.id, "owner_id", "AND action='approve'"),
            approved,
        )
        self.assertEqual(
            self.count(
                "account_outbox",
                p.id,
                "recipient_id",
                "AND kind IN ('approve','revoke_session')",
            ),
            0,
        )
        self.assertEqual(
            self.count("profile_sessions", p.id, extra="AND revoked_at IS NULL"), 1
        )


@unittest.skipUnless(
    os.getenv("TP214_LIVE") == "1", "Explicit account live flag required"
)
class TrustedTests(FixtureCase):
    def setup_recovery(self, n=3):
        self.o = self.owner()
        self.contacts = [self.f.person() for _ in range(n)]
        self.reviewers = [self.f.person("reviewer"), self.f.person("reviewer")]
        self.people = [self.o, *self.contacts, *self.reviewers]
        self.sessions = {p.id: self.f.login(p) for p in self.people}
        self.r = RecoveryStore(
            self.a, self.o.id, [p.id for p in self.reviewers], policy=POLICY
        )
        self.ids = []

    def args(self, p, act, arg, op=None):
        target = self.r.target(self.o.id, act, arg)
        s = self.sessions[p.id]
        proof = self.f.proof(p, s, "recovery_" + act, target)
        return (s.token, act, arg, proof, op or uuid4())

    def runop(self, p, act, arg):
        return self.r.apply(*self.args(p, act, arg))

    def invite(self, p):
        inv = self.runop(self.o, "invite", p.id)["object"]
        self.runop(p, "accept", inv)
        self.ids.append(inv)
        return inv

    def arm(self):
        self.runop(self.o, "arm", {"version": len(self.ids), "invitations": self.ids})
        self.f.clock.advance(31)

    def count_events(self, action):
        return self.count(
            "account_recovery_events", self.o.id, "owner_id", f"AND action='{action}'"
        )

    def open(self):
        return self.runop(self.reviewers[0], "open", None)["object"]

    def evidence(self, key, identity=True, delivery=True):
        s = self.sessions[self.reviewers[1].id]
        if identity:
            self.r.evidence(s.token, key, identity=True, operation=uuid4())
        if delivery:
            self.r.evidence(s.token, key, delivery_link=self.o.link, operation=uuid4())

    def test_third_place_race(self):
        self.setup_recovery(4)
        self.invite(self.contacts[0])
        self.invite(self.contacts[1])
        x, y = self.contacts[2:]
        args1 = self.args(self.o, "invite", x.id)
        args2 = self.args(self.o, "invite", y.id)
        r = self.parallel(
            [(self.o, "trusted", args1), (self.o, "trusted", args2)],
            self.o.id,
            [p.id for p in self.reviewers],
        )
        self.assertEqual(sorted(x[0] for x in r), ["ok", "refused"])
        self.assertEqual(self.count_events("invite"), 3)
        self.assertEqual(
            self.count(
                "account_audit", self.o.id, "owner_id", "AND action='trusted_invite'"
            ),
            3,
        )
        self.assertEqual(
            len(self.r.view(self.sessions[self.o.id].token)["contacts"]), 3
        )
        self.assertEqual(
            self.f.q(
                "SELECT count(*) FROM S.account_recovery_notices WHERE owner_id=:p AND kind='invite'",
                p=self.o.id,
            )[0][0],
            6,
        )

    def test_open_race_and_replay(self):
        self.setup_recovery(1)
        self.invite(self.contacts[0])
        self.arm()
        a, b = self.reviewers
        x = self.args(a, "open", None)
        y = self.args(b, "open", None)
        r = self.parallel(
            [(a, "trusted", x), (b, "trusted", y)],
            self.o.id,
            [p.id for p in self.reviewers],
        )
        self.assertEqual(sorted(z[0] for z in r), ["ok", "refused"])
        self.assertEqual(self.count_events("open"), 1)
        self.assertEqual(
            self.count(
                "account_audit", self.o.id, "owner_id", "AND action='trusted_open'"
            ),
            1,
        )
        for z in (x, y):
            try:
                res = self.r.apply(*z)
                self.assertTrue(res["replayed"])
                break
            except Denied:
                continue
        else:
            self.fail("Opening operation did not replay")
        self.assertEqual(
            self.f.q(
                "SELECT count(*) FROM S.account_recovery_notices WHERE owner_id=:p AND kind='open'",
                p=self.o.id,
            )[0][0],
            2,
        )

    def test_same_open_and_vote_retried_in_processes(self):
        self.setup_recovery(1)
        p = self.contacts[0]
        self.invite(p)
        self.arm()
        a = self.reviewers[0]
        ids = [r.id for r in self.reviewers]
        args = self.args(a, "open", None)
        r = self.parallel([(a, "trusted", args), (a, "trusted", args)], self.o.id, ids)
        self.assertEqual(sorted(x[0] for x in r), ["ok", "ok"])
        key = self.r.apply(*args)["object"]
        vote = self.args(p, "approve", key)
        r = self.parallel([(p, "trusted", vote), (p, "trusted", vote)], self.o.id, ids)
        self.assertEqual(sorted(x[0] for x in r), ["ok", "ok"])
        self.assertTrue(self.r.apply(*vote)["replayed"])
        self.assertEqual(self.count_events("open"), 1)
        self.assertEqual(self.count_events("approve"), 1)
        self.assertEqual(
            self.count(
                "account_audit", self.o.id, "owner_id", "AND action='trusted_open'"
            ),
            1,
        )
        self.assertEqual(
            self.count(
                "account_audit", self.o.id, "owner_id", "AND action='trusted_approve'"
            ),
            1,
        )
        self.assertEqual(
            self.f.q(
                "SELECT count(*) FROM S.account_recovery_notices WHERE owner_id=:p AND kind='open'",
                p=self.o.id,
            )[0][0],
            2,
        )
        self.assertEqual(
            self.f.q(
                "SELECT count(*) FROM S.account_recovery_notices WHERE owner_id=:p AND kind='approve'",
                p=self.o.id,
            )[0][0],
            1,
        )
        self.assertTrue(self.r.view(self.sessions[p.id].token)["approved"])
        self.assertEqual(self.count("profile_sessions", self.o.id), 1)

    def test_old_one_factor_session_cannot_view_protected_roster(self):
        owner = self.f.person()
        old = self.f.login(owner, mfa=False)
        reviewers = [self.f.person("reviewer"), self.f.person("reviewer")]
        store = RecoveryStore(
            self.a, owner.id, [p.id for p in reviewers], policy=POLICY
        )
        self.f.q(
            "INSERT INTO S.account_platform_roles VALUES(:p,'superadmin',true)",
            p=owner.id,
        )
        self.denied(lambda: store.view(old.token), "second_factor_required")
        new = self.f.login(owner)
        self.assertEqual(store.view(new.token)["kind"], "owner")
        self.f.q(
            "UPDATE S.account_platform_roles SET active=false WHERE profile_id=:p",
            p=owner.id,
        )
        self.assertEqual(store.view(new.token), {"kind": "unrelated"})

    def test_expired_invitation_cannot_accept_or_arm_stale_roster(self):
        self.setup_recovery(1)
        p = self.contacts[0]
        # Short synthetic lifetime, not a product policy decision.
        from dataclasses import replace

        self.r.policy = replace(POLICY, invitation=timedelta(seconds=30))
        old = self.runop(self.o, "invite", p.id)["object"]
        self.f.clock.advance(31)
        self.denied(lambda: self.runop(p, "accept", old), "recovery_refused")
        self.denied(
            lambda: self.runop(self.o, "arm", {"version": 0, "invitations": [old]}),
            "recovery_refused",
        )
        self.r.policy = POLICY
        new = self.invite(p)
        self.assertNotEqual(old, new)
        self.assertEqual(self.count_events("accept"), 1)
        self.arm()

    def test_all_three_votes_and_time_without_evidence_never_open_access(self):
        self.setup_recovery(3)
        for p in self.contacts:
            self.invite(p)
        self.arm()
        self.f.act(self.o, self.sessions[self.o.id], "block")
        case = self.open()
        for p in self.contacts:
            self.runop(p, "approve", case)
        self.f.clock.advance(120)
        self.denied(
            lambda: self.runop(self.reviewers[1], "attest", case), "recovery_refused"
        )
        self.denied(
            lambda: self.runop(self.reviewers[0], "refer", case), "recovery_refused"
        )
        self.assertEqual(self.count_events("approve"), 3)
        self.assertEqual(self.count_events("refer"), 0)
        self.assertEqual(
            self.count("profile_sessions", self.o.id, extra="AND revoked_at IS NULL"), 0
        )

    def test_evidence_revoked_and_no_session(self):
        self.setup_recovery(3)
        for p in self.contacts:
            self.invite(p)
        self.arm()
        self.f.act(self.o, self.sessions[self.o.id], "block")
        key = self.open()
        self.runop(self.contacts[0], "approve", key)
        self.runop(self.contacts[1], "approve", key)
        self.evidence(key, delivery=False)
        self.denied(
            lambda: self.runop(self.reviewers[1], "attest", key), "recovery_refused"
        )
        self.evidence(key, identity=False)
        self.runop(self.reviewers[1], "attest", key)
        self.f.clock.advance(31)
        self.r.evidence(
            self.sessions[self.reviewers[1].id].token,
            key,
            revoke=True,
            operation=uuid4(),
        )
        self.denied(
            lambda: self.runop(self.reviewers[0], "refer", key), "recovery_refused"
        )
        self.assertEqual(
            self.count("profile_sessions", self.o.id, extra="AND revoked_at IS NULL"), 0
        )

    def test_delivery_channel_reactivation_does_not_restore_evidence(self):
        self.setup_recovery(1)
        # Keep a separate verified login link so removing the prior channel is allowed.
        self.f.secondary(self.o)
        self.invite(self.contacts[0])
        self.arm()
        key = self.open()
        self.runop(self.contacts[0], "approve", key)
        self.evidence(key)
        self.runop(self.reviewers[1], "attest", key)
        self.f.q(
            "UPDATE S.channel_links SET is_active=false WHERE id=:l", l=self.o.link
        )
        self.f.q("UPDATE S.channel_links SET is_active=true WHERE id=:l", l=self.o.link)
        self.f.clock.advance(31)
        self.denied(
            lambda: self.runop(self.reviewers[0], "refer", key), "recovery_refused"
        )
        self.assertEqual(
            self.f.q(
                "SELECT count(*) FROM S.account_recovery_evidence WHERE owner_id=:p AND revoked_at IS NOT NULL",
                p=self.o.id,
            )[0][0],
            1,
        )

    def test_case_stop_after_referral_and_privacy(self):
        self.setup_recovery(3)
        for p in self.contacts:
            self.invite(p)
        self.arm()
        key = self.open()
        self.runop(self.contacts[0], "approve", key)
        self.runop(self.contacts[1], "approve", key)
        self.evidence(key)
        self.runop(self.reviewers[1], "attest", key)
        self.f.clock.advance(31)
        self.runop(self.reviewers[0], "refer", key)
        view = self.r.view(self.sessions[self.contacts[2].id].token)
        self.assertEqual(
            set(view), {"kind", "owner", "invitation", "accepted", "case", "approved"}
        )
        self.assertFalse(view["approved"])
        self.assertTrue(
            self.r.view(self.sessions[self.reviewers[0].id].token)["referred"]
        )
        self.runop(self.contacts[2], "stop", key)
        self.assertFalse(
            self.r.view(self.sessions[self.reviewers[0].id].token)["referred"]
        )
        self.assertEqual(self.count("profile_sessions", self.o.id), 1)

    def test_removed_reinvited_and_old_vote(self):
        self.setup_recovery(2)
        old = self.invite(self.contacts[0])
        self.invite(self.contacts[1])
        self.arm()
        case = self.open()
        self.runop(self.contacts[0], "approve", case)
        self.runop(self.contacts[0], "remove", old)
        new = self.runop(self.o, "invite", self.contacts[0].id)["object"]
        self.assertNotEqual(old, new)
        self.denied(
            lambda: self.runop(self.contacts[0], "accept", old), "recovery_refused"
        )
        self.runop(self.contacts[0], "accept", new)
        self.denied(
            lambda: self.runop(self.contacts[0], "approve", case), "roster_changed"
        )

    def test_reviewer_revocation_before_referral(self):
        self.setup_recovery(1)
        self.invite(self.contacts[0])
        self.arm()
        case = self.open()
        self.runop(self.contacts[0], "approve", case)
        self.evidence(case)
        self.runop(self.reviewers[1], "attest", case)
        self.f.clock.advance(31)
        self.f.q(
            "UPDATE S.account_platform_roles SET active=false WHERE profile_id=:p",
            p=self.reviewers[1].id,
        )
        self.denied(
            lambda: self.runop(self.reviewers[0], "refer", case), "review_unavailable"
        )
        self.f.q(
            "UPDATE S.account_platform_roles SET active=true WHERE profile_id=:p",
            p=self.reviewers[1].id,
        )
        self.denied(
            lambda: self.runop(self.reviewers[0], "refer", case), "recovery_refused"
        )

    def test_recovery_atomic_rollback_and_retry_vote(self):
        self.setup_recovery(1)
        args = self.args(self.o, "invite", self.contacts[0].id)
        self.r.fault = lambda: (_ for _ in ()).throw(RuntimeError("synthetic"))
        with self.assertRaises(RuntimeError):
            self.r.apply(*args)
        self.assertEqual(self.count_events("invite"), 0)
        self.assertEqual(
            self.count("account_recovery_notices", self.o.id, "owner_id"), 0
        )
        self.r.fault = lambda: None
        self.r.apply(*args)
        self.assertTrue(self.r.apply(*args)["replayed"])
        self.assertEqual(self.count_events("invite"), 1)

    def test_model_differential(self):
        # Same times/participants and operations, normalize random identifiers.
        self.setup_recovery(3)
        ext = {}
        model = Recovery(
            self.o.id,
            frozenset(p.id for p in self.reviewers),
            clock=self.f.clock,
            review_for=lambda k: ext.get(k),
            policy=POLICY,
        )
        ids = {}

        def both(p, act, arg, modelarg=None):
            args = self.args(p, act, arg)
            res = self.r.apply(*args)
            method = getattr(model, {"open": "open_case"}.get(act, act))
            proof = Proof(p.id, self.f.clock())
            out = (
                method(proof)
                if act == "open"
                else method(proof, modelarg if modelarg is not None else arg)
            )
            if act in ("invite", "open"):
                ids[res["object"]] = out
            with self.a.db.begin() as c:
                state, _, _, _ = self.r.load(c)
                snap = self.r.snapshot(c, state)
            ms = model.inspect_for_test()
            self.assertEqual(
                [(x.actor, x.action, x.at) for x in snap.audit],
                [(x.actor, x.action, x.at) for x in ms.audit],
            )
            self.assertEqual(snap.outbox, ms.outbox)
            self.assertEqual(state.voters, ms.state.voters)
            self.assertEqual(state.usable_from, ms.state.usable_from)
            if state.case:
                self.assertEqual(
                    (
                        state.case.approvals,
                        state.case.stopped,
                        state.case.review_from,
                        state.case.referred_at,
                    ),
                    (
                        ms.state.case.approvals,
                        ms.state.case.stopped,
                        ms.state.case.review_from,
                        ms.state.case.referred_at,
                    ),
                )
            return res["object"]

        for p in self.contacts:
            inv = both(self.o, "invite", p.id)
            self.ids.append(inv)
            both(p, "accept", inv, ids[inv])
        both(
            self.o,
            "arm",
            {"version": 3, "invitations": self.ids},
            frozenset(ids[x] for x in self.ids),
        )
        self.f.clock.advance(31)
        case = both(self.reviewers[0], "open", None)
        both(self.contacts[0], "approve", case, ids[case])
        both(self.contacts[1], "approve", case, ids[case])
        self.evidence(case)
        ext[ids[case]] = Review(self.o.id, self.reviewers[1].id, ids[case], True, True)
        both(self.reviewers[1], "attest", case, ids[case])
        self.f.clock.advance(31)
        both(self.reviewers[0], "refer", case, ids[case])
        both(self.contacts[2], "stop", case, ids[case])
