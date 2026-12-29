"""Trusted adapter boundary and transactional in-memory test repository.

Management uses the authenticated principal, not a caller-chosen profile.
Grant mutation and booking publication are exclusively trusted source operations.
"""
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from threading import RLock
from typing import Protocol
from uuid import UUID

from .calendar_management import (ActorKind, CreationNotice, LimitState, ManagementAction,
                                  ManagementAudit, MutationReceipt, SafeValues)
from .calendar_scopes import BlockPresentation, CalendarScope, ScopeKind, TimeBlock
from .calendar_changes import CalendarState, Operation, OperationResult
from .calendar_lifecycle import apply_operation
from .calendar_subscriptions import (Subscription, SubscriptionSettings, SubscriptionStatus,
                                     positive_id)
from .calendar_validation import utc_datetime, validate_text
from .subscription_tokens import AccessDenied, RevisionConflict, SubscriptionError


class DisplayField(StrEnum):
    ORGANIZATION = "organization"
    SERVICE = "service"
    STAFF = "staff"
    ADDRESS = "address"
    DESCRIPTION = "description"
    PRICE = "price"
    REMINDERS = "reminders"
    PHONE = "phone"


@dataclass(frozen=True, slots=True, kw_only=True)
class EventGrant:
    """Live, per-booking authorization projection, not a complete role model.

    Supplemental fields must already be approved for this recipient by the
    source. A master relationship AND explicit phone permission are mandatory.
    """
    fields: frozenset[DisplayField] = frozenset()
    is_master: bool = False
    phone_permission: bool = False
    price_kopecks: int | None = field(default=None, repr=False)
    phone: str | None = field(default=None, repr=False)
    actual_price: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.fields, frozenset) or any(
                not isinstance(f, DisplayField) for f in self.fields):
            raise SubscriptionError("Invalid visibility grant")
        if any(type(flag) is not bool for flag in (self.is_master, self.phone_permission, self.actual_price)):
            raise SubscriptionError("Invalid permission flags")
        if self.price_kopecks is not None and (type(self.price_kopecks) is not int
                or not 0 <= self.price_kopecks <= 2**63 - 1):
            raise SubscriptionError("Invalid approved price")
        validate_text(self.phone)


@dataclass(frozen=True, slots=True)
class FeedEntry:
    state: CalendarState = field(repr=False)
    grant: EventGrant = field(repr=False)
    busy_only: bool = False
    staff_color: str | None = None
    organization_color: str | None = None


@dataclass(frozen=True, slots=True)
class FeedSnapshot:
    entries: tuple[FeedEntry, ...] = field(repr=False)
    blocks: tuple[TimeBlock | BlockPresentation, ...] = field(default=(), repr=False)
    # Global epoch is diagnostic. Compare the freshly authorized entries,
    # grants and blocks, independent of concurrent writes in other tenants.
    revision: int = field(default=0, compare=False)


@dataclass(frozen=True, slots=True)
class StoredSubscription:
    subscription: Subscription
    digest: bytes = field(repr=False)


@dataclass(frozen=True, slots=True)
class CreationReceipt:
    subscription_id: int
    name: str = field(repr=False)
    settings: SubscriptionSettings
    scope: CalendarScope = CalendarScope()


class SubscriptionRead(Protocol):
    """Lock-consistent read view; callers must not mutate through it."""
    def profile_active(self, profile_id: int) -> bool: ...
    def get(self, subscription_id: int) -> StoredSubscription | None: ...
    def find_digest(self, digest: bytes) -> StoredSubscription | None: ...
    def list_owned(self, profile_id: int) -> tuple[Subscription, ...]: ...
    def feed_snapshot(self, sub: Subscription) -> FeedSnapshot: ...


class SubscriptionUsage(SubscriptionRead, Protocol):
    def record_use(self, subscription_id: int, *, now: datetime) -> None: ...


