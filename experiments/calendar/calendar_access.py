"""Live authorization projection, not a second role administration system.

All membership, effective grants, resource identities and consent are supplied
by a trusted authorization/CRM adapter, never by a bearer request.
"""
from dataclasses import dataclass, field
from enum import StrEnum

from .calendar_changes import BookingStatus, CalendarState
from .calendar_scopes import Authority, BlockKind, BlockPresentation, CalendarScope, ScopeKind, TimeBlock, identity, ids, validate_color
from .calendar_validation import validate_text
from .subscription_repository import DisplayField, EventGrant
from .subscription_tokens import AccessDenied, SubscriptionError


class OrganizationStatus(StrEnum):
    ACTIVE = "active"
    SUSPENDED = "suspended"
    ARCHIVED = "archived"
    DELETED = "deleted"


@dataclass(frozen=True, slots=True, kw_only=True)
class Organization:
    id: int
    status: OrganizationStatus = OrganizationStatus.ACTIVE
    departments: frozenset[int] = frozenset()
    color: str | None = None

    def __post_init__(self) -> None:
        identity(self.id)
        ids(self.departments)
        validate_color(self.color)
        if not isinstance(self.status, OrganizationStatus):
            raise SubscriptionError("Invalid organization status")


@dataclass(frozen=True, slots=True, kw_only=True)
class Staff:
    organization_id: int
    id: int
    profile_id: int
    active: bool = True
    department: int | None = None
    color: str | None = None
    display_name: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        for value in (self.organization_id, self.id, self.profile_id):
            identity(value)
        if self.department is not None:
            identity(self.department)
        validate_color(self.color)
        validate_text(self.display_name)
        if type(self.active) is not bool:
            raise SubscriptionError("Invalid active flag")


def validate_fields(fields: frozenset[DisplayField]) -> None:
    if not isinstance(fields, frozenset) or any(not isinstance(f, DisplayField) for f in fields):
        raise SubscriptionError("Invalid permitted fields")


@dataclass(frozen=True, slots=True, kw_only=True)
class AdminRights:
    """Effective rights after role, individual limits and assignment checks."""
    schedule: bool = False
    all_staff: bool = False
    staff: frozenset[int] = frozenset()
    departments: frozenset[int] = frozenset()
    fields: frozenset[DisplayField] = frozenset()

    def __post_init__(self) -> None:
        ids(self.staff)
        ids(self.departments)
        validate_fields(self.fields)
        if type(self.schedule) is not bool or type(self.all_staff) is not bool:
            raise SubscriptionError("Invalid schedule rights")


@dataclass(frozen=True, slots=True, kw_only=True)
class Membership:
    organization_id: int
    profile_id: int
    active: bool = True
    owner: bool = False
    admin: AdminRights = AdminRights()
    staff_fields: frozenset[DisplayField] = frozenset()
    phone_permission: bool = False

    def __post_init__(self) -> None:
        identity(self.organization_id)
        identity(self.profile_id)
        validate_fields(self.staff_fields)
        if not isinstance(self.admin, AdminRights) or any(type(v) is not bool for v in
                (self.active, self.owner, self.phone_permission)):
            raise SubscriptionError("Invalid membership")


@dataclass(frozen=True, slots=True, kw_only=True)
class BookingAccess:
    """Explicit, version-bound linkage from authoritative CRM; no contact matching."""
    organization_id: int
    booking_id: int
    source_revision: int
    client_profile_id: int | None
    staff_id: int
    approved: EventGrant = field(repr=False)
    historical_price_kopecks: int | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        for value in (self.organization_id, self.booking_id, self.source_revision, self.staff_id):
            identity(value)
        if self.client_profile_id is not None:
            identity(self.client_profile_id)
        if self.historical_price_kopecks is not None and (type(self.historical_price_kopecks) is not int
                or not 0 <= self.historical_price_kopecks <= 2**63 - 1):
            raise SubscriptionError("Invalid actual historical price")
        if not isinstance(self.approved, EventGrant):
            raise SubscriptionError("Invalid approved fields")


