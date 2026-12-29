import unittest
from dataclasses import FrozenInstanceError, replace
from itertools import product

from .calendar_access import (AccessPolicy, AdminRights, BookingAccess, Directory, Membership,
                              Organization, OrganizationStatus, Staff)
from .calendar_changes import BookingStatus
from .calendar_scopes import Authority, CalendarScope, ScopeKind, validate_color
from .calendar_lifecycle import apply_operation
from .calendar_changes import ChangeKind, Operation
from .subscription_repository import DisplayField
from .subscription_test_support import CONTENT, GRANT, NOW, NAMESPACE
from .subscription_tokens import AccessDenied, SubscriptionError


ALL = frozenset(DisplayField)
CUSTOMER = 51
OTHER = 52
PROFILE = 1
O = frozenset({1})
TWO = frozenset({1, 2})
FIELDS = ALL - {DisplayField.PHONE}
SCOPES = (
    CalendarScope(),
    CalendarScope(kind=ScopeKind.STAFF_SELF, organizations=O),
    CalendarScope(kind=ScopeKind.STAFF_SELECTED, organizations=O, staff=O, authority=Authority.ADMIN),
    CalendarScope(kind=ScopeKind.STAFF_SELECTED, organizations=O, staff=frozenset({2}), authority=Authority.ADMIN),
    CalendarScope(kind=ScopeKind.STAFF_GROUP, organizations=O, staff=TWO, authority=Authority.ADMIN),
    CalendarScope(kind=ScopeKind.DEPARTMENT, organizations=O, department=1, authority=Authority.ADMIN),
    CalendarScope(kind=ScopeKind.ORGANIZATION, organizations=O, authority=Authority.ADMIN),
    CalendarScope(kind=ScopeKind.STAFF_SELECTED, organizations=O, staff=O, authority=Authority.OWNER),
    CalendarScope(kind=ScopeKind.STAFF_GROUP, organizations=O, staff=TWO, authority=Authority.OWNER),
    CalendarScope(kind=ScopeKind.DEPARTMENT, organizations=O, department=1, authority=Authority.OWNER),
    CalendarScope(kind=ScopeKind.ORGANIZATION, organizations=O, authority=Authority.OWNER),
    CalendarScope(kind=ScopeKind.PERSONAL_BUSY),
)


def directory(role, status=OrganizationStatus.ACTIVE, *, active=True, consent=True):
    # The matrix oracle below is an explicit table of allowed scope indexes,
    # independent of the functions under test.
    master = role in ("master", "mixed")
    owner = role in ("owner", "mixed")
    rights = {
        "admin_one": AdminRights(schedule=True, staff=O, fields=FIELDS),
        "admin_dept": AdminRights(schedule=True, departments=O, fields=FIELDS),
        "admin_all": AdminRights(schedule=True, all_staff=True, fields=FIELDS),
        "admin_no_schedule": AdminRights(all_staff=True, fields=FIELDS),
        "mixed": AdminRights(schedule=True, staff=O, fields=FIELDS),
    }.get(role, AdminRights())
    return Directory(revision=1,
        organizations=(Organization(id=1, status=status, departments=TWO),
                       Organization(id=2, departments=TWO)),
        staff=(Staff(organization_id=1, id=1, profile_id=PROFILE if master else 11, department=1),
               Staff(organization_id=1, id=2, profile_id=12, department=2),
               Staff(organization_id=2, id=1, profile_id=13, department=1)),
        memberships=(Membership(organization_id=1, profile_id=PROFILE, active=active,
                     owner=owner, admin=rights, staff_fields=ALL, phone_permission=True),),
        busy_consent=frozenset({PROFILE}) if consent else frozenset(),
        platform_admins=frozenset({PROFILE}) if role == "platform" else frozenset())


def synthetic_state(org, status):
    op = Operation(organization_id=org, booking_id=1, operation_id="create",
    source_revision=1, occurred_at=NOW, kind=ChangeKind.CREATE, content=CONTENT)
    state = apply_operation(None, op, now=NOW, namespace=NAMESPACE).state
    # Authorization oracle uses status as an input; lifecycle validity separately
    # covered by full reducer integration tests.
    return replace(state, crm_status=status)


