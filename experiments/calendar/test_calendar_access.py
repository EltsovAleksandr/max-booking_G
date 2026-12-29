import unittest
from dataclasses import replace
from datetime import timedelta
from unittest.mock import patch
from threading import Event, Thread
from uuid import UUID
from icalendar import Calendar

from .calendar_access import AdminRights, BookingAccess, Directory, Membership, Organization, OrganizationStatus, Staff
from .calendar_access_repository import AdministrativeContext, AdminReason, ScopedMemoryRepository
from .calendar_changes import ChangeKind
from .calendar_changes import Operation
from .calendar_feed import CalendarFeed, render_feed
from .calendar_scopes import Authority, BlockKind, CalendarScope, ScopeKind, TimeBlock
from .calendar_subscriptions import SubscriptionManager, SubscriptionStatus, default_scoped_settings
from .subscription_repository import DisplayField
from .subscription_test_support import BASE_URL, CONTENT, FULL, GRANT, Clock, Entropy, NOW, NAMESPACE
from .subscription_tokens import AccessDenied, RevisionConflict, SubscriptionError
from .test_calendar_scopes import ALL, O, TWO, SCOPES, directory


class AccessTests(unittest.TestCase):
    def setUp(self):
        # Same local staff ID in different tenants. One profile has different
        # roles; never merge its permissions across scope/tenant.
        self.d = Directory(revision=1,
            organizations=tuple(Organization(id=i, departments=TWO) for i in range(1,5)),
            staff=(Staff(organization_id=1,id=1,profile_id=41,department=1),
                   Staff(organization_id=2,id=1,profile_id=1,department=1),
                   Staff(organization_id=2,id=2,profile_id=2,department=2),
                   Staff(organization_id=3,id=1,profile_id=43,department=1),
                   Staff(organization_id=3,id=2,profile_id=44,department=2),
                   Staff(organization_id=4,id=1,profile_id=45,department=1),
                   Staff(organization_id=4,id=2,profile_id=46,department=2)),
            memberships=(Membership(organization_id=2,profile_id=1,staff_fields=ALL,phone_permission=True),
                         Membership(organization_id=2,profile_id=2,staff_fields=ALL,phone_permission=True),
                         Membership(organization_id=3,profile_id=1,admin=AdminRights(schedule=True,staff=O)),
                         Membership(organization_id=4,profile_id=1,owner=True),
                         Membership(organization_id=4,profile_id=2,owner=True)),
            busy_consent=O, platform_admins=frozenset({9}))
        self.repo = ScopedMemoryRepository(self.d)
        for profile in (1,2,9):
            self.repo.add_profile(profile)
        self.clock=Clock()
        self.manager=SubscriptionManager(self.repo, clock=self.clock, base_url=BASE_URL, random_bytes=Entropy())
        self.feed=CalendarFeed(self.repo, clock=self.clock, namespace=NAMESPACE)
        self.counter=0

    def scope(self, kind, org=4, *, staff=frozenset(), department=None, authority=Authority.OWNER):
        if kind in (ScopeKind.PERSONAL_BOOKINGS, ScopeKind.PERSONAL_BUSY):
            return CalendarScope(kind=kind)
        if kind is ScopeKind.STAFF_SELF:
            return CalendarScope(kind=kind,organizations=frozenset({org}))
        return CalendarScope(kind=kind, organizations=frozenset({org}), staff=staff,
                             department=department, authority=authority)

    def publish(self, org, bid=1, staff=1, client=1, revision=1, kind=ChangeKind.CREATE, approved=GRANT):
        content=replace(CONTENT, service=f"ORG{org}-BOOK{bid}", staff=f"STAFF{staff}") if kind in (
            ChangeKind.CREATE,ChangeKind.UPDATE) else None
        op=Operation(organization_id=org,booking_id=bid,operation_id=f"op-{revision}",source_revision=revision,
                     occurred_at=self.clock.now,kind=kind,content=content)
        access=BookingAccess(organization_id=org,booking_id=bid,source_revision=revision,
                           client_profile_id=client,staff_id=staff,approved=approved)
        return self.repo.publish_booking(op,access,now=self.clock.now,namespace=NAMESPACE)

    def issue(self, scope=CalendarScope(), profile=1, settings=FULL):
        self.counter+=1
        return self.manager.create(profile,name="Fixture",settings=settings,scope=scope,request_id=str(self.counter))

    def read(self, issued, tag=None):
        return self.feed.get(issued.link.token,if_none_match=tag)

    def events(self, issued):
        r=self.read(issued)
        self.assertEqual(r.status,200)
        return Calendar.from_ical(r.body).walk("VEVENT")

    def labels(self, issued):
        return {str(e["SUMMARY"]) for e in self.events(issued)}

    def directory_update(self, **kw):
        next_dir=replace(self.d,revision=self.d.revision+1,**kw)
        self.repo.replace_directory(next_dir,expected_revision=self.d.revision,now=self.clock.now)
        self.d=next_dir

    def org_status(self, org, status):
        self.directory_update(organizations=tuple(replace(o,status=status) if o.id==org else o
                                                  for o in self.d.organizations))

    def member_update(self, org, profile=1, **kw):
        self.directory_update(memberships=tuple(replace(m,**kw) if (m.organization_id,m.profile_id)==(org,profile)
                                                else m for m in self.d.memberships))

    def block(self, personal=False, subject=1, org=2, id=1, kind=BlockKind.BREAK):
        return TimeBlock(id=id, subject_id=subject, organization_id=None if personal else org,
            kind=BlockKind.PERSONAL_BUSY if personal else kind, starts_at=NOW+timedelta(days=1),
            ends_at=NOW+timedelta(days=1,hours=1), created_at=NOW, updated_at=NOW)

    def put_blocks(self, *blocks):
        self.repo.replace_blocks(tuple(blocks),expected_epoch=self.repo.epoch)

    def test_customer_own_all_organizations(self):
        for oid in range(1,5):
            self.publish(oid)
        self.publish(1,2,client=2)
        self.assertEqual(self.labels(self.issue()),{f"ORG{i}-BOOK1" for i in range(1,5)})

    def test_customer_no_staff_privilege_or_phone(self):
        self.publish(2,client=1)
        self.publish(2,2,client=2)
        r=self.read(self.issue())
        self.assertNotIn(b"TEST-PHONE",r.body)
        self.assertNotIn(b"ORG2-BOOK2",r.body)

    def test_staff_self_and_phone(self):
        self.publish(2, client=2)
        self.publish(2,2,staff=2)
        s=self.issue(self.scope(ScopeKind.STAFF_SELF,2))
        self.assertEqual(self.labels(s),{"ORG2-BOOK1"})
        self.assertIn(b"TEST-PHONE", self.read(s).body)

    def test_staff_cannot_choose_colleague(self):
        with self.assertRaises(AccessDenied):
            self.issue(self.scope(ScopeKind.STAFF_SELECTED,2,staff=frozenset({2})))

    def test_staff_multiple_explicit_orgs(self):
        self.directory_update(staff=self.d.staff+(Staff(organization_id=1,id=2,profile_id=1,department=2),),
            memberships=self.d.memberships+(Membership(organization_id=1,profile_id=1,staff_fields=ALL),))
        self.publish(1,staff=2)
        self.publish(2)
        self.publish(3)
        s=self.issue(CalendarScope(kind=ScopeKind.STAFF_SELF,organizations=TWO))
        self.assertEqual(self.labels(s),{"ORG1-BOOK1","ORG2-BOOK1"})
        self.assertEqual(self.labels(self.issue(self.scope(ScopeKind.STAFF_SELF,2))),{"ORG2-BOOK1"})

    def test_admin_limited_busy(self):
        self.publish(3,client=2)
        self.publish(3,2,staff=2,client=2)
        s=self.issue(self.scope(ScopeKind.STAFF_SELECTED,3,staff=O,authority=Authority.ADMIN))
        self.assertEqual(self.labels(s),{"Занято"})
        self.assertEqual(len(self.events(s)),1)
        self.assertNotIn(b"TEST-PHONE",self.read(s).body)
        self.assertNotIn(b"ORG3-BOOK1",self.read(s).body)

    def test_admin_group_denied_then_explicit(self):
        scope=self.scope(ScopeKind.STAFF_GROUP,3,staff=TWO,authority=Authority.ADMIN)
        with self.assertRaises(AccessDenied):
            self.issue(scope)
        self.member_update(3,admin=AdminRights(schedule=True,staff=TWO,fields=ALL))
        self.publish(3)
        self.publish(3,2,staff=2)
        s=self.issue(scope)
        self.assertEqual(self.labels(s),{"ORG3-BOOK1","ORG3-BOOK2"})
        self.assertNotIn(b"TEST-PHONE",self.read(s).body)

    def test_admin_department(self):
        self.member_update(3,admin=AdminRights(schedule=True,departments=O,fields=ALL))
        self.publish(3)
        self.publish(3,2,staff=2)
        s=self.issue(self.scope(ScopeKind.DEPARTMENT,3,department=1,authority=Authority.ADMIN))
        self.assertEqual(self.labels(s),{"ORG3-BOOK1"})

    def test_admin_all_requires_explicit_right(self):
        scope=self.scope(ScopeKind.ORGANIZATION,3,authority=Authority.ADMIN)
        with self.assertRaises(AccessDenied):
            self.issue(scope)
        self.member_update(3,admin=AdminRights(schedule=True,all_staff=True,fields=ALL))
        self.publish(3)
        self.assertEqual(self.labels(self.issue(scope)),{"ORG3-BOOK1"})

    def test_owner_selected_fixed_after_right_expansion(self):
        self.publish(4)
        self.publish(4,2,staff=2)
        self.publish(3)
        s=self.issue(self.scope(ScopeKind.STAFF_SELECTED,4,staff=O))
        before=self.read(s)
        self.member_update(3,owner=True)
        self.assertEqual(self.read(s,dict(before.headers)["ETag"]).status,304)
        self.assertEqual(self.labels(s),{"ORG4-BOOK1"})

    def test_owner_two_orgs_separate_subscriptions(self):
        self.member_update(3,owner=True)
        self.publish(3); self.publish(4)
        self.assertEqual(self.labels(self.issue(self.scope(ScopeKind.ORGANIZATION,3))),{"ORG3-BOOK1"})
        self.assertEqual(self.labels(self.issue(self.scope(ScopeKind.ORGANIZATION,4))),{"ORG4-BOOK1"})

    def test_two_owners_transfer_no_link_inheritance(self):
        self.publish(4)
        scope=self.scope(ScopeKind.ORGANIZATION,4)
        s1,s2=self.issue(scope),self.issue(scope,profile=2)
        self.assertEqual(self.labels(s1),self.labels(s2))
        tag=dict(self.read(s1).headers)["ETag"]
        self.member_update(4,owner=False)
        self.assertEqual(self.read(s1,tag).status,404)
        self.assertEqual(self.read(s2).status,200)
        with self.assertRaises(AccessDenied):
            self.manager.rotate(2,s1.subscription.id,expected_revision=1)

    def test_owner_department(self):
        self.publish(4)
        self.publish(4,2,staff=2)
        self.assertEqual(self.labels(self.issue(self.scope(ScopeKind.DEPARTMENT,4,department=2))),
                         {"ORG4-BOOK2"})

    def test_dismissal(self):
        self.publish(2)
        s=self.issue(self.scope(ScopeKind.STAFF_SELF,2))
        tag=dict(self.read(s).headers)["ETag"]
        self.member_update(2,active=False)
        self.assertEqual(self.read(s,tag).status,404)
        self.assertEqual(self.labels(self.issue()),{"ORG2-BOOK1"})

    def test_role_change_revokes_old_admin_scope(self):
        s=self.issue(self.scope(ScopeKind.STAFF_SELECTED,3,staff=O,authority=Authority.ADMIN))
        self.member_update(3,admin=AdminRights(),owner=True)
        self.assertEqual(self.read(s,"*").status,404)
        self.assertEqual(self.read(self.issue(self.scope(ScopeKind.ORGANIZATION,3))).status,200)

    def test_reassignment_old_and_new_master(self):
        original=self.publish(2,client=2).state
        s1=self.issue(self.scope(ScopeKind.STAFF_SELF,2))
        s2=self.issue(self.scope(ScopeKind.STAFF_SELF,2),profile=2)
        old_tag=dict(self.read(s1).headers)["ETag"]
        new=self.publish(2,staff=2,client=2,revision=2,kind=ChangeKind.UPDATE).state
        self.assertEqual(original.uid,new.uid)
        self.assertEqual(new.event.sequence,original.event.sequence+1)
        self.assertEqual(self.read(s1,old_tag).status,200)
        self.assertEqual(self.labels(s1),set())
        self.assertEqual(self.labels(s2),{"ORG2-BOOK1"})
        self.assertIn(b"TEST-PHONE",self.read(s2).body)

    def test_mixed_roles_four_orgs(self):
        self.publish(1,client=1); self.publish(2,client=2)
        self.publish(3,client=2); self.publish(4,client=2)
        self.assertEqual(self.labels(self.issue()),{"ORG1-BOOK1"})
        self.assertEqual(self.labels(self.issue(self.scope(ScopeKind.STAFF_SELF,2))),{"ORG2-BOOK1"})
        self.assertEqual(self.labels(self.issue(self.scope(ScopeKind.STAFF_SELECTED,3,staff=O,
                                                          authority=Authority.ADMIN))),{"Занято"})
        self.assertEqual(self.labels(self.issue(self.scope(ScopeKind.ORGANIZATION,4))),{"ORG4-BOOK1"})

    def test_phone_permission_each_condition(self):
        self.publish(2,client=2)
        s=self.issue(self.scope(ScopeKind.STAFF_SELF,2))
        tag=dict(self.read(s).headers)["ETag"]
        self.member_update(2,phone_permission=False)
        r=self.read(s,tag)
        self.assertEqual(r.status,200)
        self.assertNotIn(b"TEST-PHONE",r.body)
        self.member_update(2,phone_permission=True)
        self.assertIn(b"TEST-PHONE",self.read(s).body)
        access=BookingAccess(organization_id=2,booking_id=1,source_revision=1,client_profile_id=2,staff_id=1,
                             approved=replace(GRANT,fields=GRANT.fields-{DisplayField.PHONE}))
        self.repo.replace_booking_access(access,expected_epoch=self.repo.epoch,now=self.clock.now)
        self.assertNotIn(b"TEST-PHONE",self.read(s).body)

    def test_phone_opt_out(self):
        self.publish(2,client=2)
        s=self.issue(self.scope(ScopeKind.STAFF_SELF,2),settings=replace(FULL,show_phone=False))
        self.assertNotIn(b"TEST-PHONE",self.read(s).body)

    def test_scope_receipt_conflict(self):
        self.manager.create(1,name="Fixture",settings=FULL,scope=CalendarScope(),request_id="same")
        with self.assertRaises(RevisionConflict):
            self.manager.create(1,name="Fixture",settings=FULL,scope=self.scope(ScopeKind.STAFF_SELF,2),
                                request_id="same")

    def test_scope_cannot_be_changed_during_save(self):
        s=self.issue()
        with self.repo.transaction() as tx, self.assertRaises(RevisionConflict):
            tx.save(replace(s.subscription,revision=2,scope=self.scope(ScopeKind.ORGANIZATION,4)))

    def test_legacy_grant_interface_forbidden(self):
        with self.assertRaises(AccessDenied):
            self.repo.grant(1,4,1,GRANT)
        with self.assertRaises(AccessDenied):
            self.repo.events_for(1)

    def test_personal_busy_only(self):
        self.publish(2)
        self.put_blocks(self.block(personal=True), self.block(personal=True,subject=2,id=2),self.block())
        s=self.issue(self.scope(ScopeKind.PERSONAL_BUSY))
        events=self.events(s)
        self.assertEqual(len(events),1)
        self.assertEqual(str(events[0]["SUMMARY"]),"Занято")
        self.assertEqual(events[0].decoded("dtstart"),NOW+timedelta(days=1))
        self.assertNotIn("DESCRIPTION",events[0])
        self.assertNotIn("LOCATION",events[0])
        self.assertEqual(events[0].walk("VALARM"),[])
        self.assertTrue(str(events[0]["UID"]).startswith("block-"))

    def test_busy_consent_revoke(self):
        self.put_blocks(self.block(personal=True))
        s=self.issue(self.scope(ScopeKind.PERSONAL_BUSY))
        t=dict(self.read(s).headers)["ETag"]
        self.directory_update(busy_consent=frozenset())
        self.assertEqual(self.read(s,t).status,404)
        with self.assertRaises(AccessDenied):
            self.issue(self.scope(ScopeKind.PERSONAL_BUSY))

    def test_staff_blocks_and_consent(self):
        self.put_blocks(self.block(personal=True), self.block(),
                        self.block(id=2,kind=BlockKind.LEAVE),self.block(subject=2,id=1))
        s=self.issue(self.scope(ScopeKind.STAFF_SELF,2))
        self.assertEqual(len(self.events(s)),3)
        t=dict(self.read(s).headers)["ETag"]
        self.directory_update(busy_consent=frozenset())
        self.assertEqual(self.read(s,t).status,200)
        self.assertEqual(len(self.events(s)),2)

    def test_owner_does_not_get_personal_busy(self):
        self.put_blocks(self.block(personal=True))
        self.assertEqual(self.events(self.issue(self.scope(ScopeKind.ORGANIZATION,4))),[])

    def test_work_block_uid_isolation(self):
        self.put_blocks(self.block(id=1,org=4),self.block(id=1,org=2))
        a=self.events(self.issue(self.scope(ScopeKind.ORGANIZATION,4)))[0]
        b=self.events(self.issue(self.scope(ScopeKind.STAFF_SELF,2)))[0]
        self.assertNotEqual(a["UID"],b["UID"])

    def test_org_suspension_archive_restore(self):
        self.publish(4)
        s=self.issue(self.scope(ScopeKind.ORGANIZATION,4))
        self.org_status(4,OrganizationStatus.SUSPENDED)
        self.assertEqual(self.read(s).status,200)
        self.org_status(4,OrganizationStatus.ARCHIVED)
        self.assertEqual(self.read(s,"*").status,404)
        self.org_status(4,OrganizationStatus.ACTIVE)
        self.assertEqual(self.read(s,"*").status,404)
        self.assertEqual(self.labels(self.issue(self.scope(ScopeKind.ORGANIZATION,4))),{"ORG4-BOOK1"})

    def test_client_completed_survives_deleted_org(self):
        self.publish(1)
        self.publish(1,2)
        self.clock.now=CONTENT.ends_at
        self.publish(1,revision=2,kind=ChangeKind.COMPLETE)
        self.org_status(1,OrganizationStatus.DELETED)
        self.assertEqual(self.labels(self.issue()),{"ORG1-BOOK1"})
        with self.assertRaises(SubscriptionError):
            self.org_status(1,OrganizationStatus.ACTIVE)

    def test_cancelled_and_no_show_in_client_history(self):
        self.publish(1); self.publish(1,2)
        self.publish(1,revision=2,kind=ChangeKind.CANCEL_CLIENT)
        self.clock.now=CONTENT.starts_at
        self.publish(1,2,revision=2,kind=ChangeKind.NO_SHOW)
        events=self.events(self.issue())
        self.assertEqual({str(e["STATUS"]) for e in events},{"CANCELLED","CONFIRMED"})
        self.assertTrue(all(not e.walk("VALARM") for e in events))

    def test_admin_panel_audit_and_no_global_secret(self):
        self.publish(4)
        scope=self.scope(ScopeKind.ORGANIZATION,4)
        with self.assertRaises(AccessDenied):
            self.issue(scope,profile=9)
        ctx=AdministrativeContext(profile_id=9,operation_id=UUID("00000000-0000-4000-8000-000000000009"),
                                  reason=AdminReason.SUPPORT)
        body=self.repo.read_administrative(ctx,scope,settings=FULL,clock=self.clock,namespace=NAMESPACE)
        self.assertEqual(len(Calendar.from_ical(body).walk("VEVENT")),1)
        self.assertNotIn(b"TEST-PHONE",body)
        self.assertEqual(self.repo.audit_entries()[0].result,"allowed")
        self.assertEqual(self.repo.audit_entries()[0].context,ctx)
        with self.assertRaises(AccessDenied):
            self.repo.read_administrative(ctx,CalendarScope(),settings=FULL,clock=self.clock,namespace=NAMESPACE)
        self.assertEqual(self.repo.audit_entries()[-1].result,"denied")
        self.assertNotIn("ORG4-BOOK1",repr(self.repo.audit_entries()))

    def test_admin_panel_revoked(self):
        ctx=AdministrativeContext(profile_id=9,operation_id=UUID("00000000-0000-4000-8000-000000000009"))
        self.directory_update(platform_admins=frozenset())
        with self.assertRaises(AccessDenied):
            self.repo.read_administrative(ctx,self.scope(ScopeKind.ORGANIZATION,4),
                    settings=FULL,clock=self.clock,namespace=NAMESPACE)
        self.assertEqual(self.repo.audit_entries()[-1].result,"denied")

    def test_unrelated_write_during_render(self):
        self.publish(4)
        sub = self.issue(self.scope(ScopeKind.ORGANIZATION, 4))
        original = self.read(sub)
        for bid, tag, status in ((2, None, 200), (3, dict(original.headers)["ETag"], 304)):
            def other_org(*args, **kwargs):
                self.publish(1, bid=bid, client=2)
                return render_feed(*args, **kwargs)
            with patch("experiments.calendar.calendar_feed.render_feed", side_effect=other_org):
                response = self.read(sub, tag)
            self.assertEqual(response.status, status)
            self.assertEqual(response.body, original.body if status == 200 else b"")

    def test_repeated_hour_requires_new_sequence(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        start = datetime(2027, 10, 31, 2, 10, tzinfo=ZoneInfo("Europe/Berlin"))
        end = start + timedelta(minutes=20)
        block = replace(self.block(), starts_at=start, ends_at=end)
        self.put_blocks(block)
        later = replace(block, starts_at=start.replace(fold=1), ends_at=end.replace(fold=1))
        with self.assertRaises(RevisionConflict):
            self.put_blocks(later)
        self.put_blocks(replace(later, sequence=1))

    def test_false_authority_rejected(self):
        with self.assertRaises(SubscriptionError):
            CalendarScope(authority=False)

    def test_race_revoke_during_serialization(self):
        self.publish(4)
        s=self.issue(self.scope(ScopeKind.ORGANIZATION,4))
        tag=dict(self.read(s).headers)["ETag"]
        entered,release=Event(),Event()
        result=[]
        def delayed(*args,**kwargs):
            entered.set()
            if not release.wait(5):
                raise AssertionError("Reader timed out")
            return render_feed(*args,**kwargs)
        with patch("experiments.calendar.calendar_feed.render_feed",side_effect=delayed):
            t=Thread(target=lambda:result.append(self.read(s,tag)))
            t.start()
            try:
                self.assertTrue(entered.wait(5))
                self.member_update(4,owner=False)
            finally:
                release.set(); t.join(5)
        self.assertEqual(len(result),1)
        self.assertEqual(result[0].status,404)
        self.assertEqual(result[0].body,b"")
        self.assertNotIn("ETag",dict(result[0].headers))

    def test_race_phone_revoked_during_serialization(self):
        self.publish(2)
        s=self.issue(self.scope(ScopeKind.STAFF_SELF,2))
        tag=dict(self.read(s).headers)["ETag"]
        def mutate(*args,**kwargs):
            self.member_update(2,phone_permission=False)
            return render_feed(*args,**kwargs)
        with patch("experiments.calendar.calendar_feed.render_feed", side_effect=mutate):
            self.assertEqual(self.read(s,tag).status,404)
        r=self.read(s,tag)
        self.assertEqual(r.status,200)
        self.assertNotIn(b"TEST-PHONE",r.body)

    def test_disabled_rotation_revocation_and_profile_deletion(self):
        s=self.issue(self.scope(ScopeKind.ORGANIZATION,4))
        self.manager.set_status(1,s.subscription.id,expected_revision=1,status=SubscriptionStatus.DISABLED)
        self.assertEqual(self.read(s,"*").status,404)
        replacement=self.manager.rotate(1,s.subscription.id,expected_revision=2)
        self.manager.set_status(1,s.subscription.id,expected_revision=3,status=SubscriptionStatus.ACTIVE)
        self.assertEqual(self.read(s).status,404)
        self.assertEqual(self.read(replacement).status,200)
        self.repo.delete_profile(1,now=NOW)
        self.assertEqual(self.read(replacement,"*").status,404)

    def test_directory_stale_write_rejected(self):
        prior=self.d
        self.member_update(4,owner=False)
        with self.assertRaises(RevisionConflict):
            self.repo.replace_directory(prior,expected_revision=prior.revision,now=self.clock.now)

    def test_color_does_not_change_permissions(self):
        self.publish(4)
        s=self.issue(self.scope(ScopeKind.ORGANIZATION,4),
                     settings=replace(FULL,color="#aabbcc"))
        self.assertEqual(self.labels(s),{"ORG4-BOOK1"})
        self.member_update(4,owner=False)
        self.assertEqual(self.read(s).status,404)

    def test_default_settings(self):
        settings=default_scoped_settings("Europe/Moscow")
        self.assertEqual((settings.past_days,settings.future_days,settings.show_reminders,settings.show_price),
                         (90,365,True,False))

    def test_staff_identity_cannot_be_reused(self):
        with self.assertRaises(SubscriptionError):
            self.directory_update(staff=tuple(replace(s,profile_id=99)
                if (s.organization_id,s.id)==(4,1) else s for s in self.d.staff))

    def test_new_booking_during_suspension_denied(self):
        self.publish(4)
        self.org_status(4,OrganizationStatus.SUSPENDED)
        with self.assertRaises(AccessDenied):
            self.publish(4,2)
        self.assertEqual(self.labels(self.issue(self.scope(ScopeKind.ORGANIZATION,4))),{"ORG4-BOOK1"})

    def test_inactive_staff_denies_self(self):
        s=self.issue(self.scope(ScopeKind.STAFF_SELF,2))
        self.directory_update(staff=tuple(replace(x,active=False)
             if (x.organization_id,x.id)==(2,1) else x for x in self.d.staff))
        self.assertEqual(self.read(s,"*").status,404)

    def test_block_version_and_cross_midnight(self):
        block=replace(self.block(personal=True),ends_at=NOW+timedelta(days=2,hours=1))
        self.put_blocks(block)
        s=self.issue(self.scope(ScopeKind.PERSONAL_BUSY))
        events=self.events(s)
        self.assertEqual(events[0].decoded("dtend"),block.ends_at)
        with self.assertRaises(RevisionConflict):
            self.put_blocks(replace(block,ends_at=block.ends_at+timedelta(hours=1)))
        new=replace(block,ends_at=block.ends_at+timedelta(hours=1),sequence=1)
        self.put_blocks(new)
        self.assertEqual(self.events(s)[0]["UID"],events[0]["UID"])
        self.assertEqual(int(self.events(s)[0]["SEQUENCE"]),1)

    def test_cancel_stale_update_never_restores(self):
        s=self.issue(self.scope(ScopeKind.ORGANIZATION,4))
        self.publish(4)
        self.publish(4,revision=2,kind=ChangeKind.CANCEL_OWNER)
        self.publish(4) # exact old create, duplicate
        self.assertEqual(str(self.events(s)[0]["STATUS"]),"CANCELLED")

    def test_reassignment_old_replay_does_not_restore_access(self):
        self.publish(2,client=2)
        self.publish(2,staff=2,client=2,revision=2,kind=ChangeKind.UPDATE)
        self.publish(2,client=2)
        self.assertEqual(self.labels(self.issue(self.scope(ScopeKind.STAFF_SELF,2))),set())

    def test_rotate_during_serialization(self):
        s=self.issue()
        self.publish(1)
        t=dict(self.read(s).headers)["ETag"]
        def mutate(*args,**kwargs):
            self.manager.rotate(1,s.subscription.id,expected_revision=1)
            return render_feed(*args,**kwargs)
        with patch("experiments.calendar.calendar_feed.render_feed",side_effect=mutate):
            self.assertEqual(self.read(s,t).status,404)

    def test_private_summary_and_link_excluded(self):
        self.publish(1)
        r=self.read(self.issue())
        self.assertNotIn(b"PRIVATE-SUMMARY",r.body)
        self.assertNotIn(b"PRIVATE-PATH",r.body)

    def test_approval_scope_does_not_grant_phone_to_owner_even_if_also_master(self):
        self.member_update(2,owner=True)
        self.publish(2)
        s=self.issue(self.scope(ScopeKind.ORGANIZATION,2))
        self.assertNotIn(b"TEST-PHONE",self.read(s).body)
        self.assertIn(b"TEST-PHONE",self.read(self.issue(self.scope(ScopeKind.STAFF_SELF,2))).body)

    def test_dept_membership_change_updates_selection(self):
        self.publish(4,staff=1)
        s=self.issue(self.scope(ScopeKind.DEPARTMENT,4,department=1))
        tag=dict(self.read(s).headers)["ETag"]
        self.directory_update(staff=tuple(replace(b,department=2)
                            if (b.organization_id,b.id)==(4,1) else b for b in self.d.staff))
        self.assertEqual(self.read(s,tag).status,200)
        self.assertEqual(self.labels(s),set())

    def test_staff_assignment_requires_booking_update(self):
        self.publish(2,client=2)
        with self.assertRaises(SubscriptionError):
            self.publish(2,staff=2,client=2,revision=2,kind=ChangeKind.CRM_ONLY)
        self.assertEqual(self.labels(self.issue(self.scope(ScopeKind.STAFF_SELF,2))),{"ORG2-BOOK1"})

    def test_stale_event_permission_cas(self):
        self.publish(2,client=2)
        old=self.repo.epoch
        self.member_update(2,phone_permission=False)
        with self.assertRaises(RevisionConflict):
            self.repo.replace_booking_access(BookingAccess(organization_id=2,booking_id=1,
                source_revision=1,client_profile_id=2,staff_id=1,approved=GRANT),expected_epoch=old,now=self.clock.now)

    def test_admin_panel_race_revocation(self):
        self.publish(4)
        ctx=AdministrativeContext(profile_id=9,operation_id=UUID("00000000-0000-4000-8000-000000000009"))
        def mutate(*args,**kwargs):
            self.directory_update(platform_admins=frozenset())
            return render_feed(*args,**kwargs)
        with patch("experiments.calendar.calendar_access_repository.render_feed",side_effect=mutate):
            with self.assertRaises(AccessDenied):
                self.repo.read_administrative(ctx,self.scope(ScopeKind.ORGANIZATION,4),
                    settings=FULL,clock=self.clock,namespace=NAMESPACE)
        self.assertEqual(self.repo.audit_entries()[-1].result,"denied")