class SubscriptionTransaction(SubscriptionUsage, Protocol):
    def digest_used(self, digest: bytes) -> bool: ...
    def next_id(self) -> int: ...
    def creation(self, profile_id: int, request_id: str) -> CreationReceipt | None: ...
    def insert(self, sub: Subscription, digest: bytes, request_id: str) -> None: ...
    def save(self, sub: Subscription, *, replacement_digest: bytes | None = None,
             action: ManagementAction = ManagementAction.CONFIGURE) -> None: ...
    def mutation(self, profile_id: int, request_id: str) -> MutationReceipt | None: ...
    def record_mutation(self, profile_id: int, request_id: str, receipt: MutationReceipt) -> None: ...
    def revoke_one(self, subscription_id: int, *, now: datetime, reason: str,
                   actor_kind: ActorKind, actor_id: int | None) -> Subscription: ...
    def revoke_all_owned(self, profile_id: int, *, now: datetime) -> tuple[int, ...]: ...
    def record_use(self, subscription_id: int, *, now: datetime) -> None: ...
    def list_owned(self, profile_id: int) -> tuple[Subscription, ...]: ...
    def events_for(self, profile_id: int) -> tuple[FeedEntry, ...]: ...
    def validate_scope(self, profile_id: int, scope: CalendarScope) -> None: ...
    def feed_snapshot(self, sub: Subscription) -> FeedSnapshot: ...


class SubscriptionRepository(Protocol):
    def read_transaction(self) -> AbstractContextManager[SubscriptionRead]: ...
    def usage_transaction(self, subscription_id: int) -> AbstractContextManager[SubscriptionUsage]: ...
    def transaction(self) -> AbstractContextManager[SubscriptionTransaction]: ...


