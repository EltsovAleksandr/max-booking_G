"""Immutable models and authorized subscription management, not HTTP auth."""
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
import re
import secrets
from typing import TYPE_CHECKING

from .calendar_management import ActorKind, ManagementAction, MutationReceipt
from .calendar_scopes import CalendarScope, validate_color
from .calendar_validation import utc_datetime, validate_text, validate_url, zone
from .subscription_tokens import (AccessDenied, RevisionConflict, SecretLink,
                                  SubscriptionError, new_token, secret_link, token_digest)

if TYPE_CHECKING:
    from .subscription_repository import SubscriptionRepository, SubscriptionTransaction


class SubscriptionStatus(StrEnum):
    ACTIVE = "active"
    DISABLED = "disabled"
    ACCESS_DISABLED = "access_disabled"
    REVOKED = "revoked"


class Detail(StrEnum):
    MINIMAL = "minimal"
    SELECTED = "selected"


@dataclass(frozen=True, slots=True, kw_only=True)
class SubscriptionSettings:
    timezone: str
    past_days: int = 90
    future_days: int = 365
    detail: Detail = Detail.MINIMAL
    show_organization: bool = False
    show_service: bool = False
    show_staff: bool = False
    show_address: bool = False
    show_description: bool = False
    show_price: bool = False
    show_reminders: bool = True
    show_phone: bool = False
    color: str | None = None
    reminder_minutes: tuple[int, ...] = (1440, 120)

    def __post_init__(self) -> None:
        zone(self.timezone)
        validate_color(self.color)
        intervals = self.reminder_minutes
        if (not isinstance(intervals, tuple) or len(intervals) > 3
                or any(type(n) is not int or not 15 <= n <= 10080 for n in intervals)
                or len(set(intervals)) != len(intervals)):
            raise SubscriptionError("Invalid calendar reminders")
        for n in (self.past_days, self.future_days):
            if type(n) is not int or not 0 <= n <= 3652058:
                raise SubscriptionError("Invalid calendar window")
        if not isinstance(self.detail, Detail):
            raise SubscriptionError("Invalid detail mode")
        if any(type(getattr(self, name)) is not bool for name in (
                "show_organization", "show_service", "show_staff", "show_address",
                "show_description", "show_price", "show_reminders", "show_phone")):
            raise SubscriptionError("Expected boolean visibility setting")

def default_scoped_settings(timezone: str) -> SubscriptionSettings:
    """Approved CHANGE-040 window and reminder defaults, no wider field grant."""
    return SubscriptionSettings(timezone=timezone, past_days=90, future_days=365,
                                show_reminders=True, reminder_minutes=(1440, 120))


@dataclass(frozen=True, slots=True, kw_only=True)
class Subscription:
    id: int
    profile_id: int
    name: str = field(repr=False)
    settings: SubscriptionSettings
    status: SubscriptionStatus
    revision: int
    created_at: datetime
    updated_at: datetime
    scope: CalendarScope = CalendarScope()
    last_used_at: datetime | None = field(default=None, compare=False)
    disabled_reason: str | None = None


@dataclass(frozen=True, slots=True)
class IssuedSubscription:
    subscription: Subscription
    link: SecretLink | None = field(default=None, repr=False)


def positive_id(value: int) -> None:
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise SubscriptionError("Invalid identity")


def valid_name(name: str) -> None:
    validate_text(name, required=True)
    if len(name) > 200 or any(c in name for c in "\r\n\t"):
        raise SubscriptionError("Invalid subscription name")


def valid_request_id(request_id: str) -> None:
    if type(request_id) is not str or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", request_id):
        raise SubscriptionError("Invalid operation identity")