@dataclass(frozen=True, slots=True, kw_only=True)
class Directory:
    revision: int
    organizations: tuple[Organization, ...] = ()
    staff: tuple[Staff, ...] = ()
    memberships: tuple[Membership, ...] = ()
    busy_consent: frozenset[int] = frozenset()
    platform_admins: frozenset[int] = frozenset()
    busy_shares: frozenset[tuple[int, int]] = frozenset()

    def __post_init__(self) -> None:
        identity(self.revision)
        ids(self.busy_consent)
        ids(self.platform_admins)
        for values, cls in ((self.organizations, Organization), (self.staff, Staff),
                            (self.memberships, Membership)):
            if not isinstance(values, tuple) or any(not isinstance(v, cls) for v in values):
                raise SubscriptionError("Invalid directory collection")
        orgs = {o.id: o for o in self.organizations}
        staff = {(s.organization_id, s.id): s for s in self.staff}
        members = {(m.organization_id, m.profile_id): m for m in self.memberships}
        if (len(orgs) != len(self.organizations) or len(staff) != len(self.staff)
                or len(members) != len(self.memberships)
                or len({(s.organization_id, s.profile_id) for s in self.staff if s.active})
                   != sum(s.active for s in self.staff)):
            raise SubscriptionError("Duplicate directory identity")
        if not isinstance(self.busy_shares, frozenset):
            raise SubscriptionError("Invalid consent collection")
        for key in self.busy_shares:
            if not isinstance(key, tuple) or len(key) != 2:
                raise SubscriptionError("Invalid consent identity")
            identity(key[0])
            identity(key[1])
            if key not in staff:
                raise SubscriptionError("Consent outside organization")
        for s in self.staff:
            org = orgs.get(s.organization_id)
            if org is None or (s.department is not None and s.department not in org.departments):
                raise SubscriptionError("Staff outside organization")
        for m in self.memberships:
            if m.organization_id not in orgs:
                raise SubscriptionError("Membership outside organization")
            if (not m.admin.departments <= orgs[m.organization_id].departments
                    or any((m.organization_id, sid) not in staff for sid in m.admin.staff)):
                raise SubscriptionError("Permission outside organization")


