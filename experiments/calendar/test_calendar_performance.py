"""Regression tests for derived candidates, fast reads and byte-identical folding."""
import random
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from threading import Barrier, Event
from unittest.mock import patch

from icalendar import Calendar

from . import test_calendar_management as helpers
from .calendar_access import AdminRights
from .calendar_changes import ChangeKind, Operation
from .calendar_feed import render_feed
from .calendar_scopes import Authority, CalendarScope, ScopeKind
from .calendar_subscriptions import SubscriptionStatus
from .ics_generator import _fold
from .subscription_test_support import CONTENT, FULL, NAMESPACE, NOW
from .subscription_tokens import RevisionConflict, SubscriptionError


class PerformanceTests(unittest.TestCase):
    # Reuse setup and public helper operations, not inherited test cases.
    setUp=helpers.ManagementTests.setUp
    scope=helpers.ManagementTests.scope
    publish=helpers.ManagementTests.publish
    issue=helpers.ManagementTests.issue
    read=helpers.ManagementTests.read
    events=helpers.ManagementTests.events
    labels=helpers.ManagementTests.labels
    directory_update=helpers.ManagementTests.directory_update
    member_update=helpers.ManagementTests.member_update
    org_status=helpers.ManagementTests.org_status
    put_blocks=helpers.ManagementTests.put_blocks
    block=helpers.ManagementTests.block
    owned=helpers.ManagementTests.owned
    status=helpers.ManagementTests.status
    ctx=helpers.ManagementTests.ctx
    limit=helpers.ManagementTests.limit
    rotate=helpers.ManagementTests.rotate
    consent=helpers.ManagementTests.consent

    def test_read_and_last_use_do_not_enter_general_transaction(self):
        self.publish(4)
        sub=self.issue()
        with patch.object(self.repo,"transaction",side_effect=AssertionError("not a write")):
            r=self.read(sub)
            self.assertEqual(r.status,200)
            self.assertEqual(self.read(sub,dict(r.headers)["ETag"]).status,304)
            self.assertEqual(self.feed.get("A"*43).status,404)
            self.assertEqual(self.manager.list(1)[0].last_used_at,NOW)

    def test_activity_failure_restores_row_and_outer_rollback(self):
        self.publish(4)
        sub=self.issue()
        original=self.repo.record_use
        def fail(sid,*,now):
            original(sid,now=now)
            raise RuntimeError("injected")
        with patch.object(self.repo,"record_use",side_effect=fail),self.assertRaises(RuntimeError):
            self.read(sub)
        self.assertIsNone(self.owned(sub).last_used_at)
        with self.assertRaises(RuntimeError),self.repo.transaction():
            self.assertEqual(self.read(sub).status,200)
            raise RuntimeError("outer rollback")
        self.assertIsNone(self.owned(sub).last_used_at)

    def test_warm_index_reassigns_across_staff(self):
        self.publish(2,staff=1)
        self.publish(2,2,staff=2)
        one=self.issue(self.scope(ScopeKind.STAFF_SELF,2))
        two=self.issue(self.scope(ScopeKind.STAFF_SELF,2),profile=2)
        self.assertEqual(self.labels(one),{"ORG2-BOOK1"})
        self.assertEqual(self.labels(two),{"ORG2-BOOK2"})
        self.publish(2,staff=2,revision=2,kind=ChangeKind.UPDATE)
        self.assertEqual(self.labels(one),set())
        self.assertEqual(self.labels(two),{"ORG2-BOOK1","ORG2-BOOK2"})
        # Duplicate operation does not move/create a second index entry.
        self.publish(2,staff=2,revision=2,kind=ChangeKind.UPDATE)
        self.assertEqual(len(self.events(two)),2)

    def move(self,oid=2,staff=1,days=8):
        old=self.repo._access[(oid,1)]
        content=replace(CONTENT,starts_at=NOW+timedelta(days=days),ends_at=NOW+timedelta(days=days,hours=1))
        op=Operation(organization_id=oid,booking_id=1,operation_id=f"move-{old.source_revision+1}",
            source_revision=old.source_revision+1,occurred_at=NOW,kind=ChangeKind.UPDATE,content=content)
        return self.repo.publish_booking(op,replace(old,staff_id=staff,source_revision=op.source_revision),
            now=NOW,namespace=NAMESPACE)

    def test_move_updates_window_etag_and_uid(self):
        self.publish(2)
        sub=self.issue(self.scope(ScopeKind.STAFF_SELF,2))
        first=self.read(sub); tag=dict(first.headers)["ETag"]
        e=Calendar.from_ical(first.body).walk("VEVENT")[0]
        self.move(days=40)
        r=self.read(sub,tag)
        self.assertEqual(r.status,200)
        self.assertEqual(len(Calendar.from_ical(r.body).walk("VEVENT")),0)
        self.move(days=5)
        new,=self.events(sub)
        self.assertEqual(new["UID"],e["UID"])
        self.assertEqual(int(new["SEQUENCE"]),int(e["SEQUENCE"])+2)

    def test_nested_rollback_invalidates_warm_index_and_policy(self):
        self.publish(2)
        sub=self.issue(self.scope(ScopeKind.STAFF_SELF,2))
        before=self.read(sub)
        with self.assertRaises(RuntimeError), self.repo.transaction():
            self.move(staff=2)
            self.assertEqual(self.events(sub),[])
            self.publish(2,2,staff=1)
            self.assertEqual(len(self.events(sub)),1)
            raise RuntimeError("abort")
        self.assertEqual(self.read(sub).body,before.body)
        self.assertEqual(self.read(sub,dict(before.headers)["ETag"]).status,304)

    def test_inner_rollback_then_outer_commit(self):
        self.publish(2)
        sub=self.issue(self.scope(ScopeKind.STAFF_SELF,2))
        self.read(sub)
        with self.repo.transaction():
            self.publish(2,2)
            with self.assertRaises(RuntimeError),self.repo.transaction():
                self.move(staff=2)
                self.assertEqual(len(self.events(sub)),1)
                raise RuntimeError("inner")
            self.publish(2,3)
        self.assertEqual(self.labels(sub),{"ORG2-BOOK1","ORG2-BOOK2","ORG2-BOOK3"})

    def test_scope_and_tenants_live_after_warm_cache(self):
        self.publish(3);self.publish(3,2,staff=2);self.publish(4)
        self.member_update(3,admin=AdminRights(schedule=True,staff=frozenset({1,2}),fields=helpers.ALL))
        sub=self.issue(self.scope(ScopeKind.STAFF_GROUP,3,staff=frozenset({1,2}),authority=Authority.ADMIN))
        initial=self.read(sub)
        self.assertEqual(len(Calendar.from_ical(initial.body).walk("VEVENT")),2)
        self.member_update(3,admin=AdminRights(schedule=True,staff=frozenset({1})))
        r=self.read(sub,dict(initial.headers)["ETag"])
        self.assertEqual(r.status,200)
        self.assertEqual(self.labels(sub),{"Занято"})
        self.assertNotIn(b"ORG4-BOOK1",r.body)
        self.member_update(3,admin=AdminRights())
        self.assertEqual(self.read(sub,dict(r.headers)["ETag"]).status,404)
        self.member_update(3,admin=AdminRights(schedule=True,staff=frozenset({1,2})))
        self.assertEqual(self.read(sub,"*").status,404)

    def test_concurrent_same_and_unrelated_mutations(self):
        for kind in ("create","move","cancel","other"):
            with self.subTest(kind=kind):
                self.setUp()
                self.publish(2)
                sub=self.issue(self.scope(ScopeKind.STAFF_SELF,2))
                initial=self.read(sub);tag=dict(initial.headers)["ETag"]
                entered,release=Event(),Event()
                def delayed(*args,**kwargs):
                    entered.set()
                    if not release.wait(5):raise AssertionError("timeout")
                    return render_feed(*args,**kwargs)
                with patch("experiments.calendar.calendar_feed.render_feed",side_effect=delayed), ThreadPoolExecutor(1) as pool:
                    pending=pool.submit(self.read,sub,tag)
                    try:
                        self.assertTrue(entered.wait(5))
                        if kind=="create":self.publish(2,2)
                        elif kind=="move":self.move()
                        elif kind=="cancel":self.publish(2,revision=2,kind=ChangeKind.CANCEL_OWNER)
                        else:self.publish(4)
                    finally:release.set()
                    result=pending.result(timeout=5)
                self.assertEqual(result.status,304 if kind=="other" else 404)
                fresh=self.read(sub)
                self.assertEqual(fresh.status,200)
                if kind=="other":self.assertEqual(fresh.body,initial.body)
                if kind!="other":self.assertNotEqual(fresh.body,initial.body)

    def test_dismissal_and_single_revoke_during_feed(self):
        for action in ("dismiss","revoke"):
            with self.subTest(action=action):
                self.setUp();self.publish(2)
                sub=self.issue(self.scope(ScopeKind.STAFF_SELF,2))
                original=self.read(sub);tag=dict(original.headers)["ETag"]
                entered,release=Event(),Event()
                def delayed(*args,**kwargs):
                    entered.set()
                    if not release.wait(5):raise AssertionError("timeout")
                    return render_feed(*args,**kwargs)
                with patch("experiments.calendar.calendar_feed.render_feed",side_effect=delayed), ThreadPoolExecutor(1) as pool:
                    pending=pool.submit(self.read,sub,tag)
                    try:
                        self.assertTrue(entered.wait(5))
                        if action=="dismiss":self.member_update(2,active=False)
                        else:self.status(sub,SubscriptionStatus.REVOKED)
                    finally:release.set()
                    result=pending.result(timeout=5)
                self.assertEqual((result.status,result.body),(404,b""))
                self.assertNotIn("ETag",dict(result.headers))
                if action=="dismiss":self.member_update(2,active=True)
                self.assertEqual(self.read(sub,"*").status,404)

    def test_concurrent_quota_change_and_creation(self):
        self.limit(1)
        barrier=Barrier(3)
        def create():
            barrier.wait(timeout=5)
            try:self.issue()
            except SubscriptionError:return "denied"
            return "created"
        def lower():
            barrier.wait(timeout=5)
            self.limit(0,revision=2,index=10)
        with ThreadPoolExecutor(2) as pool:
            a=pool.submit(create);b=pool.submit(lower)
            barrier.wait(timeout=5)
            outcome=a.result(timeout=5);b.result(timeout=5)
        self.assertEqual(len(self.manager.list(1)),int(outcome=="created"))
        with self.assertRaises(SubscriptionError):self.issue()

    def test_utf8_fold_matches_original_reference_random(self):
        def old(line):
            segments=[];part=bytearray()
            for char in line:
                octets=char.encode("utf-8")
                if len(part)+len(octets)>75:
                    segments.append(bytes(part));part=bytearray(b" ")
                part.extend(octets)
            segments.append(bytes(part))
            return b"\r\n".join(segments)
        rng=random.Random(47029)
        for i in range(1200):
            line="".join(rng.choice("aЖ汉🐈;é") for _ in range(rng.randrange(0,350)))
            self.assertEqual(_fold(line),old(line))
            self.assertTrue(all(len(x)<=75 for x in _fold(line).split(b"\r\n")))

    def test_rotation_during_etag_hashing_denies_old_link_without_usage(self):
        from hashlib import sha256
        self.publish(2)
        sub = self.issue(self.scope(ScopeKind.STAFF_SELF, 2))
        entered, release = Event(), Event()

        def delayed_hash(body):
            entered.set()
            if not release.wait(5):
                raise AssertionError("ETag calculation timed out")
            return sha256(body)

        with patch("experiments.calendar.calendar_feed.sha256", side_effect=delayed_hash), ThreadPoolExecutor(1) as pool:
            pending = pool.submit(self.read, sub, "*")
            try:
                self.assertTrue(entered.wait(5))
                replacement = self.rotate(sub)
            finally:
                release.set()
            response = pending.result(timeout=5)
        self.assertEqual((response.status, response.body), (404, b""))
        self.assertNotIn("ETag", dict(response.headers))
        self.assertIsNone(self.owned(replacement).last_used_at)
        self.assertEqual(self.read(replacement).status, 200)