class ScopeMatrixTests(unittest.TestCase):
    def test_independent_matrix(self):
        allowed = {
          "none": {0}, "master": {0, 1, 11}, "admin_one": {0, 2, 4},
          "admin_dept": {0, 2, 4, 5}, "admin_all": {0, 2, 3, 4, 5, 6},
          "admin_no_schedule": {0}, "owner": {0, 7, 8, 9, 10},
          "mixed": {0, 1, 2, 4, 7, 8, 9, 10, 11}, "platform": {0},
        }
        staff_selection = {1:{1}, 2:{1}, 3:{2}, 4:{1,2}, 5:{1},
                           6:{1,2}, 7:{1}, 8:{1,2}, 9:{1}, 10:{1,2}}
        count = 0
        for role, status, active, consent, index, org, sid, own, visit in product(
                allowed, OrganizationStatus, (True, False), (True, False),
                range(len(SCOPES)), (1, 2), (1, 2), (True, False), BookingStatus):
            count += 1
            scope = SCOPES[index]
            expected_scope = index in allowed[role]
            if index != 0 and (not active or status in (OrganizationStatus.ARCHIVED, OrganizationStatus.DELETED)):
                expected_scope = False
            if index == 11 and not consent:
                expected_scope = False
            policy = AccessPolicy(directory(role, status, active=active, consent=consent))
            with self.subTest(role=role, status=status, active=active, consent=consent,
                              index=index, org=org, sid=sid, own=own, visit=visit):
                if not expected_scope:
                    with self.assertRaises(AccessDenied):
                        policy.check_scope(PROFILE, scope)
                    continue
                policy.check_scope(PROFILE, scope)
                if index == 0:
                    expected_event = own and (org == 2 or status in (
                        OrganizationStatus.ACTIVE, OrganizationStatus.SUSPENDED)
                        or status is OrganizationStatus.ARCHIVED and visit is not BookingStatus.CONFIRMED
                        or status is OrganizationStatus.DELETED and visit is not BookingStatus.CONFIRMED)
                else:
                    expected_event = org == 1 and sid in staff_selection.get(index, set())
                    if index == 4 and role in ("admin_one", "admin_dept", "mixed"):
                        expected_event = expected_event and sid == 1
                if org == 2 and sid == 2:
                    expected_event = False  # nonexistent composite resource
                grant = policy.booking_grant(PROFILE, scope, synthetic_state(org, visit),
                     BookingAccess(organization_id=org, booking_id=1, source_revision=1,
                       client_profile_id=PROFILE if own else CUSTOMER, staff_id=sid, approved=GRANT))
                self.assertEqual(grant is not None, expected_event)
                if grant is not None:
                    self.assertEqual(DisplayField.PHONE in grant.fields, index == 1)
        self.assertEqual(count, 55296)


class ScopeValidationTests(unittest.TestCase):
    def test_immutable_scope(self):
        with self.assertRaises(FrozenInstanceError):
            SCOPES[0].kind = ScopeKind.ORGANIZATION

    def test_scope_shapes(self):
        invalid = (
            dict(kind=ScopeKind.ORGANIZATION, organizations=TWO, authority=Authority.OWNER),
            dict(kind=ScopeKind.ORGANIZATION, organizations=O),
            dict(kind=ScopeKind.PERSONAL_BOOKINGS, organizations=O),
            dict(kind=ScopeKind.STAFF_SELF),
            dict(kind=ScopeKind.STAFF_SELF, organizations=O, authority=Authority.ADMIN),
            dict(kind=ScopeKind.STAFF_GROUP, organizations=O, staff=O, authority=Authority.OWNER),
            dict(kind=ScopeKind.STAFF_SELECTED, organizations=O, staff=TWO, authority=Authority.OWNER),
            dict(kind=ScopeKind.DEPARTMENT, organizations=O, authority=Authority.OWNER),
            dict(kind=ScopeKind.PERSONAL_BUSY, staff=O),
            dict(kind="personal_bookings"),
            dict(kind=ScopeKind.STAFF_SELF, organizations=frozenset({True})),
            dict(kind=ScopeKind.STAFF_SELF, organizations={1}),
        )
        for kwargs in invalid:
            with self.subTest(kwargs=kwargs), self.assertRaises(SubscriptionError):
                CalendarScope(**kwargs)

    def test_colors(self):
        for value in (None, "#00a0BF", "#ffffff", "#000000"):
            validate_color(value)
        for value in ("red", "#abc", "#abcdef00", "#12x456", "#123456\r\nX:", 123):
            with self.assertRaises(SubscriptionError):
                validate_color(value)

    def test_duplicate_organization(self):
        with self.assertRaises(SubscriptionError):
            Directory(revision=1, organizations=(Organization(id=1), Organization(id=1)))

    def test_duplicate_local_staff(self):
        d = directory("owner")
        with self.assertRaises(SubscriptionError):
            replace(d, staff=d.staff + (d.staff[0],))

    def test_cross_org_permission(self):
        d = directory("admin_all")
        with self.assertRaises(SubscriptionError):
            replace(d, memberships=(replace(d.memberships[0], admin=AdminRights(schedule=True,
                                  staff=frozenset({999}))),))

    def test_stale_booking_version_denied(self):
        p = AccessPolicy(directory("master"))
        grant = p.booking_grant(PROFILE, SCOPES[1], synthetic_state(1, BookingStatus.CONFIRMED),
            BookingAccess(organization_id=1, booking_id=1, source_revision=2,
                            client_profile_id=CUSTOMER, staff_id=1, approved=GRANT))
        self.assertIsNone(grant)