class AccessPolicy:
    def __init__(self, directory: Directory) -> None:
        self.directory = directory
        self.orgs = {o.id: o for o in directory.organizations}
        self.staff = {(s.organization_id, s.id): s for s in directory.staff}
        self.members = {(m.organization_id, m.profile_id): m for m in directory.memberships}
        # Directory validates uniqueness of an active staff assignment for
        # (organization, profile). Membership is still checked live.
        self._active_staff = {(s.organization_id, s.profile_id): s.id
                              for s in directory.staff if s.active}
        self._staff_orgs: dict[int, set[int]] = {}
        for oid, profile in self._active_staff:
            self._staff_orgs.setdefault(profile, set()).add(oid)

    def operational(self, org_id: int) -> bool:
        org = self.orgs.get(org_id)
        return org is not None and org.status in (OrganizationStatus.ACTIVE, OrganizationStatus.SUSPENDED)

    def member(self, org_id: int, profile: int) -> Membership | None:
        member = self.members.get((org_id, profile))
        return member if member is not None and member.active and self.operational(org_id) else None

    def own_staff(self, profile: int, org_id: int) -> set[int]:
        if self.member(org_id, profile) is None:
            return set()
        sid = self._active_staff.get((org_id, profile))
        return {sid} if sid is not None else set()

    def has_staff_role(self, profile: int) -> bool:
        return any(self.own_staff(profile, oid) for oid in self._staff_orgs.get(profile, set()))

    def admin_staff(self, rights: AdminRights, staff: Staff) -> bool:
        return rights.schedule and (rights.all_staff or staff.id in rights.staff
                                    or staff.department in rights.departments)

    def check_scope(self, profile: int, scope: CalendarScope, *, require_all: bool = False) -> None:
        kind = scope.kind
        if kind is ScopeKind.PERSONAL_BOOKINGS:
            return
        if kind is ScopeKind.PERSONAL_BUSY:
            if self.has_staff_role(profile) and profile in self.directory.busy_consent:
                return
            raise AccessDenied("Calendar unavailable")
        if kind is ScopeKind.STAFF_SELF:
            if all(self.own_staff(profile, oid) for oid in scope.organizations):
                return
            raise AccessDenied("Calendar unavailable")
        oid = next(iter(scope.organizations))
        member = self.member(oid, profile)
        if member is None:
            raise AccessDenied("Calendar unavailable")
        selected = [self.staff.get((oid, sid)) for sid in scope.staff]
        if any(s is None for s in selected):
            raise AccessDenied("Calendar unavailable")
        if kind is ScopeKind.DEPARTMENT and scope.department not in self.orgs[oid].departments:
            raise AccessDenied("Calendar unavailable")
        if scope.authority is Authority.OWNER and member.owner:
            return
        rights = member.admin
        if scope.authority is Authority.ADMIN and rights.schedule:
            if kind is ScopeKind.ORGANIZATION and rights.all_staff:
                return
            if kind is ScopeKind.DEPARTMENT and (rights.all_staff or scope.department in rights.departments):
                return
            if kind in (ScopeKind.STAFF_SELECTED, ScopeKind.STAFF_GROUP):
                permitted = [s is not None and self.admin_staff(rights, s) for s in selected]
                if (all(permitted) if require_all else any(permitted)):
                    return
        raise AccessDenied("Calendar unavailable")

    def staff_in_scope(self, profile: int, scope: CalendarScope, oid: int, sid: int) -> bool:
        if oid not in scope.organizations or not self.operational(oid):
            return False
        staff = self.staff.get((oid, sid))
        if staff is None:
            return False
        if scope.kind is ScopeKind.STAFF_SELF:
            return sid in self.own_staff(profile, oid)
        if scope.kind in (ScopeKind.STAFF_SELECTED, ScopeKind.STAFF_GROUP):
            return sid in scope.staff
        if scope.kind is ScopeKind.DEPARTMENT:
            return staff.department == scope.department
        return scope.kind is ScopeKind.ORGANIZATION

    def ordinary_staff_allowed(self, profile: int, scope: CalendarScope, oid: int, sid: int) -> bool:
        if not self.staff_in_scope(profile, scope, oid, sid):
            return False
        if scope.authority is Authority.ADMIN:
            member = self.member(oid, profile)
            staff = self.staff.get((oid, sid))
            return member is not None and staff is not None and self.admin_staff(member.admin, staff)
        return True

    def share_valid(self, key: tuple[int, int]) -> bool:
        staff = self.staff.get(key)
        return (staff is not None and staff.profile_id in self.directory.busy_consent
                and staff.id in self.own_staff(staff.profile_id, staff.organization_id))

    def booking_grant(self, profile: int, scope: CalendarScope, state: CalendarState,
                      access: BookingAccess) -> EventGrant | None:
        self.check_scope(profile, scope)
        event = state.event
        if (event.organization_id, event.booking_id, state.source_revision) != (
                access.organization_id, access.booking_id, access.source_revision):
            return None
        oid = access.organization_id
        org = self.orgs.get(oid)
        if org is None or (oid, access.staff_id) not in self.staff:
            return None
        approved = access.approved
        master = False
        phone = False
        if scope.kind is ScopeKind.PERSONAL_BOOKINGS:
            if access.client_profile_id != profile:
                return None
            if org.status is OrganizationStatus.DELETED and state.crm_status is BookingStatus.CONFIRMED:
                return None
            if org.status is OrganizationStatus.ARCHIVED and state.crm_status is BookingStatus.CONFIRMED:
                return None
            allowed = approved.fields
            if org.status is OrganizationStatus.DELETED:
                # Archived customer history survives independently of active
                # staff; no staff contact/description/address from CRM.
                allowed &= {DisplayField.ORGANIZATION, DisplayField.SERVICE, DisplayField.PRICE}
        elif scope.kind is ScopeKind.PERSONAL_BUSY:
            return None
        else:
            if not self.ordinary_staff_allowed(profile, scope, oid, access.staff_id):
                return None
            member = self.member(oid, profile)
            if member is None:
                return None
            if scope.kind is ScopeKind.STAFF_SELF:
                master = True
                allowed = approved.fields & member.staff_fields
                phone = member.phone_permission and approved.phone_permission
            elif scope.authority is Authority.OWNER:
                allowed = approved.fields
            else:
                allowed = approved.fields & member.admin.fields
        if not (master and phone):
            allowed = allowed - {DisplayField.PHONE}
        price = approved.price_kopecks
        actual_price = False
        if scope.kind is ScopeKind.PERSONAL_BOOKINGS and state.crm_status is not BookingStatus.CONFIRMED:
            if access.historical_price_kopecks is not None or org.status is OrganizationStatus.DELETED:
                price = access.historical_price_kopecks
                actual_price = price is not None
        return EventGrant(fields=allowed, is_master=master, phone_permission=phone,
                          price_kopecks=price if DisplayField.PRICE in allowed else None,
                          phone=approved.phone if DisplayField.PHONE in allowed else None,
                          actual_price=actual_price and DisplayField.PRICE in allowed)

    def block_presentations(self, profile: int, scope: CalendarScope,
                            block: TimeBlock) -> tuple[BlockPresentation, ...]:
        self.check_scope(profile, scope)
        management = scope.authority in (Authority.ADMIN, Authority.OWNER)
        fields = frozenset(DisplayField)
        if scope.authority is Authority.ADMIN or scope.kind is ScopeKind.STAFF_SELF:
            member = self.member(block.organization_id or next(iter(scope.organizations)), profile)
            if member is None:
                return ()
            fields = member.admin.fields if management else member.staff_fields
        show_staff = DisplayField.STAFF in fields
        show_org = DisplayField.ORGANIZATION in fields
        if block.kind is BlockKind.PERSONAL_BUSY:
            if (scope.kind in (ScopeKind.PERSONAL_BUSY, ScopeKind.STAFF_SELF)
                    and block.subject_id == profile and profile in self.directory.busy_consent
                    and self.has_staff_role(profile)):
                return (BlockPresentation(block=block),)
            if not management:
                return ()
            return tuple(BlockPresentation(block=block, staff_name=staff.display_name if show_staff else None,
                         staff_color=staff.color if show_staff else None,
                         organization_color=self.orgs[staff.organization_id].color if show_org else None,
                         shared_identity=(staff.organization_id, staff.id), describe_kind=show_staff)
                         for key in self.directory.busy_shares
                         if self.share_valid(key) and (staff := self.staff[key]).profile_id == block.subject_id
                         and self.ordinary_staff_allowed(profile, scope, *key))
        if block.organization_id is None or not self.ordinary_staff_allowed(
                profile, scope, block.organization_id, block.subject_id):
            return ()
        staff = self.staff[(block.organization_id, block.subject_id)]
        return (BlockPresentation(block=block, staff_name=staff.display_name if management and show_staff else None,
                    staff_color=staff.color if show_staff else None,
                    organization_color=self.orgs[block.organization_id].color if show_org else None,
                    describe_kind=management and show_staff),)

    def block_allowed(self, profile: int, scope: CalendarScope, block: TimeBlock) -> bool:
        return bool(self.block_presentations(profile, scope, block))
