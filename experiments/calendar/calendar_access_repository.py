"""Experimental adapter: one coherent, versioned directory and booking projection.

No live authorization, I/O, persistence or real administrative endpoint.
"""
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from .calendar_management import ActorKind, LimitState, ManagementAction, MutationReceipt, SafeValues
from .calendar_access import AccessPolicy, BookingAccess, Directory, OrganizationStatus
from .calendar_changes import ChangeKind, Operation, OperationResult, Outcome
from .calendar_feed import render_feed
from .calendar_lifecycle import apply_operation
from .calendar_scopes import Authority, BlockPresentation, CalendarScope, ScopeKind, TimeBlock, BlockKind, identity
from .calendar_subscriptions import Subscription, SubscriptionSettings, SubscriptionStatus, valid_request_id
from .calendar_validation import utc_datetime
from .subscription_repository import (DisplayField, EventGrant, FeedEntry, FeedSnapshot,
                                      MemorySubscriptionRepository, SubscriptionTransaction)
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
        # Derived candidates, never permissions. All access remains checked
        # against the immutable authoritative directory under the same lock.
        self._policy_cache: AccessPolicy | None = None
        self._booking_index: tuple[dict[int, set[tuple[int,int]]], dict[int, set[tuple[int,int]]],
                                   dict[tuple[int,int], set[tuple[int,int]]]] | None = None

    @contextmanager
    def transaction(self) -> Iterator[SubscriptionTransaction]:
        # Include role and consent projections in the same nested rollback
        # boundary as subscriptions, credentials, notices and receipts.
        with super().transaction() as tx:
            audit_size = len(self._audit)
            backup = (self._directory, self._access.copy(), self._blocks, self._epoch)
            try:
                yield tx
            except BaseException:
                del self._audit[audit_size:]
                self._directory, self._access, self._blocks, self._epoch = backup
                # Discard derived state at *each* rollback, including nested
                # and outer failures. The next reader rebuilds from restored facts.
                self._booking_index = None
                self._policy_cache = None
                raise

    def _policy(self) -> AccessPolicy:
        cached = self._policy_cache
        if cached is None or cached.directory is not self._directory:
            cached = AccessPolicy(self._directory)
            self._policy_cache = cached
        return cached

    def _index_add(self, access: BookingAccess) -> None:
        if self._booking_index is None:
            return
        orgs, clients, staff = self._booking_index
        key = (access.organization_id, access.booking_id)
        orgs.setdefault(access.organization_id, set()).add(key)
        if access.client_profile_id is not None:
            clients.setdefault(access.client_profile_id, set()).add(key)
        staff.setdefault((access.organization_id, access.staff_id), set()).add(key)

    def _index_change(self, old: BookingAccess | None, access: BookingAccess) -> None:
        if self._booking_index is None:
            return
        if old is not None and old.staff_id != access.staff_id:
            staff = self._booking_index[2]
            key = (old.organization_id, old.staff_id)
            staff[key].remove((old.organization_id, old.booking_id))
            if not staff[key]:
                del staff[key]
        # Client and organization identity are immutable in publish_booking.
        self._index_add(access)

    def _candidate_keys(self, profile: int, scope: CalendarScope,
                        policy: AccessPolicy) -> Iterable[tuple[int, int]]:
        if self._booking_index is None:
            self._booking_index = ({}, {}, {})
            try:
                for access in self._access.values():
                    self._index_add(access)
            except BaseException:
                self._booking_index = None
                raise
        orgs, clients, staff = self._booking_index
        if scope.kind is ScopeKind.PERSONAL_BOOKINGS:
            return sorted(clients.get(profile, set()))
        if scope.kind is ScopeKind.PERSONAL_BUSY:
            return ()
        if scope.kind is ScopeKind.STAFF_SELF:
            return sorted(key for oid in scope.organizations for sid in policy.own_staff(profile, oid)
                          for key in staff.get((oid, sid), set()))
        oid = next(iter(scope.organizations))
        if scope.kind in (ScopeKind.STAFF_SELECTED, ScopeKind.STAFF_GROUP):
            return sorted(key for sid in scope.staff for key in staff.get((oid, sid), set()))
        return sorted(orgs.get(oid, set()))

    @property
    def epoch(self) -> int:
        with self._lock:
            return self._epoch

    @staticmethod
    def _membership_values(member: object) -> SafeValues:
        from .calendar_access import Membership
        if not isinstance(member, Membership):
            return (("present", False),)
        return (("present", True), ("active", member.active), ("owner", member.owner),
                ("schedule", member.admin.schedule), ("all_staff", member.admin.all_staff),
                ("staff", tuple(sorted(member.admin.staff))), ("departments", tuple(sorted(member.admin.departments))),
                ("admin_fields", ",".join(sorted(member.admin.fields))),
                ("staff_fields", ",".join(sorted(member.staff_fields))),
                ("phone_permission", member.phone_permission))

    def replace_directory(self, directory: Directory, *, expected_revision: int, now: datetime,
                          initiator_id: int | None = None) -> None:
        now = utc_datetime(now)
        identity(expected_revision)
        if initiator_id is not None:
            identity(initiator_id)
        with self.transaction():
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
            # New consent can only be issued via the verified master's command.
            # Remove invalid shares as part of the authority transition.
            prior_policy = self._policy()
            policy = AccessPolicy(directory)
            old_shares = self._directory.busy_shares
            shares = frozenset(key for key in old_shares if policy.share_valid(key))
            directory = replace(directory, busy_shares=shares)
            policy = AccessPolicy(directory)
            for record in tuple(self._records.values()):
                sub = record.subscription
                if sub.status is SubscriptionStatus.REVOKED:
                    continue
                scope = sub.scope
                if scope.kind is ScopeKind.PERSONAL_BOOKINGS:
                    continue
                reason = None
                if scope.organizations:
                    for oid in scope.organizations:
                        if not policy.operational(oid):
                            reason = "organization_closed"
                        elif (member := policy.member(oid, sub.profile_id)) is None:
                            reason = "membership_ended"
                        elif scope.authority is Authority.OWNER and not member.owner:
                            reason = "ownership_ended"
                        elif scope.kind is ScopeKind.STAFF_SELF and not policy.own_staff(sub.profile_id, oid):
                            reason = "staff_assignment_ended"
                        if reason is not None:
                            break
                if reason is not None:
                    self.revoke_one(sub.id, now=now, reason=reason,
                                    actor_kind=ActorKind.AUTHORITY, actor_id=initiator_id)
                    continue
                try:
                    policy.check_scope(sub.profile_id, scope)
                except AccessDenied:
                    self._retire(sub.id, now=now, reason="scope_permission_lost",
                                 actor_kind=ActorKind.AUTHORITY, actor_id=initiator_id,
                                 status=SubscriptionStatus.ACCESS_DISABLED)
            for key in sorted(prior_policy.members.keys() | policy.members.keys()):
                before = prior_policy.members.get(key)
                after = policy.members.get(key)
                if before != after:
                    self._log_change(ManagementAction.AUTHORITY_CHANGE, actor_kind=ActorKind.AUTHORITY,
                         actor_id=initiator_id, object_id=key[0], now=now, reason="directory_update",
                         before=(("profile_id", key[1]),) + self._membership_values(before),
                         after=(("profile_id", key[1]),) + self._membership_values(after))
            for oid in sorted(current.keys() | incoming.keys()):
                before_org, after_org = current.get(oid), incoming.get(oid)
                if before_org != after_org:
                    self._log_change(ManagementAction.AUTHORITY_CHANGE, actor_kind=ActorKind.AUTHORITY,
                         actor_id=initiator_id, object_id=oid, now=now, reason="organization_update",
                         before=(("status", before_org.status.value if before_org else None),),
                         after=(("status", after_org.status.value if after_org else None),))
            for key in sorted(prior_staff.keys() | next_staff.keys()):
                prior, current_staff = prior_staff.get(key), next_staff.get(key)
                if prior != current_staff:
                    self._log_change(ManagementAction.AUTHORITY_CHANGE, actor_kind=ActorKind.AUTHORITY,
                        actor_id=initiator_id, object_id=key[0], now=now, reason="staff_update",
                        before=(("staff_id", key[1]), ("active", prior.active if prior else None),
                                ("department", prior.department if prior else None)),
                        after=(("staff_id", key[1]), ("active", current_staff.active if current_staff else None),
                               ("department", current_staff.department if current_staff else None)))
            for name in ("busy_consent", "platform_admins"):
                old_values = getattr(self._directory, name)
                new_values = getattr(directory, name)
                if old_values != new_values:
                    self._log_change(ManagementAction.AUTHORITY_CHANGE, actor_kind=ActorKind.AUTHORITY,
                        actor_id=initiator_id, object_id=None, now=now, reason=name,
                        before=(("profiles", tuple(sorted(old_values))),),
                        after=(("profiles", tuple(sorted(new_values))),))
            for key in sorted(old_shares - shares):
                self._log_change(ManagementAction.CONSENT_WITHDRAW, actor_kind=ActorKind.AUTHORITY,
                    actor_id=initiator_id, object_id=key[0], now=now, reason="scope_permission_lost",
                    before=(("staff_id", key[1]), ("enabled", True)), after=(("enabled", False),))
            self._log_change(ManagementAction.AUTHORITY_CHANGE, actor_kind=ActorKind.AUTHORITY,
                actor_id=initiator_id, object_id=None, now=now, reason="directory_update",
                before=(("revision", expected_revision),), after=(("revision", directory.revision),))
            self._directory = directory
            self._epoch += 1

    def _valid_access(self, access: BookingAccess) -> None:
        policy = self._policy()
        if (access.organization_id not in policy.orgs
                or (access.organization_id, access.staff_id) not in policy.staff):
            raise SubscriptionError("Booking resource outside organization")

    def publish_booking(self, operation: Operation, access: BookingAccess, *,
                        now: datetime, namespace: UUID) -> OperationResult:
        """Publish the state and its exact-version access facts atomically."""
        with self.transaction():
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
            if operation.kind is ChangeKind.CREATE and self._policy().orgs[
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
            if old is not None and old.staff_id != access.staff_id:
                self._log_change(ManagementAction.AUTHORITY_CHANGE, actor_kind=ActorKind.AUTHORITY,
                    actor_id=None, object_id=access.booking_id, now=now, reason="staff_reassigned",
                    before=(("organization_id", access.organization_id), ("staff_id", old.staff_id)),
                    after=(("organization_id", access.organization_id), ("staff_id", access.staff_id)))
            self._states[key] = result.state
            self._access[key] = access
            self._index_change(old, access)
            self._epoch += 1
            return result

    def replace_booking_access(self, access: BookingAccess, *, expected_epoch: int, now: datetime) -> None:
        """Trusted per-event consent/field change, CAS; never a bearer operation."""
        now = utc_datetime(now)
        if type(expected_epoch) is not int or expected_epoch < 0:
            raise SubscriptionError("Invalid access revision")
        with self.transaction():
            key = (access.organization_id, access.booking_id)
            old = self._access.get(key)
            state = self._states.get(key)
            if (self._epoch != expected_epoch or old is None or state is None
                    or access.source_revision != state.source_revision
                    or (old.client_profile_id, old.staff_id) !=
                       (access.client_profile_id, access.staff_id)):
                raise RevisionConflict("Booking permission conflict")
            self._valid_access(access)
            self._log_change(ManagementAction.AUTHORITY_CHANGE, actor_kind=ActorKind.AUTHORITY,
                actor_id=None, object_id=access.booking_id, now=now, reason="booking_fields",
                before=(("organization_id", access.organization_id),
                        ("fields", ",".join(sorted(old.approved.fields))),
                        ("phone_permission", old.approved.phone_permission)),
                after=(("organization_id", access.organization_id),
                       ("fields", ",".join(sorted(access.approved.fields))),
                       ("phone_permission", access.approved.phone_permission)))
            self._access[key] = access
            self._epoch += 1

    def replace_blocks(self, blocks: tuple[TimeBlock, ...], *, expected_epoch: int) -> None:
        if type(expected_epoch) is not int or expected_epoch < 0:
            raise SubscriptionError("Invalid blocks revision")
        with self._lock:
            if self._epoch != expected_epoch:
                raise RevisionConflict("Time blocks revision conflict")
            if not isinstance(blocks, tuple) or any(not isinstance(b, TimeBlock) for b in blocks):
                raise SubscriptionError("Invalid time blocks")
            policy = self._policy()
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
        with self.transaction():
            super().delete_profile(profile_id, now=now)
            shares = frozenset(key for key in self._directory.busy_shares
                               if self._policy().staff[key].profile_id != profile_id)
            self._directory = replace(self._directory, busy_shares=shares,
                                      busy_consent=self._directory.busy_consent - {profile_id})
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
        self._policy().check_scope(profile_id, scope)

    def insert(self, sub: Subscription, digest: bytes, request_id: str) -> None:
        self.validate_scope(sub.profile_id, sub.scope)
        self._policy().check_scope(sub.profile_id, sub.scope, require_all=True)
        super().insert(sub, digest, request_id)

    def feed_snapshot(self, sub: Subscription) -> FeedSnapshot:
        self.validate_scope(sub.profile_id, sub.scope)
        policy = self._policy()
        entries: list[FeedEntry] = []
        for key in self._candidate_keys(sub.profile_id, sub.scope, policy):
            state = self._states[key]
            access = self._access.get(key)
            if access is not None:
                grant = policy.booking_grant(sub.profile_id, sub.scope, state, access)
                if grant is not None:
                    entries.append(FeedEntry(state, grant, busy_only=(
                        sub.scope.kind is not ScopeKind.PERSONAL_BOOKINGS and not grant.fields),
                        staff_color=policy.staff[(key[0], access.staff_id)].color if DisplayField.STAFF in grant.fields else None,
                        organization_color=policy.orgs[key[0]].color if DisplayField.ORGANIZATION in grant.fields else None))
        blocks = tuple(view for b in self._blocks
                       for view in policy.block_presentations(sub.profile_id, sub.scope, b))
        return FeedSnapshot(tuple(entries), blocks, self._epoch)

    def _administrative_snapshot(self, context: AdministrativeContext,
                                 scope: CalendarScope) -> FeedSnapshot:
        policy = self._policy()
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
        for key in self._candidate_keys(context.profile_id, scope, policy):
            state = self._states[key]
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
            with self.transaction():
                if self._administrative_snapshot(context, scope) != snapshot:
                    raise AccessDenied("Calendar unavailable")
                self._audit.append(AuditEntry(context=context, scope=scope, at=now,
                    operation="read", result="allowed"))
                self._audit_admin_read(context, scope, now, "allowed")
                result = "allowed"
                return body
        except AccessDenied:
            result = "denied"
            raise
        finally:
            if result != "allowed":
                with self.transaction():
                    self._audit.append(AuditEntry(context=context, scope=scope, at=now,
                        operation="read", result=result))
                    self._audit_admin_read(context, scope, now, result)

    def audit_entries(self) -> tuple[AuditEntry, ...]:
        """Trusted audit sink inspection, not a public profile API."""
        with self._lock:
            return tuple(self._audit)

    def _audit_admin_read(self, context: AdministrativeContext, scope: CalendarScope,
                          now: datetime, result: str) -> None:
        self._log_change(ManagementAction.ADMIN_READ, actor_kind=ActorKind.PLATFORM,
            actor_id=context.profile_id, object_id=next(iter(scope.organizations), None),
            now=now, operation_id=str(context.operation_id),
            reason=context.reason.value if context.reason is not None else None,
            result=result, after=(("scope", scope.kind.value),
                                  ("staff", tuple(sorted(scope.staff))), ("department", scope.department)))

    def set_limit(self, context: AdministrativeContext, value: int, *,
                  expected_revision: int, now: datetime) -> LimitState:
        if type(value) is not int or not 0 <= value <= 2**63 - 1:
            raise SubscriptionError("Invalid global limit")
        identity(expected_revision)
        now = utc_datetime(now)
        signature: tuple[object, ...] = ("limit", value, expected_revision, context.reason)
        key = str(context.operation_id)
        with self.transaction():
            if (not self.profile_active(context.profile_id)
                    or context.profile_id not in self._directory.platform_admins):
                raise AccessDenied("Calendar unavailable")
            if context.reason is None:
                raise SubscriptionError("Administrative change requires reason")
            if self.creation(context.profile_id, key) is not None:
                raise RevisionConflict("Operation ID already used")
            prior = self.mutation(context.profile_id, key)
            if prior is not None:
                if prior.signature != signature:
                    raise RevisionConflict("Operation payload conflict")
                return self._limit
            old = self._limit
            if old.revision != expected_revision:
                raise RevisionConflict("Limit revision conflict")
            if value != old.value:
                identity(old.revision + 1)
                self._limit = LimitState(value, old.revision + 1)
                self._log_change(ManagementAction.LIMIT, actor_kind=ActorKind.PLATFORM,
                    actor_id=context.profile_id, object_id=None, now=now, reason=context.reason.value,
                    operation_id=key, before=(("limit", old.value), ("revision", old.revision)),
                    after=(("limit", value), ("revision", self._limit.revision)))
            self.record_mutation(context.profile_id, key, MutationReceipt(signature, ()))
            return self._limit

    def change_busy_share(self, profile_id: int, organization_id: int, staff_id: int, *,
                          enabled: bool, expected_epoch: int, request_id: str, now: datetime) -> None:
        for value in (profile_id, organization_id, staff_id):
            identity(value)
        if type(expected_epoch) is not int or expected_epoch < 0:
            raise SubscriptionError("Invalid consent revision")
        if type(enabled) is not bool:
            raise SubscriptionError("Invalid consent")
        valid_request_id(request_id)
        now = utc_datetime(now)
        key = (organization_id, staff_id)
        signature: tuple[object, ...] = ("busy_share", key, enabled, expected_epoch)
        with self.transaction():
            policy = self._policy()
            staff = policy.staff.get(key)
            if (not self.profile_active(profile_id) or staff is None or staff.profile_id != profile_id
                    or (enabled and not policy.share_valid(key))):
                raise AccessDenied("Calendar unavailable")
            if self.creation(profile_id, request_id) is not None:
                raise RevisionConflict("Operation ID already used")
            prior = self.mutation(profile_id, request_id)
            if prior is not None:
                if prior.signature != signature:
                    raise RevisionConflict("Operation payload conflict")
                return
            if self._epoch != expected_epoch:
                raise RevisionConflict("Consent revision conflict")
            shares = self._directory.busy_shares
            if enabled != (key in shares):
                candidate = replace(self._directory, busy_shares=shares | {key} if enabled else shares - {key})
                self._log_change(ManagementAction.CONSENT_GRANT if enabled else ManagementAction.CONSENT_WITHDRAW,
                    actor_kind=ActorKind.PROFILE, actor_id=profile_id, object_id=organization_id, now=now,
                    before=(("staff_id", staff_id), ("enabled", not enabled)),
                    after=(("staff_id", staff_id), ("enabled", enabled)))
                self.record_mutation(profile_id, request_id, MutationReceipt(signature, ()))
                self._directory = candidate
                self._epoch += 1
            else:
                self.record_mutation(profile_id, request_id, MutationReceipt(signature, ()))
