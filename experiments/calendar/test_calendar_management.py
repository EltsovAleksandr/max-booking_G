"""Integration tests of the existing subscription/role repository, synthetic data only."""
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import fields, replace
from datetime import timedelta, timezone
from threading import Barrier, Event
from unittest.mock import patch
from uuid import UUID

from icalendar import Calendar
from . import test_calendar_access as fixtures
from .calendar_access import AdminRights, BookingAccess, Membership, OrganizationStatus, Staff
from .calendar_access_repository import AdministrativeContext, AdminReason
from .calendar_changes import ChangeKind, Operation
from .calendar_feed import CalendarFeed, render_feed
from .calendar_management import ActorKind, ManagementAction
from .calendar_scopes import Authority, BlockKind, CalendarScope, ScopeKind, resolve_color
from .calendar_subscriptions import SubscriptionSettings, SubscriptionStatus, default_scoped_settings
from .subscription_repository import DisplayField
from .subscription_test_support import CONTENT, FULL, GRANT, NAMESPACE, NOW, Clock
from .subscription_tokens import AccessDenied, RevisionConflict, SubscriptionError, token_digest

O=frozenset({1})
TWO=frozenset({1,2})
ALL=frozenset(DisplayField)


class ManagementTests(unittest.TestCase):
    setUp=fixtures.AccessTests.setUp
    scope=fixtures.AccessTests.scope
    publish=fixtures.AccessTests.publish
    issue=fixtures.AccessTests.issue
    read=fixtures.AccessTests.read
    events=fixtures.AccessTests.events
    labels=fixtures.AccessTests.labels
    directory_update=fixtures.AccessTests.directory_update
    member_update=fixtures.AccessTests.member_update
    org_status=fixtures.AccessTests.org_status
    put_blocks=fixtures.AccessTests.put_blocks
    block=fixtures.AccessTests.block

    def ctx(self,index=9,profile=9,reason=AdminReason.SUPPORT):
        return AdministrativeContext(profile_id=profile,
            operation_id=UUID(f"00000000-0000-4000-8000-{index:012d}"), reason=reason)

    def limit(self,n,revision=1,index=9,profile=9,reason=AdminReason.SUPPORT):
        return self.repo.set_limit(self.ctx(index,profile,reason),n,expected_revision=revision,now=self.clock.now)

    def owned(self,s):
        return next(v for v in self.manager.list(s.subscription.profile_id) if v.id==s.subscription.id)

    def status(self,s,status,revision=None,request=None):
        return self.manager.set_status(s.subscription.profile_id,s.subscription.id,
            expected_revision=self.owned(s).revision if revision is None else revision,
            status=status,request_id=request)

    def rotate(self,s,revision=None,request=None):
        return self.manager.rotate(s.subscription.profile_id,s.subscription.id,
            expected_revision=self.owned(s).revision if revision is None else revision,request_id=request)

    def tag(self,s):
        return dict(self.read(s).headers)["ETag"]

    def consent(self,enabled,request="consent",profile=1,org=2,staff=1):
        self.repo.change_busy_share(profile,org,staff,enabled=enabled,
            expected_epoch=self.repo.epoch,request_id=request,now=self.clock.now)

    def test_defaults(self):
        s=self.manager.create(1,name="Example",request_id="default",timezone="Europe/Moscow")
        actual=s.subscription.settings
        self.assertEqual((actual.past_days,actual.future_days,actual.reminder_minutes),
                         (90,365,(1440,120)))
        self.assertTrue(actual.show_reminders)
        self.assertEqual(SubscriptionSettings(timezone="Europe/Moscow"),actual)
        self.assertFalse(actual.show_price)
        self.assertIsNone(s.subscription.last_used_at)

    def test_limit_ten_and_free_revoke(self):
        issued=[self.issue() for _ in range(10)]
        with self.assertRaises(SubscriptionError):
            self.issue()
        self.status(issued[0],SubscriptionStatus.REVOKED)
        self.assertEqual(self.read(self.issue()).status,200)
        self.assertEqual(self.read(issued[0],"*").status,404)

    def test_limit_pause_counts(self):
        self.limit(1)
        s=self.issue()
        self.status(s,SubscriptionStatus.DISABLED)
        with self.assertRaises(SubscriptionError):
            self.issue()
        self.status(s,SubscriptionStatus.ACTIVE)
        self.assertEqual(self.read(s).status,200)

    def test_limit_replay_at_capacity(self):
        self.limit(1)
        s=self.manager.create(1,name="Retry",request_id="once")
        repeated=self.manager.create(1,name="Retry",request_id="once")
        self.assertEqual(s.subscription,repeated.subscription)
        self.assertIsNone(repeated.link)
        self.assertEqual(len(self.repo.pending_notifications()),1)

    def test_limit_concurrent_last_slot(self):
        self.limit(2)
        self.issue()
        barrier=Barrier(3)
        def create(n):
            barrier.wait(timeout=5)
            try:
                return self.manager.create(1,name="Last",request_id=f"parallel-{n}")
            except SubscriptionError:
                return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs=[pool.submit(create,i) for i in range(2)]
            barrier.wait(timeout=5)
            results=[j.result(timeout=5) for j in jobs]
        self.assertEqual(sum(r is not None for r in results),1)
        self.assertEqual(len(self.manager.list(1)),2)
        self.assertEqual(len(self.repo.pending_notifications()),2)

    def test_limit_per_profile(self):
        self.limit(1)
        self.issue()
        self.assertEqual(self.read(self.issue(profile=2)).status,200)

    def test_limit_admin_auth_reason_and_conflict(self):
        for profile in (1,2):
            with self.assertRaises(AccessDenied):
                self.limit(5,profile=profile)
        with self.assertRaises(SubscriptionError):
            self.limit(5,reason=None)
        result=self.limit(5)
        self.assertEqual((result.value,result.revision),(5,2))
        self.assertEqual(self.limit(5),result)
        with self.assertRaises(RevisionConflict):
            self.limit(6)
        with self.assertRaises(RevisionConflict):
            self.limit(6,index=10,revision=1)
        self.assertEqual(self.repo.limit_state(),result)

    def test_limit_down_up_zero_no_removal(self):
        first,second=self.issue(),self.issue()
        self.limit(1)
        self.assertEqual(self.read(first).status,200)
        self.assertEqual(self.read(second).status,200)
        with self.assertRaises(SubscriptionError): self.issue()
        self.limit(3,revision=2,index=10)
        self.assertEqual(self.read(self.issue()).status,200)
        self.limit(0,revision=3,index=11)
        with self.assertRaises(SubscriptionError): self.issue()
        self.assertEqual(len(self.manager.list(1)),3)

    def test_limit_invalid_values(self):
        for value in (True,-1,1.5,2**63):
            with self.assertRaises(SubscriptionError):
                self.limit(value)

    def test_limit_revoked_admin_cannot_replay(self):
        self.limit(2)
        self.directory_update(platform_admins=frozenset())
        with self.assertRaises(AccessDenied): self.limit(2)

    def test_status_pause_replay_and_enable(self):
        s=self.issue()
        first=self.status(s,SubscriptionStatus.DISABLED,1,"pause")
        self.assertEqual(self.status(s,SubscriptionStatus.DISABLED,1,"pause"),first)
        self.assertEqual(self.read(s,"*").status,404)
        self.status(s,SubscriptionStatus.ACTIVE,2,"enable")
        self.assertEqual(self.read(s).status,200)
        self.status(s,SubscriptionStatus.DISABLED,1,"pause")
        self.assertEqual(self.read(s).status,200) # old replay not a new pause

    def test_rotate_replay_no_secret(self):
        s=self.issue()
        new=self.rotate(s,1,"rotate")
        again=self.rotate(s,1,"rotate")
        self.assertIsNone(again.link)
        self.assertEqual(again.subscription,new.subscription)
        self.assertEqual(self.read(s,"*").status,404)
        self.assertEqual(self.read(new).status,200)

    def test_revoke_replay_terminal(self):
        s=self.issue()
        first=self.status(s,SubscriptionStatus.REVOKED,1,"revoke")
        self.assertEqual(self.status(s,SubscriptionStatus.REVOKED,1,"revoke"),first)
        with self.assertRaises(AccessDenied): self.rotate(s)
        with self.assertRaises(AccessDenied):
            self.manager.configure(1,s.subscription.id,expected_revision=first.revision,name="Other")
        self.assertEqual(self.read(s,"*").status,404)

    def test_configure_idempotent_and_payload_conflict(self):
        s=self.issue()
        first=self.manager.configure(1,s.subscription.id,expected_revision=1,name="New",request_id="edit")
        self.assertEqual(self.manager.configure(1,s.subscription.id,expected_revision=1,
                         name="New",request_id="edit"),first)
        with self.assertRaises(RevisionConflict):
            self.manager.configure(1,s.subscription.id,expected_revision=1,name="Other",request_id="edit")
        with self.assertRaises(RevisionConflict):
            self.rotate(s,2,"edit")

    def test_bulk_empty_replay(self):
        self.assertEqual(self.manager.revoke_all(1,request_id="empty"),())
        fresh=self.issue()
        self.assertEqual(self.manager.revoke_all(1,request_id="empty"),())
        self.assertEqual(self.read(fresh).status,200)

    def test_bulk_active_paused_foreign(self):
        s,t,foreign=self.issue(),self.issue(),self.issue(profile=2)
        self.status(t,SubscriptionStatus.DISABLED)
        self.assertEqual(set(self.manager.revoke_all(1,request_id="all")),
                         {s.subscription.id,t.subscription.id})
        self.assertEqual(self.read(s,"*").status,404)
        self.assertEqual(self.read(t,"*").status,404)
        self.assertEqual(self.read(foreign).status,200)
        fresh=self.issue()
        self.manager.revoke_all(1,request_id="all")
        self.assertEqual(self.read(fresh).status,200)

    def test_bulk_rollback_on_second_write(self):
        a,b=self.issue(),self.issue()
        original=self.repo._log_change
        count=0
        def fail(action,*args,**kw):
            nonlocal count
            if action is ManagementAction.REVOKE:
                count+=1
                if count==2: raise RuntimeError("synthetic write failure")
            return original(action,*args,**kw)
        before=self.repo.management_audit_entries()
        with patch.object(self.repo,"_log_change",side_effect=fail), self.assertRaises(RuntimeError):
            self.manager.revoke_all(1,request_id="atomic")
        self.assertEqual(self.repo.management_audit_entries(),before)
        self.assertEqual([self.read(s).status for s in (a,b)],[200,200])
        self.assertEqual(len(self.manager.revoke_all(1,request_id="atomic")),2)

    def test_bulk_revokes_rotated_and_serializes_new_create(self):
        a=self.issue()
        replacement=self.rotate(a,1,"rotate")
        entered,release=Event(),Event()
        original=self.repo._log_change
        def delay(action,*args,**kw):
            if action is ManagementAction.REVOKE_ALL:
                entered.set()
                if not release.wait(5): raise AssertionError("timeout")
            return original(action,*args,**kw)
        with patch.object(self.repo,"_log_change",side_effect=delay), ThreadPoolExecutor(max_workers=3) as pool:
            rev=pool.submit(self.manager.revoke_all,1,request_id="bulk")
            self.assertTrue(entered.wait(5))
            barrier=Barrier(3)
            def create():
                barrier.wait(timeout=5)
                return self.manager.create(1,name="After",request_id="after")
            def rotate():
                barrier.wait(timeout=5)
                try:
                    return self.manager.rotate(1,a.subscription.id,expected_revision=2,request_id="race")
                except SubscriptionError:
                    return None
            try:
                create_job=pool.submit(create)
                rotate_job=pool.submit(rotate)
                barrier.wait(timeout=5)
            finally: release.set()
            self.assertEqual(rev.result(timeout=5),(a.subscription.id,))
            fresh=create_job.result(timeout=5)
            self.assertIsNone(rotate_job.result(timeout=5))
        self.assertEqual(self.read(a).status,404)
        self.assertEqual(self.read(replacement).status,404)
        self.assertEqual(self.read(fresh).status,200)
        self.manager.revoke_all(1,request_id="bulk")
        self.assertEqual(self.read(fresh).status,200)

    def test_bulk_while_feed_rendering(self):
        s=self.issue()
        tag=self.tag(s)
        entered,release=Event(),Event()
        def render(*args,**kw):
            entered.set()
            if not release.wait(5): raise AssertionError("timeout")
            return render_feed(*args,**kw)
        with patch("experiments.calendar.calendar_feed.render_feed",side_effect=render), ThreadPoolExecutor(1) as pool:
            reader=pool.submit(self.read,s,tag)
            try:
                self.assertTrue(entered.wait(5))
                self.manager.revoke_all(1,request_id="revoke")
            finally: release.set()
            response=reader.result(timeout=5)
        self.assertEqual((response.status,response.body),(404,b""))
        self.assertNotIn("ETag",dict(response.headers))

    def test_dismiss_rehire_between_reads(self):
        s=self.issue(self.scope(ScopeKind.STAFF_SELF,2))
        other=self.issue(self.scope(ScopeKind.ORGANIZATION,4))
        personal=self.issue()
        self.member_update(2,active=False)
        self.member_update(2,active=True)
        self.assertEqual(self.owned(s).status,SubscriptionStatus.REVOKED)
        self.assertEqual(self.read(s,"*").status,404)
        self.assertEqual(self.read(other).status,200)
        self.assertEqual(self.read(personal).status,200)
        self.assertEqual(self.read(self.issue(self.scope(ScopeKind.STAFF_SELF,2))).status,200)

    def test_dismissal_paused_subscription(self):
        s=self.issue(self.scope(ScopeKind.STAFF_SELF,2))
        self.status(s,SubscriptionStatus.DISABLED)
        self.member_update(2,active=False)
        self.member_update(2,active=True)
        self.assertEqual(self.owned(s).status,SubscriptionStatus.REVOKED)
        with self.assertRaises(AccessDenied): self.rotate(s)

    def test_owner_transfer_back_does_not_restore_token(self):
        s=self.issue(self.scope(ScopeKind.ORGANIZATION,4))
        t=self.issue(self.scope(ScopeKind.ORGANIZATION,4),profile=2)
        self.member_update(4,owner=False)
        self.member_update(4,owner=True)
        self.assertEqual(self.owned(s).status,SubscriptionStatus.REVOKED)
        self.assertEqual(self.read(s,"*").status,404)
        self.assertEqual(self.read(t).status,200)

    def test_archive_restore_no_read_between(self):
        s=self.issue(self.scope(ScopeKind.ORGANIZATION,4))
        self.org_status(4,OrganizationStatus.ARCHIVED)
        self.org_status(4,OrganizationStatus.ACTIVE)
        self.assertEqual(self.read(s,"*").status,404)
        self.assertEqual(self.owned(s).disabled_reason,"organization_closed")

    def test_partial_group_rights_etag_empty_and_return(self):
        self.member_update(3,admin=AdminRights(schedule=True,staff=TWO,fields=ALL))
        self.publish(3,1,staff=1)
        self.publish(3,2,staff=2)
        s=self.issue(self.scope(ScopeKind.STAFF_GROUP,3,staff=TWO,authority=Authority.ADMIN))
        tag=self.tag(s)
        self.member_update(3,admin=AdminRights(schedule=True,staff=O,fields=ALL))
        self.assertEqual(self.read(s,tag).status,200)
        self.assertEqual(self.labels(s),{"ORG3-BOOK1"})
        self.assertNotIn(b"ORG3-BOOK2",self.read(s).body)
        self.member_update(3,admin=AdminRights(schedule=True,staff=TWO,fields=ALL))
        self.assertEqual(self.labels(s),{"ORG3-BOOK1","ORG3-BOOK2"})

    def test_partial_group_no_bookings_valid_empty(self):
        self.member_update(3,admin=AdminRights(schedule=True,staff=TWO,fields=ALL))
        self.publish(3,2,staff=2)
        s=self.issue(self.scope(ScopeKind.STAFF_GROUP,3,staff=TWO,authority=Authority.ADMIN))
        self.member_update(3,admin=AdminRights(schedule=True,staff=O,fields=ALL))
        self.assertEqual(self.events(s),[])
        self.assertEqual(self.owned(s).status,SubscriptionStatus.ACTIVE)

    def test_full_group_loss_and_explicit_rotate(self):
        self.member_update(3,admin=AdminRights(schedule=True,staff=TWO,fields=ALL))
        s=self.issue(self.scope(ScopeKind.STAFF_GROUP,3,staff=TWO,authority=Authority.ADMIN))
        tag=self.tag(s)
        self.member_update(3,admin=AdminRights())
        self.member_update(3,admin=AdminRights(schedule=True,staff=TWO,fields=ALL))
        self.assertEqual(self.read(s,tag).status,404)
        self.assertEqual(self.owned(s).status,SubscriptionStatus.ACCESS_DISABLED)
        with self.assertRaises(AccessDenied): self.status(s,SubscriptionStatus.ACTIVE)
        new=self.rotate(s)
        self.assertEqual(self.read(new).status,200)
        self.assertEqual(self.read(s,"*").status,404)

    def test_initial_group_cannot_include_unauthorized_staff(self):
        with self.assertRaises(AccessDenied):
            self.issue(self.scope(ScopeKind.STAFF_GROUP,3,staff=TWO,authority=Authority.ADMIN))

    def test_group_scope_never_expands_after_new_staff(self):
        self.member_update(3,admin=AdminRights(schedule=True,staff=TWO,fields=ALL))
        s=self.issue(self.scope(ScopeKind.STAFF_GROUP,3,staff=TWO,authority=Authority.ADMIN))
        self.directory_update(staff=self.d.staff+(Staff(organization_id=3,id=3,profile_id=99,department=1),),
            memberships=tuple(replace(m,admin=AdminRights(schedule=True,all_staff=True,fields=ALL))
                if m.organization_id==3 else m for m in self.d.memberships))
        self.publish(3,3,staff=3)
        self.assertEqual(self.events(s),[])

    def test_use_200_304_revision_and_etag(self):
        s=self.issue()
        first=self.read(s)
        self.assertEqual(self.owned(s).last_used_at,NOW)
        self.clock.now+=timedelta(minutes=1)
        self.assertEqual(self.read(s,dict(first.headers)["ETag"]).status,304)
        self.assertEqual(self.owned(s).last_used_at,self.clock.now)
        self.assertEqual(self.owned(s).revision,1)
        self.assertEqual(self.tag(s),dict(first.headers)["ETag"])
        self.manager.configure(1,s.subscription.id,expected_revision=1,name="No conflict")

    def test_denial_does_not_update_last_use(self):
        s=self.issue()
        self.read(s)
        self.status(s,SubscriptionStatus.DISABLED)
        self.clock.now+=timedelta(minutes=1)
        self.assertEqual(self.read(s).status,404)
        self.assertEqual(self.feed.get("invalid").status,404)
        self.assertEqual(self.owned(s).last_used_at,NOW)
        self.status(s,SubscriptionStatus.REVOKED)
        self.assertEqual(self.read(s).status,404)
        self.assertEqual(self.owned(s).last_used_at,NOW)

    def test_concurrent_reads_monotonic_last_use(self):
        s=self.issue()
        entered,release=Event(),Event()
        newer=NOW+timedelta(minutes=5)
        feed2=CalendarFeed(self.repo,clock=Clock(newer),namespace=NAMESPACE)
        def delay(*args,**kw):
            if kw["now"]==NOW:
                entered.set()
                if not release.wait(5): raise AssertionError("timeout")
            return render_feed(*args,**kw)
        with patch("experiments.calendar.calendar_feed.render_feed",side_effect=delay), ThreadPoolExecutor(2) as pool:
            old=pool.submit(self.read,s)
            try:
                self.assertTrue(entered.wait(5))
                self.assertEqual(pool.submit(feed2.get,s.link.token).result(timeout=5).status,200)
            finally: release.set()
            self.assertEqual(old.result(timeout=5).status,200)
        self.assertEqual(self.owned(s).last_used_at,newer)

    def test_reminders_independent_between_subscriptions(self):
        original=self.publish(1).state
        a=self.issue(settings=replace(FULL,reminder_minutes=(30,60)))
        b=self.issue(settings=replace(FULL,reminder_minutes=(120,1440)))
        self.assertEqual({alarm.decoded("trigger") for alarm in self.events(a)[0].walk("VALARM")},
                         {timedelta(minutes=-30),timedelta(minutes=-60)})
        self.assertEqual({alarm.decoded("trigger") for alarm in self.events(b)[0].walk("VALARM")},
                         {timedelta(minutes=-120),timedelta(minutes=-1440)})
        self.manager.configure(1,a.subscription.id,expected_revision=1,settings=replace(FULL,show_reminders=False))
        self.assertEqual(self.events(a)[0].walk("VALARM"),[])
        self.assertEqual(len(self.events(b)[0].walk("VALARM")),2)
        self.assertEqual(original.event.reminders,(1440,120))
        self.assertEqual(self.repo._states[(1,1)],original)

    def test_reminder_limits(self):
        for intervals in ((15,15),(14,),(10081,),(15,30,45,60),(True,),[30],None):
            with self.assertRaises(SubscriptionError):
                replace(FULL,reminder_minutes=intervals)
        for intervals in ((),(15,10080),(1440,120)):
            self.assertEqual(replace(FULL,reminder_minutes=intervals).reminder_minutes,intervals)

    def test_reminders_rescheduled_and_expired(self):
        self.publish(1)
        s=self.issue(settings=replace(FULL,reminder_minutes=(30,120)))
        self.clock.now=CONTENT.starts_at-timedelta(minutes=40)
        self.assertEqual(len(self.events(s)[0].walk("VALARM")),1)
        content=replace(CONTENT,starts_at=CONTENT.starts_at+timedelta(hours=2),
                        ends_at=CONTENT.ends_at+timedelta(hours=2))
        op=Operation(organization_id=1,booking_id=1,source_revision=2,operation_id="moved",
            occurred_at=self.clock.now,kind=ChangeKind.UPDATE,content=content)
        self.repo.publish_booking(op,BookingAccess(organization_id=1,booking_id=1,
            source_revision=2,client_profile_id=1,staff_id=1,approved=GRANT),
            now=self.clock.now,namespace=NAMESPACE)
        self.assertEqual(len(self.events(s)[0].walk("VALARM")),2) # 160 minutes until visit
        self.assertEqual(int(self.events(s)[0]["SEQUENCE"]),1)

    def test_terminal_reminders_never_added(self):
        for i in range(1,4): self.publish(1,i)
        self.publish(1,1,revision=2,kind=ChangeKind.CANCEL_CLIENT)
        self.clock.now=CONTENT.ends_at
        self.publish(1,2,revision=2,kind=ChangeKind.COMPLETE)
        self.publish(1,3,revision=2,kind=ChangeKind.NO_SHOW)
        s=self.issue(settings=replace(FULL,reminder_minutes=(30,120)))
        self.assertTrue(all(not e.walk("VALARM") for e in self.events(s)))

    def test_color_precedence_and_no_leak_hidden(self):
        self.directory_update(organizations=tuple(replace(o,color="#112233") if o.id==4 else o for o in self.d.organizations),
            staff=tuple(replace(st,color="#abcdef") if (st.organization_id,st.id)==(4,1) else st for st in self.d.staff))
        self.publish(4)
        s=self.issue(self.scope(ScopeKind.ORGANIZATION,4),settings=replace(FULL,color="#aabbee"))
        self.assertEqual(str(self.events(s)[0]["X-TIMEPOLIS-COLOR"]),"#AABBEE")
        self.manager.configure(1,s.subscription.id,expected_revision=1,settings=FULL)
        self.assertEqual(str(self.events(s)[0]["X-TIMEPOLIS-COLOR"]),"#ABCDEF")
        self.manager.configure(1,s.subscription.id,expected_revision=2,settings=replace(FULL,show_staff=False))
        self.assertEqual(str(self.events(s)[0]["X-TIMEPOLIS-COLOR"]),"#112233")
        self.manager.configure(1,s.subscription.id,expected_revision=3,settings=replace(FULL,show_staff=False,show_organization=False))
        self.assertNotIn("X-TIMEPOLIS-COLOR",self.events(s)[0])
        self.assertEqual(resolve_color(None,None,None,"#010203"),"#010203")
        self.assertIsNone(resolve_color(None,None,None))

    def set_sharing_test_owner(self):
        self.member_update(2,profile=2,owner=True)
        self.directory_update(staff=tuple(replace(st,display_name="Мастер Тест",color="#123456")
            if (st.organization_id,st.id)==(2,1) else st for st in self.d.staff))
        self.put_blocks(self.block(personal=True),self.block(kind=BlockKind.LEAVE,id=2))
        return self.issue(self.scope(ScopeKind.ORGANIZATION,2),profile=2)

    def test_shared_busy_default_off_then_consent(self):
        s=self.set_sharing_test_owner()
        self.assertEqual(len(self.events(s)),1)
        self.assertIn("отпуск",str(self.events(s)[0]["SUMMARY"]))
        self.consent(True)
        events=self.events(s)
        self.assertEqual(len(events),2)
        busy=next(e for e in events if "личная занятость" in str(e["SUMMARY"]))
        self.assertEqual(str(busy["SUMMARY"]),"Мастер Тест — личная занятость")
        self.assertNotIn("DESCRIPTION",busy)
        self.assertNotIn("LOCATION",busy)
        self.assertNotIn("URL",busy)
        self.assertEqual(busy.walk("VALARM"),[])
        self.assertEqual(str(busy["X-TIMEPOLIS-COLOR"]),"#123456")

    def test_consent_is_tenant_specific(self):
        s=self.set_sharing_test_owner()
        self.directory_update(staff=self.d.staff+(Staff(organization_id=4,id=3,profile_id=1,department=1),))
        other=self.issue(self.scope(ScopeKind.ORGANIZATION,4),profile=2)
        self.consent(True)
        self.assertEqual(len(self.events(s)),2)
        self.assertEqual(self.events(other),[])

    def test_wrong_profile_cannot_consent(self):
        self.set_sharing_test_owner()
        with self.assertRaises(AccessDenied):
            self.consent(True,profile=2)
        with self.assertRaises(AccessDenied):
            self.consent(True,org=4,staff=1)

    def test_consent_withdraw_during_render(self):
        s=self.set_sharing_test_owner()
        self.consent(True)
        tag=self.tag(s)
        def mutate(*args,**kw):
            self.consent(False,request="withdraw")
            return render_feed(*args,**kw)
        with patch("experiments.calendar.calendar_feed.render_feed",side_effect=mutate):
            self.assertEqual(self.read(s,tag).status,404)
        r=self.read(s,tag)
        self.assertEqual(r.status,200)
        self.assertEqual(len(Calendar.from_ical(r.body).walk("VEVENT")),1)

    def test_consent_rehire_does_not_restore_old_share(self):
        s=self.set_sharing_test_owner()
        self.consent(True)
        self.member_update(2,active=False)
        self.member_update(2,active=True)
        self.assertEqual(len(self.events(s)),1)

    def test_consent_request_replay(self):
        self.set_sharing_test_owner()
        epoch=self.repo.epoch
        for _ in range(2):
            self.repo.change_busy_share(1,2,1,enabled=True,expected_epoch=epoch,request_id="same",now=NOW)
        self.assertEqual(sum(e.action is ManagementAction.CONSENT_GRANT for e in
                              self.repo.management_audit_entries()),1)
        with self.assertRaises(RevisionConflict):
            self.repo.change_busy_share(1,2,1,enabled=False,expected_epoch=epoch,request_id="same",now=NOW)

    def test_history_terminal_after_deleted_without_active_staff(self):
        for i in range(1,4): self.publish(1,i)
        self.publish(1,1,revision=2,kind=ChangeKind.CANCEL_CLIENT)
        self.clock.now=CONTENT.ends_at
        self.publish(1,2,revision=2,kind=ChangeKind.COMPLETE)
        self.publish(1,3,revision=2,kind=ChangeKind.NO_SHOW)
        self.repo.replace_booking_access(BookingAccess(organization_id=1,booking_id=2,
                  source_revision=2,client_profile_id=1,staff_id=1,approved=GRANT,
                  historical_price_kopecks=70000),expected_epoch=self.repo.epoch,now=self.clock.now)
        self.directory_update(staff=tuple(replace(st,active=False) if st.organization_id==1 else st for st in self.d.staff))
        self.org_status(1,OrganizationStatus.DELETED)
        s=self.issue()
        events=self.events(s)
        self.assertEqual(len(events),3)
        price=[e for e in events if str(e["SUMMARY"])=="ORG1-BOOK2"][0]
        self.assertIn("Фактическая стоимость: 700.00 RUB",str(price["DESCRIPTION"]))
        body=self.read(s).body.decode()
        self.assertNotIn("TEST-PHONE",body)
        self.assertNotIn("PRIVATE-PATH",body)
        self.assertNotIn("STAFF1",body)
        self.assertNotIn("Тестовый адрес",body)
        self.assertNotIn("1234.56 RUB",body)

    def test_outbox_creation_retry_and_ack(self):
        s=self.manager.create(1,name="Private label",request_id="notice")
        self.manager.create(1,name="Private label",request_id="notice")
        notices=self.repo.pending_notifications()
        self.assertEqual(len(notices),1)
        notice=notices[0]
        self.assertEqual((notice.recipient_id,notice.subscription_id,notice.created_at),(1,s.subscription.id,NOW))
        self.assertEqual(notices,self.repo.pending_notifications())
        self.repo.acknowledge_notification(notice.id)
        self.repo.acknowledge_notification(notice.id)
        self.assertEqual(self.repo.pending_notifications(),())

    def test_outbox_failure_rolls_back_create_and_indexes(self):
        original=self.repo._add_creation_notice
        def fail(sub):
            original(sub)
            raise RuntimeError("synthetic outbox failure")
        with patch.object(self.repo,"_add_creation_notice",side_effect=fail), self.assertRaises(RuntimeError):
            self.manager.create(1,name="Atomic",request_id="failed")
        self.assertEqual(self.manager.list(1),())
        self.assertEqual(self.repo.pending_notifications(),())
        self.assertEqual(self.repo.management_audit_entries(),())
        fresh=self.manager.create(1,name="Atomic",request_id="failed")
        self.assertEqual(fresh.subscription.id,1)
        self.assertEqual(len(self.repo.pending_notifications()),1)

    def test_no_secrets_in_audit_or_outbox(self):
        s=self.manager.create(1,name="PRIVATE-LABEL",request_id="synthetic-operation")
        self.rotate(s,1,"rotate")
        info=repr((self.repo.management_audit_entries(),self.repo.pending_notifications()))
        self.assertNotIn(s.link.token,info)
        self.assertNotIn(s.link.url,info)
        self.assertNotIn(token_digest(s.link.token).hex(),info)
        self.assertNotIn("PRIVATE-LABEL",info)
        self.assertNotIn("synthetic-operation",info)
        self.assertEqual({e.action for e in self.repo.management_audit_entries()},
                         {ManagementAction.CREATE,ManagementAction.ROTATE})

    def test_audit_limit_safe_old_new(self):
        self.limit(3)
        a=self.repo.management_audit_entries()[-1]
        self.assertEqual(a.actor_kind,ActorKind.PLATFORM)
        self.assertEqual(a.reason,AdminReason.SUPPORT.value)
        self.assertEqual(dict(a.before)["limit"],10)
        self.assertEqual(dict(a.after)["limit"],3)

    def test_profile_delete_invalidates_and_cleans_pending_notices(self):
        s=self.issue()
        other=self.issue(profile=2)
        self.repo.delete_profile(1,now=NOW)
        self.assertEqual(self.read(s,"*").status,404)
        self.assertEqual(self.read(other).status,200)
        self.assertEqual({n.recipient_id for n in self.repo.pending_notifications()},{2})
        with self.assertRaises(AccessDenied): self.manager.list(1)

    def test_limit_update_rollback_if_audit_write_fails(self):
        with patch.object(self.repo,"_log_change",side_effect=RuntimeError("write failure")), self.assertRaises(RuntimeError):
            self.limit(3)
        self.assertEqual(self.repo.limit_state().value,10)
        self.assertEqual(self.limit(3).value,3)

    def test_directory_transition_rolls_back_if_audit_write_fails(self):
        s=self.issue(self.scope(ScopeKind.STAFF_SELF,2))
        with patch.object(self.repo,"_log_change",side_effect=RuntimeError("write failure")), self.assertRaises(RuntimeError):
            self.member_update(2,active=False)
        self.assertEqual(self.read(s).status,200)
        self.assertEqual(self.owned(s).status,SubscriptionStatus.ACTIVE)
        self.member_update(2,active=False)
        self.assertEqual(self.read(s).status,404)

    def test_audit_no_contact_or_calendar_payload(self):
        self.publish(2)
        s=self.set_sharing_test_owner()
        self.consent(True)
        self.read(s)
        self.member_update(2,phone_permission=False)
        self.consent(False,request="withdraw")
        audit=self.repo.management_audit_entries()
        text=repr(audit)
        self.assertNotIn("TEST-PHONE",text)
        self.assertNotIn("Мастер Тест",text)
        self.assertNotIn("PRIVATE-SUMMARY",text)
        self.assertNotIn(s.link.token,text)
        self.assertIn(ManagementAction.CONSENT_GRANT,{a.action for a in audit})
        self.assertIn(ManagementAction.CONSENT_WITHDRAW,{a.action for a in audit})
        self.assertTrue(all(a.at.tzinfo == timezone.utc for a in audit))

    def test_color_invalid_dto_rejected(self):
        for value in ("#1234", "red", "#123456\r\nX:", False):
            with self.assertRaises(SubscriptionError):
                replace(FULL,color=value)

    def test_consent_revoke_upstream_during_read_no_reactivation(self):
        s=self.set_sharing_test_owner()
        self.consent(True)
        self.directory_update(busy_consent=frozenset())
        self.directory_update(busy_consent=O)
        self.assertEqual(len(self.events(s)),1)

    def test_partial_group_old_etag_during_revocation(self):
        self.member_update(3,admin=AdminRights(schedule=True,staff=TWO,fields=ALL))
        self.publish(3,1,staff=1); self.publish(3,2,staff=2)
        s=self.issue(self.scope(ScopeKind.STAFF_GROUP,3,staff=TWO,authority=Authority.ADMIN))
        tag=self.tag(s)
        def mutate(*args,**kw):
            self.member_update(3,admin=AdminRights(schedule=True,staff=O,fields=ALL))
            return render_feed(*args,**kw)
        with patch("experiments.calendar.calendar_feed.render_feed",side_effect=mutate):
            self.assertEqual(self.read(s,tag).status,404)
        self.assertEqual(self.labels(s),{"ORG3-BOOK1"})

    def test_new_reminder_configuration_does_not_change_event_sequence(self):
        original=self.publish(1).state
        s=self.manager.create(1,name="Reminder",request_id="initial")
        etag=self.tag(s)
        self.manager.configure(1,s.subscription.id,expected_revision=1,
            settings=replace(default_scoped_settings("UTC"),reminder_minutes=(30,)))
        r=self.read(s,etag)
        self.assertEqual(r.status,200)
        e=Calendar.from_ical(r.body).walk("VEVENT")[0]
        self.assertEqual(int(e["SEQUENCE"]),original.event.sequence)
        self.assertEqual(len(e.walk("VALARM")),1)

    def test_hidden_block_identity_and_colors(self):
        s = self.set_sharing_test_owner()
        self.consent(True)
        self.directory_update(organizations=tuple(
            replace(o, color="#112233") if o.id == 2 else o for o in self.d.organizations))
        for settings in (default_scoped_settings("UTC"),
                         replace(FULL, show_staff=False, show_organization=False)):
            self.manager.configure(2, s.subscription.id, expected_revision=self.owned(s).revision,
                                   settings=settings)
            events = self.events(s)
            self.assertEqual(len(events), 2)
            for event in events:
                self.assertNotIn("Мастер Тест", str(event["SUMMARY"]))
                self.assertNotIn("X-TIMEPOLIS-COLOR", event)

    def test_admin_without_staff_fields_receives_only_busy(self):
        self.directory_update(staff=tuple(
            replace(st, display_name="Hidden", color="#123456")
            if st.organization_id == 3 else st for st in self.d.staff))
        self.put_blocks(self.block(org=3))
        s = self.issue(self.scope(ScopeKind.STAFF_SELECTED, 3, staff=O, authority=Authority.ADMIN))
        event, = self.events(s)
        self.assertEqual(str(event["SUMMARY"]), "Занято")
        self.assertNotIn("X-TIMEPOLIS-COLOR", event)

    def test_outer_rollback_cancels_busy_consent(self):
        s = self.set_sharing_test_owner()
        before = self.repo.epoch
        with self.assertRaises(RuntimeError), self.repo.transaction():
            self.consent(True)
            raise RuntimeError("abort outer transaction")
        self.assertEqual(len(self.events(s)), 1)
        self.assertEqual(self.repo.epoch, before)

    def test_outer_rollback_cancels_booking_and_blocks(self):
        s = self.issue(self.scope(ScopeKind.ORGANIZATION, 4))
        with self.assertRaises(RuntimeError), self.repo.transaction():
            self.publish(4)
            self.put_blocks(self.block(org=4))
            raise RuntimeError("abort outer transaction")
        self.assertEqual(self.events(s), [])

    def test_failed_admin_audit_never_records_success(self):
        original = self.repo._log_change
        def fail_success(action, **kw):
            if kw.get("result") == "allowed":
                raise RuntimeError("audit failure")
            original(action, **kw)
        with patch.object(self.repo, "_log_change", side_effect=fail_success), self.assertRaises(RuntimeError):
            self.repo.read_administrative(self.ctx(), self.scope(ScopeKind.ORGANIZATION, 4),
                                          settings=FULL, clock=self.clock, namespace=NAMESPACE)
        self.assertEqual([a.result for a in self.repo.audit_entries()], ["error"])
        self.assertEqual([a.result for a in self.repo.management_audit_entries()], ["error"])