class SubscriptionManager:
    """profile_id must come from an already authenticated server principal."""

    def __init__(self, repository: "SubscriptionRepository", *,
                 clock: Callable[[], datetime], base_url: str,
                 random_bytes: Callable[[int], bytes] = secrets.token_bytes) -> None:
        validate_url(base_url)
        if base_url is None:
            raise SubscriptionError("HTTPS route required")
        self._repo = repository
        self._clock = clock
        self._base_url = base_url
        self._random = random_bytes

    def _now(self) -> datetime:
        return utc_datetime(self._clock())

    @staticmethod
    def _authorize(tx: "SubscriptionTransaction", profile_id: int) -> None:
        positive_id(profile_id)
        if not tx.profile_active(profile_id):
            raise AccessDenied("Calendar unavailable")

    def _owned(self, tx: "SubscriptionTransaction", profile_id: int,
               subscription_id: int) -> Subscription:
        self._authorize(tx, profile_id)
        positive_id(subscription_id)
        record = tx.get(subscription_id)
        if record is None or record.subscription.profile_id != profile_id:
            raise AccessDenied("Calendar unavailable")
        return record.subscription

    @staticmethod
    def _expect(sub: Subscription, expected_revision: int) -> None:
        positive_id(expected_revision)
        if sub.revision != expected_revision:
            raise RevisionConflict("Subscription revision conflict")

    def _updated(self, sub: Subscription, *, name: str | None = None,
                 settings: SubscriptionSettings | None = None,
                 status: SubscriptionStatus | None = None) -> Subscription:
        now = self._now()
        if now < sub.updated_at:
            raise SubscriptionError("Clock precedes last change")
        if sub.revision == 2**63 - 1:
            raise SubscriptionError("Subscription revision exhausted")
        return replace(sub, revision=sub.revision + 1, updated_at=now,
                       name=sub.name if name is None else name,
                       settings=sub.settings if settings is None else settings,
                       status=sub.status if status is None else status,
                       disabled_reason=sub.disabled_reason if status is None else
                           ("user_pause" if status is SubscriptionStatus.DISABLED else
                            "user_revoke" if status is SubscriptionStatus.REVOKED else None))

    def _issue(self, tx: "SubscriptionTransaction") -> tuple[SecretLink, bytes]:
        for _ in range(16):
            token = new_token(self._random)
            digest = token_digest(token)
            if not tx.digest_used(digest):
                return secret_link(self._base_url, token), digest
        raise SubscriptionError("Unable to allocate unique link")

    @staticmethod
    def _replay(tx: "SubscriptionTransaction", profile_id: int, request_id: str | None,
                signature: tuple[object, ...]) -> MutationReceipt | None:
        if request_id is None:
            return None
        valid_request_id(request_id)
        if tx.creation(profile_id, request_id) is not None:
            raise RevisionConflict("Operation ID already used")
        prior = tx.mutation(profile_id, request_id)
        if prior is not None and prior.signature != signature:
            raise RevisionConflict("Operation payload conflict")
        return prior

    @staticmethod
    def _receipt(tx: "SubscriptionTransaction", profile_id: int, request_id: str | None,
                 signature: tuple[object, ...], affected: tuple[int, ...]) -> None:
        if request_id is not None:
            tx.record_mutation(profile_id, request_id, MutationReceipt(signature, affected))

    def create(self, profile_id: int, *, name: str, settings: SubscriptionSettings | None = None,
               request_id: str, scope: CalendarScope = CalendarScope(),
               timezone: str = "UTC") -> IssuedSubscription:
        valid_name(name)
        valid_request_id(request_id)
        if settings is None:
            settings = default_scoped_settings(timezone)
        if not isinstance(settings, SubscriptionSettings):
            raise SubscriptionError("Expected subscription settings")
        if not isinstance(scope, CalendarScope):
            raise SubscriptionError("Expected calendar scope")
        # Request ID is scoped to authenticated profile; receipt persists without token.
        with self._repo.transaction() as tx:
            self._authorize(tx, profile_id)
            if tx.mutation(profile_id, request_id) is not None:
                raise RevisionConflict("Operation ID already used")
            prior = tx.creation(profile_id, request_id)
            if prior is not None:
                if (prior.name, prior.settings, prior.scope) != (name, settings, scope):
                    raise RevisionConflict("Creation operation conflict")
                return IssuedSubscription(self._owned(tx, profile_id, prior.subscription_id))
            tx.validate_scope(profile_id, scope)
            now = self._now()
            link, digest = self._issue(tx)
            sub = Subscription(id=tx.next_id(), profile_id=profile_id, name=name,
                               settings=settings, status=SubscriptionStatus.ACTIVE,
                               revision=1, created_at=now, updated_at=now, scope=scope)
            tx.insert(sub, digest, request_id)
            return IssuedSubscription(sub, link)

    def list(self, profile_id: int) -> tuple[Subscription, ...]:
        with self._repo.read_transaction() as tx:
            positive_id(profile_id)
            if not tx.profile_active(profile_id):
                raise AccessDenied("Calendar unavailable")
            return tx.list_owned(profile_id)

    def configure(self, profile_id: int, subscription_id: int, *, expected_revision: int,
                  name: str | None = None,
                  settings: SubscriptionSettings | None = None,
                  request_id: str | None = None) -> Subscription:
        if name is not None:
            valid_name(name)
        if settings is not None and not isinstance(settings, SubscriptionSettings):
            raise SubscriptionError("Expected subscription settings")
        with self._repo.transaction() as tx:
            sub = self._owned(tx, profile_id, subscription_id)
            signature = ("configure", subscription_id, expected_revision, name, settings)
            if self._replay(tx, profile_id, request_id, signature) is not None:
                return sub
            self._expect(sub, expected_revision)
            if sub.status is SubscriptionStatus.REVOKED:
                raise AccessDenied("Calendar unavailable")
            label = sub.name if name is None else name
            options = sub.settings if settings is None else settings
            if (label, options) == (sub.name, sub.settings):
                new = sub
            else:
                new = self._updated(sub, name=label, settings=options)
                tx.save(new, action=ManagementAction.CONFIGURE)
            self._receipt(tx, profile_id, request_id, signature, (sub.id,))
            return new

    def set_status(self, profile_id: int, subscription_id: int, *,
                   expected_revision: int, status: SubscriptionStatus,
                   request_id: str | None = None) -> Subscription:
        if not isinstance(status, SubscriptionStatus) or status is SubscriptionStatus.ACCESS_DISABLED:
            raise SubscriptionError("Invalid subscription status")
        with self._repo.transaction() as tx:
            sub = self._owned(tx, profile_id, subscription_id)
            signature = ("status", subscription_id, expected_revision, status)
            if self._replay(tx, profile_id, request_id, signature) is not None:
                return sub
            self._expect(sub, expected_revision)
            if sub.status is status:
                new = sub
            elif sub.status is SubscriptionStatus.REVOKED:
                raise AccessDenied("Calendar unavailable")
            elif status is SubscriptionStatus.REVOKED:
                new = tx.revoke_one(sub.id, now=self._now(), reason="user_revoke",
                                    actor_kind=ActorKind.PROFILE, actor_id=profile_id)
            elif sub.status is SubscriptionStatus.ACCESS_DISABLED:
                # A disabled-for-authority token is permanently dead. A new
                # token can be issued explicitly via rotate after revalidation.
                raise AccessDenied("Calendar unavailable")
            else:
                if status is SubscriptionStatus.ACTIVE:
                    tx.validate_scope(profile_id, sub.scope)
                new = self._updated(sub, status=status)
                tx.save(new, action=ManagementAction.ENABLE if status is SubscriptionStatus.ACTIVE
                        else ManagementAction.PAUSE)
            self._receipt(tx, profile_id, request_id, signature, (sub.id,))
            return new

    def rotate(self, profile_id: int, subscription_id: int, *,
               expected_revision: int, request_id: str | None = None) -> IssuedSubscription:
        with self._repo.transaction() as tx:
            sub = self._owned(tx, profile_id, subscription_id)
            signature = ("rotate", subscription_id, expected_revision)
            if self._replay(tx, profile_id, request_id, signature) is not None:
                return IssuedSubscription(sub)
            self._expect(sub, expected_revision)
            if sub.status is SubscriptionStatus.REVOKED:
                raise AccessDenied("Calendar unavailable")
            tx.validate_scope(profile_id, sub.scope)
            new = self._updated(sub, status=SubscriptionStatus.ACTIVE
                                if sub.status is SubscriptionStatus.ACCESS_DISABLED else None)
            link, digest = self._issue(tx)
            tx.save(new, replacement_digest=digest, action=ManagementAction.ROTATE)
            self._receipt(tx, profile_id, request_id, signature, (sub.id,))
            return IssuedSubscription(new, link)

    def revoke_all(self, profile_id: int, *, request_id: str) -> tuple[int, ...]:
        """One transaction; repeat never revokes subscriptions created afterwards."""
        valid_request_id(request_id)
        signature: tuple[object, ...] = ("revoke_all",)
        with self._repo.transaction() as tx:
            self._authorize(tx, profile_id)
            prior = self._replay(tx, profile_id, request_id, signature)
            if prior is not None:
                return prior.affected
            affected = tx.revoke_all_owned(profile_id, now=self._now())
            self._receipt(tx, profile_id, request_id, signature, affected)
            return affected
