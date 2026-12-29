"""Experimental adapter: one coherent, versioned directory and booking projection.

No live authorization, I/O, persistence or real administrative endpoint.
"""
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from .calendar_access import AccessPolicy, BookingAccess, Directory, OrganizationStatus
from .calendar_changes import ChangeKind, Operation, OperationResult, Outcome
from .calendar_feed import render_feed
from .calendar_lifecycle import apply_operation
from .calendar_scopes import CalendarScope, ScopeKind, TimeBlock, BlockKind, identity
from .calendar_subscriptions import Subscription, SubscriptionSettings
from .calendar_validation import utc_datetime
from .subscription_repository import (DisplayField, EventGrant, FeedEntry, FeedSnapshot,
                                      MemorySubscriptionRepository)
from .subscription_tokens import AccessDenied, RevisionConflict, SubscriptionError


class AdminReason(StrEnum):
    SUPPORT = "support"
    AUDIT = "audit"
    INCIDENT = "incident"
    CORRECTION = "correction"


@dataclass(frozen=True, slots=True, kw_only=True)
class AdministrativeContext:
    """Trusted, authenticated principal. No bearer URL or arbitrary reason text."""
    profile_id: int
    operation_id: UUID
    reason: AdminReason | None = None

    def __post_init__(self) -> None:
        identity(self.profile_id)
        if not isinstance(self.operation_id, UUID) or self.operation_id.version != 4:
            raise SubscriptionError("Invalid administrative operation")
        if self.reason is not None and not isinstance(self.reason, AdminReason):
            raise SubscriptionError("Invalid administrative reason")


@dataclass(frozen=True, slots=True, kw_only=True)
class AuditEntry:
    context: AdministrativeContext
    scope: CalendarScope
    at: datetime
    operation: str
    result: str