class MemorySubscriptionRepository:
    """One process. All public read/write workflows hold the same RLock.

    Transaction interface requires atomic commit/rollback in a future durable
    adapter. Each memory write validates first then performs one logical change.
    No real database or user authentication is implemented.
    """

    def __init__(self) -> None:
        self._lock = RLock()
        self._profiles: dict[int, bool] = {}
        self._records: dict[int, StoredSubscription] = {}
        self._digests: dict[bytes, int] = {}
        self._used: set[bytes] = set()
        self._receipts: dict[tuple[int, str], CreationReceipt] = {}
        self._states: dict[tuple[int, int], CalendarState] = {}
        self._grants: dict[tuple[int, int, int], EventGrant] = {}
        self._counter = 0
        self._mutations: dict[tuple[int, str], MutationReceipt] = {}
        self._notices: dict[str, CreationNotice] = {}
        self._notice_delivered: set[str] = set()
        self._management_audit: list[ManagementAudit] = []
        self._limit = LimitState()

    @contextmanager
    def transaction(self) -> Iterator[SubscriptionTransaction]:
        with self._lock:
            # Transactional rollback for subscription writes, receipts, token
            # indexes, quota, audit and Outbox, even under injected write failure.
            backup = (self._records.copy(), self._digests.copy(), self._used.copy(),
                      self._receipts.copy(), self._counter, self._mutations.copy(),
                      self._notices.copy(), self._notice_delivered.copy(),
                      self._management_audit.copy(), self._limit, self._profiles.copy(), self._grants.copy(),
                      self._states.copy())
            try:
                yield self
            except BaseException:
                (self._records, self._digests, self._used, self._receipts,
                 self._counter, self._mutations, self._notices, self._notice_delivered,
                 self._management_audit, self._limit, self._profiles, self._grants,
                 self._states) = backup
                raise

    @contextmanager
    def read_transaction(self) -> Iterator[SubscriptionRead]:
        """Coherent read only: no rollback copies, same lock and authority."""
        with self._lock:
            yield self

    @contextmanager
    def usage_transaction(self, subscription_id: int) -> Iterator[SubscriptionUsage]:
        """Final feed check plus a single-row activity write.

        The caller may only write last_used_at for this subscription. A failed
        activity write restores that row; surrounding full transactions still
        roll back all changes (including reentrant reads).
        """
        with self._lock:
            old = self._records.get(subscription_id)
            try:
                yield self
            except BaseException:
                if old is not None:
                    self._records[subscription_id] = old
                raise

    def add_profile(self, profile_id: int) -> None:
        positive_id(profile_id)
        with self._lock:
            if profile_id in self._profiles and not self._profiles[profile_id]:
                raise AccessDenied("Calendar unavailable")
            self._profiles[profile_id] = True

    def delete_profile(self, profile_id: int, *, now: datetime) -> None:
        positive_id(profile_id)
        now = utc_datetime(now)
        with self.transaction():
            # Profile deletion is a terminal authority decision, not a
            # subscription edit. It must work even at revision exhaustion.
            for sub in self.list_owned(profile_id):
                self.revoke_one(sub.id, now=now, reason="profile_deleted",
                                actor_kind=ActorKind.AUTHORITY, actor_id=None)
                record = self._records.pop(sub.id)
                self._digests.pop(record.digest, None)
            self._profiles[profile_id] = False
            # Retain only hash tombstones and a non-reusable profile identity;
            # erase subscription labels, settings, receipts and grants.
            self._receipts = {k: v for k, v in self._receipts.items() if k[0] != profile_id}
            self._grants = {k: v for k, v in self._grants.items() if k[0] != profile_id}
            self._mutations = {k: v for k, v in self._mutations.items() if k[0] != profile_id}
            removed = {key for key, notice in self._notices.items() if notice.recipient_id == profile_id}
            self._notices = {key: v for key, v in self._notices.items() if key not in removed}
            self._notice_delivered.difference_update(removed)

    def apply_booking(self, operation: Operation, *, now: datetime,
                      namespace: UUID) -> OperationResult:
        with self._lock:
            key = (operation.organization_id, operation.booking_id)
            result = apply_operation(self._states.get(key), operation, now=now,
                                     namespace=namespace)
            self._states[key] = result.state
            return result

    def grant(self, profile_id: int, organization_id: int, booking_id: int,
              grant: EventGrant | None) -> None:
        """Replace current permission; None immediately removes the event."""
        for value in (profile_id, organization_id, booking_id):
            positive_id(value)
        with self._lock:
            if not self.profile_active(profile_id):
                raise AccessDenied("Calendar unavailable")
            if (organization_id, booking_id) not in self._states:
                raise AccessDenied("Calendar unavailable")
            key = (profile_id, organization_id, booking_id)
            if grant is None:
                self._grants.pop(key, None)
            elif isinstance(grant, EventGrant):
                self._grants[key] = grant
            else:
                raise SubscriptionError("Expected event grant")

    # These methods are accessed only inside transaction() by services.
    def profile_active(self, profile_id: int) -> bool:
        return self._profiles.get(profile_id, False)

    def get(self, subscription_id: int) -> StoredSubscription | None:
        return self._records.get(subscription_id)

    def find_digest(self, digest: bytes) -> StoredSubscription | None:
        sub_id = self._digests.get(digest)
        return self._records.get(sub_id) if sub_id is not None else None

    def digest_used(self, digest: bytes) -> bool:
        return digest in self._used

    def next_id(self) -> int:
        positive_id(self._counter + 1)
        return self._counter + 1

    def creation(self, profile_id: int, request_id: str) -> CreationReceipt | None:
        return self._receipts.get((profile_id, request_id))

    def insert(self, sub: Subscription, digest: bytes, request_id: str) -> None:
        positive_id(sub.revision)
        self.validate_scope(sub.profile_id, sub.scope)
        if sum(s.status is not SubscriptionStatus.REVOKED for s in
               self.list_owned(sub.profile_id)) >= self._limit.value:
            raise SubscriptionError("Subscription limit reached")
        if (sub.id != self.next_id() or self.digest_used(digest)
                or self.creation(sub.profile_id, request_id) is not None):
            raise RevisionConflict("Subscription insert conflict")
        self._records[sub.id] = StoredSubscription(sub, digest)
        self._digests[digest] = sub.id
        self._used.add(digest)
        self._receipts[(sub.profile_id, request_id)] = CreationReceipt(
            sub.id, sub.name, sub.settings, sub.scope)
        self._counter = sub.id
        self._add_creation_notice(sub)
        self._log_change(ManagementAction.CREATE, actor_kind=ActorKind.PROFILE,
                         actor_id=sub.profile_id, object_id=sub.id, now=sub.created_at,
                         after=self._safe_subscription(sub))

    def save(self, sub: Subscription, *, replacement_digest: bytes | None = None,
             action: ManagementAction = ManagementAction.CONFIGURE) -> None:
        positive_id(sub.revision)
        old = self._records.get(sub.id)
        if (old is None or old.subscription.profile_id != sub.profile_id
                or old.subscription.scope != sub.scope
                or old.subscription.revision + 1 != sub.revision
                or old.subscription.status is SubscriptionStatus.REVOKED):
            raise RevisionConflict("Subscription update conflict")
        if old.subscription.status is SubscriptionStatus.ACCESS_DISABLED and (
                sub.status is not SubscriptionStatus.ACCESS_DISABLED and replacement_digest is None):
            raise AccessDenied("Calendar unavailable")
        if sub.status is SubscriptionStatus.ACTIVE:
            self.validate_scope(sub.profile_id, sub.scope)
        if replacement_digest is not None and self.digest_used(replacement_digest):
            raise RevisionConflict("Link allocation conflict")
        digest = old.digest if replacement_digest is None else replacement_digest
        if replacement_digest is not None or sub.status in (SubscriptionStatus.REVOKED, SubscriptionStatus.ACCESS_DISABLED):
            self._digests.pop(old.digest, None)
        if sub.status not in (SubscriptionStatus.REVOKED, SubscriptionStatus.ACCESS_DISABLED):
            self._digests[digest] = sub.id
        self._used.add(digest)
        sub = replace(sub, last_used_at=max(
            (v for v in (sub.last_used_at, old.subscription.last_used_at) if v is not None), default=None))
        self._records[sub.id] = StoredSubscription(sub, digest)
        self._log_change(action, actor_kind=ActorKind.PROFILE, actor_id=sub.profile_id,
                         object_id=sub.id, now=sub.updated_at, before=self._safe_subscription(old.subscription),
                         after=self._safe_subscription(sub) + (("name_changed", old.subscription.name != sub.name),))

    def list_owned(self, profile_id: int) -> tuple[Subscription, ...]:
        return tuple(r.subscription for r in self._records.values()
                     if r.subscription.profile_id == profile_id)

    def events_for(self, profile_id: int) -> tuple[FeedEntry, ...]:
        if not self.profile_active(profile_id):
            raise AccessDenied("Calendar unavailable")
        return tuple(FeedEntry(self._states[(org, booking)], grant)
                     for (profile, org, booking), grant in self._grants.items()
                     if profile == profile_id)

    def validate_scope(self, profile_id: int, scope: CalendarScope) -> None:
        # Legacy fixture repository accepts only its original personal mode.
        # It is NOT a role authorization implementation.
        if not self.profile_active(profile_id) or scope.kind is not ScopeKind.PERSONAL_BOOKINGS:
            raise AccessDenied("Calendar unavailable")

    def feed_snapshot(self, sub: Subscription) -> FeedSnapshot:
        self.validate_scope(sub.profile_id, sub.scope)
        return FeedSnapshot(self.events_for(sub.profile_id))

    @staticmethod
    def _safe_subscription(sub: Subscription) -> SafeValues:
        # Never record arbitrary labels or any credential. Settings are typed.
        settings = sub.settings
        return (("status", sub.status.value), ("revision", sub.revision),
                ("past_days", settings.past_days), ("future_days", settings.future_days),
                ("detail", settings.detail.value), ("timezone", settings.timezone),
                ("color", settings.color), ("reminder_minutes", settings.reminder_minutes),
                ("show_reminders", settings.show_reminders), ("show_price", settings.show_price),
                ("show_phone", settings.show_phone), ("show_staff", settings.show_staff),
                ("show_organization", settings.show_organization), ("show_service", settings.show_service),
                ("show_address", settings.show_address), ("show_description", settings.show_description))

    def _log_change(self, action: ManagementAction, *, actor_kind: ActorKind,
                    actor_id: int | None, object_id: int | None, now: datetime,
                    reason: str | None = None, before: SafeValues = (), after: SafeValues = (),
                    result: str = "allowed", operation_id: str | None = None) -> None:
        audit_id = len(self._management_audit) + 1
        self._management_audit.append(ManagementAudit(id=audit_id,
            operation_id=operation_id or f"calendar-audit:{audit_id}", actor_kind=actor_kind,
            actor_id=actor_id, object_id=object_id, action=action, at=utc_datetime(now),
            reason=reason, before=before, after=after, result=result))

    def management_audit_entries(self) -> tuple[ManagementAudit, ...]:
        """Trusted audit reader; not an end-user endpoint."""
        with self._lock:
            return tuple(self._management_audit)

    def _add_creation_notice(self, sub: Subscription) -> None:
        notice_id = f"calendar-subscription-created:{sub.id}"
        if notice_id in self._notices:
            raise RevisionConflict("Duplicate notification")
        self._notices[notice_id] = CreationNotice(id=notice_id,
            idempotency_key=f"subscription:{sub.id}:created", recipient_id=sub.profile_id,
            subscription_id=sub.id, created_at=sub.created_at)

    def pending_notifications(self) -> tuple[CreationNotice, ...]:
        """Trusted outbox consumer. A repeated read returns the same IDs."""
        with self._lock:
            return tuple(v for key, v in self._notices.items() if key not in self._notice_delivered)

    def acknowledge_notification(self, notice_id: str) -> None:
        """Trusted delivered-event acknowledgement; idempotent, no real I/O."""
        with self._lock:
            if notice_id not in self._notices:
                raise AccessDenied("Notification unavailable")
            self._notice_delivered.add(notice_id)

    def mutation(self, profile_id: int, request_id: str) -> MutationReceipt | None:
        return self._mutations.get((profile_id, request_id))

    def record_mutation(self, profile_id: int, request_id: str, receipt: MutationReceipt) -> None:
        if self.mutation(profile_id, request_id) is not None or self.creation(profile_id, request_id) is not None:
            raise RevisionConflict("Operation ID already used")
        self._mutations[(profile_id, request_id)] = receipt

    def limit_state(self) -> LimitState:
        with self._lock:
            return self._limit

    def _retire(self, subscription_id: int, *, now: datetime, reason: str,
                actor_kind: ActorKind, actor_id: int | None,
                status: SubscriptionStatus) -> Subscription:
        old = self._records[subscription_id]
        sub = old.subscription
        if sub.status is SubscriptionStatus.REVOKED or sub.status is status:
            return sub
        # Security revocation must still work at revision exhaustion and
        # cannot be undone by stale changes, even with a saturated revision.
        new = replace(sub, status=status, disabled_reason=reason,
                      updated_at=max(utc_datetime(now), sub.updated_at),
                      revision=min(2**63 - 1, sub.revision + 1))
        self._digests.pop(old.digest, None)
        self._records[sub.id] = StoredSubscription(new, old.digest)
        self._log_change(ManagementAction.REVOKE if status is SubscriptionStatus.REVOKED
                         else ManagementAction.ACCESS_LOST, actor_kind=actor_kind,
                         actor_id=actor_id, object_id=sub.id, now=now, reason=reason,
                         before=self._safe_subscription(sub), after=self._safe_subscription(new))
        return new

    def revoke_one(self, subscription_id: int, *, now: datetime, reason: str,
                   actor_kind: ActorKind, actor_id: int | None) -> Subscription:
        return self._retire(subscription_id, now=now, reason=reason, actor_kind=actor_kind,
                            actor_id=actor_id, status=SubscriptionStatus.REVOKED)

    def revoke_all_owned(self, profile_id: int, *, now: datetime) -> tuple[int, ...]:
        if not self.profile_active(profile_id):
            raise AccessDenied("Calendar unavailable")
        affected = tuple(s.id for s in self.list_owned(profile_id) if s.status is not SubscriptionStatus.REVOKED)
        for sid in affected:
            self.revoke_one(sid, now=now, reason="user_revoke_all",
                            actor_kind=ActorKind.PROFILE, actor_id=profile_id)
        self._log_change(ManagementAction.REVOKE_ALL, actor_kind=ActorKind.PROFILE,
                         actor_id=profile_id, object_id=profile_id, now=now,
                         after=(("affected", affected),))
        return affected

    def record_use(self, subscription_id: int, *, now: datetime) -> None:
        record = self._records[subscription_id]
        current = record.subscription.last_used_at
        at = utc_datetime(now)
        if record.subscription.status is not SubscriptionStatus.ACTIVE:
            raise AccessDenied("Calendar unavailable")
        if current is None or at > current:
            self._records[subscription_id] = StoredSubscription(
                replace(record.subscription, last_used_at=at), record.digest)
