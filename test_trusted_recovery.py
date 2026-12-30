"""Synthetic tests only. Never read project credentials, contacts or databases."""

import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta, timezone
from threading import Barrier
from uuid import uuid4

from experiments.recovery.trusted import Policy, Proof, Recovery, Refused, Review

OWNER, INTAKE, VERIFIER = 1, 2, 3
A, B, C, OTHER = 11, 12, 13, 14
TICK = timedelta(microseconds=1)


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 30, 12, tzinfo=UTC)
        self.policy = Policy()
        self.reviews = {}
        self.r = self.new()
        self.ids = {}

    def new(self, reviewers=(INTAKE, VERIFIER)):
        return Recovery(
            OWNER,
            frozenset(reviewers),
            clock=lambda: self.now,
            review_for=self.reviews.get,
            policy=self.policy,
        )

    def proof(self, actor):
        return Proof(actor, self.now)

    def reject(self, operation, *args):
        before = self.r.inspect_for_test()
        with self.assertRaises(Refused):
            operation(*args)
        self.assertIs(before, self.r.inspect_for_test())

    def enroll(self, *people):
        for person in people:
            key = self.r.invite(self.proof(OWNER), person)
            self.r.accept(self.proof(person), key)
            self.ids[person] = key

    def arm(self):
        self.r.arm(self.proof(OWNER), frozenset(self.ids.values()))

    def start(self, *people):
        self.enroll(*people)
        self.arm()
        self.now += self.policy.maturity
        key = self.r.open_case(self.proof(INTAKE))
        self.reviews[key] = Review(OWNER, VERIFIER, key, True, True)
        return key

    def ready(self):
        key = self.start(A, B, C)
        for voter in [A, C]:
            self.r.approve(self.proof(voter), key)
        self.r.attest(self.proof(VERIFIER), key)
        self.now += self.policy.waiting
        return key

    def case(self):
        return self.r.inspect_for_test().state.case

    def test_only_owner_enrolls(self):
        for actor in (INTAKE, VERIFIER, A, OTHER, True, 1.0, 0, -1):
            self.reject(self.r.invite, self.proof(actor), B)

    def test_distinct_eligible_contacts(self):
        self.enroll(A)
        for person in (INTAKE, VERIFIER, OWNER, A, False, 2.0, 0, -1):
            self.reject(self.r.invite, self.proof(OWNER), person)

    def test_pending_counts_towards_three_until_declined(self):
        self.enroll(A, B)
        invitation = self.r.invite(self.proof(OWNER), C)
        self.reject(self.r.invite, self.proof(OWNER), OTHER)
        self.reject(self.r.remove, self.proof(A), invitation)
        self.r.remove(self.proof(C), invitation)
        self.r.invite(self.proof(OWNER), OTHER)
        self.reject(self.r.accept, self.proof(C), invitation)

    def test_invite_expires_at_deadline_and_frees_space(self):
        self.enroll(A, B)
        stale = self.r.invite(self.proof(OWNER), C)
        self.now += self.policy.invitation
        self.reject(self.r.accept, self.proof(C), stale)
        self.r.invite(self.proof(OWNER), OTHER)

    def test_invite_bound_to_person_and_single_use(self):
        key = self.r.invite(self.proof(OWNER), A)
        for actor in (OWNER, INTAKE, B):
            self.reject(self.r.accept, self.proof(actor), key)
        self.r.accept(self.proof(A), key)
        self.reject(self.r.accept, self.proof(A), key)

    def test_no_contacts_or_pending_only(self):
        self.reject(self.r.open_case, self.proof(INTAKE))
        self.r.invite(self.proof(OWNER), A)
        self.reject(self.r.arm, self.proof(OWNER), frozenset())
        self.reject(self.r.open_case, self.proof(INTAKE))

    def test_consent_does_not_activate_without_owner(self):
        self.enroll(A, B)
        self.now += self.policy.maturity
        self.reject(self.r.open_case, self.proof(INTAKE))
        self.reject(self.r.arm, self.proof(A), frozenset(self.ids.values()))
        self.reject(self.r.arm, self.proof(OWNER), frozenset({self.ids[A]}))
        self.arm()
        self.reject(self.r.arm, self.proof(OWNER), frozenset(self.ids.values()))

    def test_reinvite_requires_new_confirmation_even_for_same_profile(self):
        self.enroll(A)
        first = self.ids[A]
        self.r.remove(self.proof(A), first)
        self.enroll(A)
        self.reject(self.r.arm, self.proof(OWNER), frozenset({first}))
        self.reject(self.r.remove, self.proof(OWNER), first)
        self.arm()

    def test_activation_exact_deadline(self):
        self.enroll(A)
        self.arm()
        self.now += self.policy.maturity - TICK
        self.reject(self.r.open_case, self.proof(INTAKE))
        self.now += TICK
        for actor in (A, OWNER, OTHER):
            self.reject(self.r.open_case, self.proof(actor))
        self.r.open_case(self.proof(INTAKE))

    def test_proof_expired_future_or_absent(self):
        self.reject(self.r.invite, None, A)
        for age in (self.policy.freshness, -TICK):
            self.reject(self.r.invite, Proof(OWNER, self.now - age), A)
        self.r.invite(Proof(OWNER, self.now - self.policy.freshness + TICK), A)

    def test_timezones_and_clock_rollback(self):
        key = self.start(A)
        self.now = self.now.astimezone(timezone(timedelta(hours=3)))
        self.r.approve(self.proof(A), key)
        self.now -= TICK
        self.reject(self.r.attest, self.proof(VERIFIER), key)
        with self.assertRaises(ValueError):
            self.now = self.now.replace(tzinfo=None)
            self.r.attest(self.proof(VERIFIER), key)

    def test_invalid_policy_or_reviewer(self):
        with self.assertRaises(ValueError):
            self.new((OWNER,))
        with self.assertRaises(ValueError):
            self.new((False,))
        for name in ("invitation", "maturity", "waiting", "lifetime", "freshness"):
            with self.assertRaises(ValueError):
                replace(self.policy, **{name: timedelta(0)})
        with self.assertRaises(ValueError):
            replace(self.policy, lifetime=self.policy.waiting)

    def test_one_contact_never_suffices(self):
        key = self.start(A)
        self.r.approve(self.proof(A), key)
        self.now += self.policy.waiting
        for actor in (A, OWNER, INTAKE, VERIFIER, OTHER):
            self.reject(self.r.refer, self.proof(actor), key)
        for actor in (A, OWNER, INTAKE, OTHER):
            self.reject(self.r.attest, self.proof(actor), key)
        self.r.attest(self.proof(VERIFIER), key)
        self.reject(self.r.refer, self.proof(INTAKE), key)
        self.now += self.policy.waiting
        self.assertIsNone(self.r.refer(self.proof(INTAKE), key))

    def test_no_second_reviewer_no_fallback(self):
        self.r = self.new((INTAKE,))
        key = self.start(A, B)
        for person in (A, B):
            self.r.approve(self.proof(person), key)
        for actor in (INTAKE, VERIFIER):
            self.reject(self.r.attest, self.proof(actor), key)

    def test_two_require_both(self):
        key = self.start(A, B)
        self.r.approve(self.proof(A), key)
        self.reject(self.r.approve, self.proof(A), key)
        self.reject(self.r.attest, self.proof(VERIFIER), key)
        self.r.approve(self.proof(B), key)
        self.r.attest(self.proof(VERIFIER), key)

    def test_three_any_two_and_separate_review(self):
        for votes in ((A, B), (A, C), (B, C)):
            with self.subTest(votes=votes):
                self.r = self.new()
                key = self.start(A, B, C)
                self.r.approve(self.proof(votes[0]), key)
                self.reject(self.r.attest, self.proof(VERIFIER), key)
                self.r.approve(self.proof(votes[1]), key)
                self.reject(self.r.attest, self.proof(INTAKE), key)
                self.r.attest(self.proof(VERIFIER), key)
                self.reject(self.r.attest, self.proof(VERIFIER), key)

    def test_only_accepted_voters(self):
        key = self.start(A)
        pending = self.r.invite(self.proof(OWNER), B)
        for actor in (B, INTAKE, OWNER, VERIFIER, OTHER):
            self.reject(self.r.approve, self.proof(actor), key)
        self.r.remove(self.proof(B), pending)
        self.r.approve(self.proof(A), key)

    def test_request_bound_to_profile_and_current_id(self):
        key = self.start(A)
        self.reject(self.r.open_case, self.proof(INTAKE))
        self.reject(self.r.approve, self.proof(A), uuid4())
        second = Recovery(
            OTHER,
            frozenset({INTAKE, VERIFIER}),
            clock=lambda: self.now,
            review_for=self.reviews.get,
        )
        new = second.invite(self.proof(OTHER), A)
        second.accept(self.proof(A), new)
        second.arm(self.proof(OTHER), frozenset({new}))
        self.now += self.policy.maturity
        second.open_case(self.proof(INTAKE))
        with self.assertRaises(Refused):
            second.approve(self.proof(A), key)
        self.assertFalse(second.inspect_for_test().state.case.approvals)

    def test_outbox_does_not_prove_delivery_or_identity(self):
        key = self.start(A)
        self.r.approve(self.proof(A), key)
        good = self.reviews.pop(key)
        self.reject(self.r.attest, self.proof(VERIFIER), key)
        for changes in (
            {"identity_verified": False},
            {"prior_channel_notified": False},
            {"owner": OTHER},
            {"owner": True},
            {"case_id": uuid4()},
            {"reviewer": INTAKE},
            {"identity_verified": 1},
        ):
            with self.subTest(changes=changes):
                self.reviews[key] = replace(good, **changes)
                self.reject(self.r.attest, self.proof(VERIFIER), key)

    def test_revoked_evidence_after_waiting(self):
        key = self.ready()
        self.reviews.pop(key)
        self.reject(self.r.refer, self.proof(INTAKE), key)
        self.r.stop(self.proof(OWNER), key)

    def test_expired_referral_never_remains_actionable(self):
        key = self.ready()
        self.r.refer(self.proof(INTAKE), key)
        self.now = self.case().expires_at
        self.assertFalse(self.case().pending_review(self.now))
        self.reject(self.r.refer, self.proof(INTAKE), key)

    def test_absolute_no_fallback_to_a_contact_as_reviewer(self):
        key = self.start(A, B, C)
        self.r.approve(self.proof(A), key)
        self.r.approve(self.proof(B), key)
        self.reviews[key] = Review(OWNER, C, key, True, True)
        self.reject(self.r.attest, self.proof(C), key)
        self.reject(self.r.attest, self.proof(VERIFIER), key)

    def test_delay_starts_at_independent_review(self):
        key = self.start(A, B)
        self.now += timedelta(days=4)
        for person in (A, B):
            self.r.approve(self.proof(person), key)
        self.r.attest(self.proof(VERIFIER), key)
        self.now += timedelta(hours=72) - TICK
        self.reject(self.r.refer, self.proof(INTAKE), key)
        self.now += TICK
        self.assertFalse(self.case().pending_review(self.now))
        for actor in (VERIFIER, OWNER, A, B, OTHER):
            self.reject(self.r.refer, self.proof(actor), key)
        self.assertIsNone(self.r.refer(self.proof(INTAKE), key))
        self.assertTrue(self.case().pending_review(self.now))
        self.reject(self.r.refer, self.proof(INTAKE), key)

    def test_configurable_waiting(self):
        self.policy = replace(self.policy, waiting=timedelta(days=5))
        self.r = self.new()
        key = self.ready()
        self.r.refer(self.proof(INTAKE), key)

    def test_cannot_shorten_delay_to_fit_deadline(self):
        key = self.start(A)
        self.r.approve(self.proof(A), key)
        self.now += self.policy.lifetime - self.policy.waiting
        self.reject(self.r.attest, self.proof(VERIFIER), key)

    def test_expiry_and_replay_against_replacement(self):
        key = self.ready()
        self.now = self.case().expires_at
        self.reject(self.r.refer, self.proof(INTAKE), key)
        self.reject(self.r.approve, self.proof(B), key)
        new = self.r.open_case(self.proof(INTAKE))
        self.assertNotEqual(key, new)
        self.assertFalse(self.case().approvals)
        self.reject(self.r.stop, self.proof(A), key)
        self.reject(self.r.approve, self.proof(A), key)

    def test_stop_overrides_votes_even_after_referral(self):
        for actor in [A, B, OWNER, VERIFIER, INTAKE]:
            with self.subTest(actor=actor):
                self.r = self.new()
                key = self.ready()
                self.r.refer(self.proof(INTAKE), key)
                self.reject(self.r.stop, self.proof(OTHER), key)
                self.r.stop(self.proof(actor), key)
                self.assertFalse(self.case().active(self.now))
                self.assertFalse(self.case().pending_review(self.now))
                self.reject(self.r.refer, self.proof(INTAKE), key)
                self.reject(self.r.approve, self.proof(B), key)

    def test_withdrawal_cannot_reduce_required_votes(self):
        key = self.start(A, B)
        self.r.approve(self.proof(A), key)
        self.r.remove(self.proof(B), self.ids.pop(B))
        self.assertTrue(self.case().stopped)
        self.reject(self.r.attest, self.proof(VERIFIER), key)
        self.now += self.policy.maturity
        self.reject(self.r.open_case, self.proof(INTAKE))
        self.arm()
        self.reject(self.r.open_case, self.proof(INTAKE))
        self.now += self.policy.maturity
        new = self.r.open_case(self.proof(INTAKE))
        self.assertFalse(self.case().approvals)
        self.reject(self.r.attest, self.proof(VERIFIER), new)

    def test_new_contact_invalidates_existing_case(self):
        key = self.start(A)
        self.enroll(B)
        self.reject(self.r.approve, self.proof(A), key)
        self.assertEqual(self.r.inspect_for_test().audit[-1].stopped_case, key)
        self.assertIsNone(self.r.inspect_for_test().state.usable_from)

    def test_owner_removal_even_of_nonvoter_invalidates_ready_case(self):
        key = self.ready()
        self.r.remove(self.proof(OWNER), self.ids[B])
        self.reject(self.r.refer, self.proof(INTAKE), key)
        self.assertTrue(self.case().stopped)

    def test_audit_and_notifications_are_immutable_and_minimal(self):
        key = self.ready()
        self.r.stop(self.proof(B), key)
        snap = self.r.inspect_for_test()
        with self.assertRaises(FrozenInstanceError):
            snap.state.case.stopped = False
        self.assertEqual(
            [e.number for e in snap.audit], list(range(1, len(snap.audit) + 1))
        )
        self.assertEqual(len(set(snap.outbox)), len(snap.outbox))
        for event in snap.audit:
            notices = [n for n in snap.outbox if n.event_number == event.number]
            self.assertIn(OWNER, {n.recipient for n in notices})
            if event.action in {"open", "stop"}:
                self.assertEqual({n.recipient for n in notices}, {OWNER, A, B, C})
            for notice in notices:
                self.assertEqual(
                    set(vars(notice)), {"recipient", "kind", "event_number"}
                )
        self.assertEqual(snap.audit[-1].actor, B)
        self.assertEqual(snap.audit[-1].stopped_case, key)
        self.assertNotIn(str(key), repr(snap.outbox))

    def race(self, *calls):
        gate = Barrier(len(calls))

        def run(call):
            gate.wait(timeout=10)
            try:
                call()
                return True
            except Refused:
                return False

        with ThreadPoolExecutor(max_workers=len(calls)) as pool:
            return list(pool.map(run, calls))

    def test_race_for_last_slot(self):
        self.enroll(A, B)
        passes = self.race(
            lambda: self.r.invite(self.proof(OWNER), C),
            lambda: self.r.invite(self.proof(OWNER), OTHER),
        )
        self.assertEqual(sum(passes), 1)
        self.assertEqual(len(self.r.inspect_for_test().state.contacts), 3)

    def test_race_to_open(self):
        self.enroll(A)
        self.arm()
        self.now += self.policy.maturity
        self.assertEqual(
            sum(self.race(*([lambda: self.r.open_case(self.proof(INTAKE))] * 8))), 1
        )

    def test_race_duplicate_and_distinct_votes(self):
        key = self.start(A, B, C)
        results = self.race(
            *([lambda: self.r.approve(self.proof(A), key)] * 8),
            lambda: self.r.approve(self.proof(C), key),
        )
        self.assertEqual(sum(results), 2)
        self.assertEqual(self.case().approvals, {A, C})
        self.assertEqual(
            sum(e.action == "approve" for e in self.r.inspect_for_test().audit), 2
        )

    def test_race_to_refer(self):
        key = self.ready()
        results = self.race(*([lambda: self.r.refer(self.proof(INTAKE), key)] * 8))
        self.assertEqual(sum(results), 1)
        self.assertEqual(
            sum(n.kind == "refer" for n in self.r.inspect_for_test().outbox), 1
        )

    def test_simultaneous_veto_always_closes_case(self):
        key = self.ready()
        outcomes = self.race(
            lambda: self.r.refer(self.proof(INTAKE), key),
            lambda: self.r.stop(self.proof(B), key),
        )
        self.assertTrue(outcomes[1])
        self.assertFalse(self.case().active(self.now))
        self.assertEqual(self.r.inspect_for_test().audit[-1].action, "stop")
        self.reject(self.r.refer, self.proof(INTAKE), key)


if __name__ == "__main__":
    unittest.main()