class ScopedMemoryRepository(MemorySubscriptionRepository):
    """Reuse the token/subscription transaction; derive grants on every read.

    Scope-specific reads cannot fall back to the legacy profile-only grants.
    All authority writes are trusted adapter operations and use one lock.
    """
    def __init__(self, directory: Directory) -> None:
        super().__init__()
        self._directory = directory
        self._access: dict[tuple[int, int], BookingAccess] = {}
        self._blocks: tuple[TimeBlock, ...] = ()
        self._epoch = 0
        self._audit: list[AuditEntry] = []

    @property
    def epoch(self) -> int:
        with self._lock:
            return self._epoch

    def replace_directory(self, directory: Directory, *, expected_revision: int) -> None:
        with self._lock:
            if (self._directory.revision != expected_revision
                    or directory.revision != expected_revision + 1):
                raise RevisionConflict("Directory revision conflict")
            current = {o.id: o for o in self._directory.organizations}
            incoming = {o.id: o for o in directory.organizations}
            if not current.keys() <= incoming.keys() or any(
                    o.status is OrganizationStatus.DELETED
                    and incoming[oid].status is not OrganizationStatus.DELETED
                    for oid, o in current.items()):
                raise SubscriptionError("Organization tombstones must persist")
            prior_staff = {(s.organization_id, s.id): s for s in self._directory.staff}
            next_staff = {(s.organization_id, s.id): s for s in directory.staff}
            if not prior_staff.keys() <= next_staff.keys() or any(
                    next_staff[k].profile_id != s.profile_id for k, s in prior_staff.items()):
                raise SubscriptionError("Staff identities cannot be reused")
            self._directory = directory
            self._epoch += 1

    def _valid_access(self, access: BookingAccess) -> None:
        policy = AccessPolicy(self._directory)
        if (access.organization_id not in policy.orgs
                or (access.organization_id, access.staff_id) not in policy.staff):
            raise SubscriptionError("Booking resource outside organization")

    def publish_booking(self, operation: Operation, access: BookingAccess, *,
                        now: datetime, namespace: UUID) -> OperationResult:
        """Publish the state and its exact-version access facts atomically."""
        with self._lock:
            key = (operation.organization_id, operation.booking_id)
            if (access.organization_id, access.booking_id, access.source_revision) != (
                    *key, operation.source_revision):
                raise SubscriptionError("Booking access version mismatch")
            result = apply_operation(self._states.get(key), operation, now=now,
                                     namespace=namespace)
            if result.outcome in (Outcome.STALE, Outcome.DUPLICATE):
                if (result.outcome is Outcome.DUPLICATE and
                        result.state.source_revision == access.source_revision
                        and self._access.get(key) != access):
                    raise RevisionConflict("Duplicate booking access conflict")
                return result
            self._valid_access(access)
            if operation.kind is ChangeKind.CREATE and AccessPolicy(self._directory).orgs[
                    access.organization_id].status is not OrganizationStatus.ACTIVE:
                raise AccessDenied("Organization does not accept new bookings")
            old = self._access.get(key)
            if old is not None and old.client_profile_id != access.client_profile_id:
                # Not an implicit link/relink from contact or an ordinary transfer.
                raise SubscriptionError("Client identity correction requires separate workflow")
            if old is not None and old.staff_id != access.staff_id and operation.kind is not ChangeKind.UPDATE:
                raise SubscriptionError("Staff reassignment requires booking update")
            if (old is None or old.staff_id != access.staff_id) and not AccessPolicy(
                    self._directory).staff[(access.organization_id, access.staff_id)].active:
                raise AccessDenied("Staff assignment unavailable")
            self._states[key] = result.state
            self._access[key] = access
            self._epoch += 1
            return result

    def replace_booking_access(self, access: BookingAccess, *, expected_epoch: int) -> None:
        """Trusted per-event consent/field change, CAS; never a bearer operation."""
        with self._lock:
            key = (access.organization_id, access.booking_id)
            old = self._access.get(key)
            state = self._states.get(key)
            if (self._epoch != expected_epoch or old is None or state is None
                    or access.source_revision != state.source_revision
                    or (old.client_profile_id, old.staff_id) !=
                       (access.client_profile_id, access.staff_id)):
                raise RevisionConflict("Booking permission conflict")
            self._valid_access(access)
            self._access[key] = access
            self._epoch += 1

    def replace_blocks(self, blocks: tuple[TimeBlock, ...], *, expected_epoch: int) -> None:
        with self._lock:
            if self._epoch != expected_epoch:
                raise RevisionConflict("Time blocks revision conflict")
            if not isinstance(blocks, tuple) or any(not isinstance(b, TimeBlock) for b in blocks):
                raise SubscriptionError("Invalid time blocks")
            policy = AccessPolicy(self._directory)
            seen = set()
            previous = {(b.kind, b.organization_id, b.subject_id, b.id): b for b in self._blocks}
            for block in blocks:
                key = (block.kind, block.organization_id, block.subject_id, block.id)
                if key in seen:
                    raise SubscriptionError("Duplicate time block")
                seen.add(key)
                if block.kind is not BlockKind.PERSONAL_BUSY and (
                        block.organization_id, block.subject_id) not in policy.staff:
                    raise SubscriptionError("Time block outside organization")
                prior = previous.get(key)
                if prior is not None and (block.sequence < prior.sequence
                        or block.created_at != prior.created_at
                        or block.updated_at < prior.updated_at
                        or (block != prior and block.sequence == prior.sequence)):
                    raise RevisionConflict("Time block version conflict")
            self._blocks = blocks
            self._epoch += 1

    def delete_profile(self, profile_id: int, *, now: datetime) -> None:
        with self._lock:
            super().delete_profile(profile_id, now=now)
            self._blocks = tuple(b for b in self._blocks
                                 if not (b.kind is BlockKind.PERSONAL_BUSY and b.subject_id == profile_id))
            self._epoch += 1

    def apply_booking(self, operation: Operation, *, now: datetime,
                      namespace: UUID) -> OperationResult:
        raise AccessDenied("Use version-bound booking publication")

    def grant(self, profile_id: int, organization_id: int, booking_id: int,
              grant: EventGrant | None) -> None:
        raise AccessDenied("Use current authoritative relations")

    def events_for(self, profile_id: int) -> tuple[FeedEntry, ...]:
        raise AccessDenied("Explicit calendar scope required")

    def validate_scope(self, profile_id: int, scope: CalendarScope) -> None:
        if not self.profile_active(profile_id):
            raise AccessDenied("Calendar unavailable")
        AccessPolicy(self._directory).check_scope(profile_id, scope)

    def insert(self, sub: Subscription, digest: bytes, request_id: str) -> None:
        self.validate_scope(sub.profile_id, sub.scope)
        super().insert(sub, digest, request_id)

    def feed_snapshot(self, sub: Subscription) -> FeedSnapshot:
        self.validate_scope(sub.profile_id, sub.scope)
        policy = AccessPolicy(self._directory)
        entries: list[FeedEntry] = []
        for key, state in self._states.items():
            access = self._access.get(key)
            if access is not None:
                grant = policy.booking_grant(sub.profile_id, sub.scope, state, access)
                if grant is not None:
                    entries.append(FeedEntry(state, grant, busy_only=(
                        sub.scope.kind is not ScopeKind.PERSONAL_BOOKINGS and not grant.fields)))
        blocks = tuple(b for b in self._blocks if policy.block_allowed(sub.profile_id, sub.scope, b))
        return FeedSnapshot(tuple(entries), blocks, self._epoch)

    def _administrative_snapshot(self, context: AdministrativeContext,
                                 scope: CalendarScope) -> FeedSnapshot:
        policy = AccessPolicy(self._directory)
        if (not self.profile_active(context.profile_id)
                or context.profile_id not in self._directory.platform_admins
                or scope.kind not in (ScopeKind.ORGANIZATION, ScopeKind.DEPARTMENT,
                                      ScopeKind.STAFF_SELECTED, ScopeKind.STAFF_GROUP)):
            raise AccessDenied("Calendar unavailable")
        oid = next(iter(scope.organizations))
        if (not policy.operational(oid)
                or any((oid, sid) not in policy.staff for sid in scope.staff)
                or (scope.kind is ScopeKind.DEPARTMENT and
                    scope.department not in policy.orgs[oid].departments)):
            raise AccessDenied("Calendar unavailable")
        entries = []
        for key, state in self._states.items():
            access = self._access.get(key)
            if (access is not None and access.source_revision == state.source_revision
                    and policy.staff_in_scope(context.profile_id, scope, key[0], access.staff_id)):
                allowed = access.approved.fields - {DisplayField.PHONE}
                entries.append(FeedEntry(state, EventGrant(fields=allowed,
                    price_kopecks=access.approved.price_kopecks if DisplayField.PRICE in allowed else None)))
        blocks = tuple(b for b in self._blocks if b.kind is not BlockKind.PERSONAL_BUSY
                       and b.organization_id is not None
                       and policy.staff_in_scope(context.profile_id, scope, b.organization_id, b.subject_id))
        return FeedSnapshot(tuple(entries), blocks, self._epoch)

    def read_administrative(self, context: AdministrativeContext, scope: CalendarScope, *,
                            settings: SubscriptionSettings, clock: Callable[[], datetime],
                            namespace: UUID) -> bytes:
        """Separate authenticated, organization-specific panel read, never a secret link."""
        now = utc_datetime(clock())
        result = "error"
        try:
            with self._lock:
                snapshot = self._administrative_snapshot(context, scope)
            body = render_feed(snapshot.entries, settings, now=now,
                               namespace=namespace, blocks=snapshot.blocks)
            with self._lock:
                if self._administrative_snapshot(context, scope) != snapshot:
                    raise AccessDenied("Calendar unavailable")
                self._audit.append(AuditEntry(context=context, scope=scope, at=now,
                    operation="read", result="allowed"))
                result = "allowed"
                return body
        except AccessDenied:
            result = "denied"
            raise
        finally:
            if result != "allowed":
                with self._lock:
                    self._audit.append(AuditEntry(context=context, scope=scope, at=now,
                        operation="read", result=result))

    def audit_entries(self) -> tuple[AuditEntry, ...]:
        """Trusted audit sink inspection, not a public profile API."""
        with self._lock:
            return tuple(self._audit)
