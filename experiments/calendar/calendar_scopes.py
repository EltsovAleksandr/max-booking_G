"""Immutable subscription scope and neutral time-block DTOs (no CRM roles)."""
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
import re

from .calendar_validation import utc_datetime, validate_text
from .subscription_tokens import SubscriptionError


def identity(value: int) -> None:
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise SubscriptionError("Invalid identity")


def ids(values: frozenset[int]) -> None:
    if not isinstance(values, frozenset):
        raise SubscriptionError("Expected immutable identity set")
    for value in values:
        identity(value)


def validate_color(value: str | None) -> None:
    if value is not None and (not isinstance(value, str)
                              or not re.fullmatch(r"#[0-9A-Fa-f]{6}", value)):
        raise SubscriptionError("Invalid RGB color")


class ScopeKind(StrEnum):
    PERSONAL_BOOKINGS = "personal_bookings"
    STAFF_SELF = "staff_self"
    STAFF_SELECTED = "staff_selected"
    STAFF_GROUP = "staff_group"
    ORGANIZATION = "organization"
    DEPARTMENT = "department"
    PERSONAL_BUSY = "personal_busy"


class Authority(StrEnum):
    OWNER = "owner"
    ADMIN = "admin"


@dataclass(frozen=True, slots=True, kw_only=True)
class CalendarScope:
    kind: ScopeKind = ScopeKind.PERSONAL_BOOKINGS
    organizations: frozenset[int] = frozenset()
    staff: frozenset[int] = frozenset()
    department: int | None = None
    authority: Authority | None = None

    def __post_init__(self) -> None:
        ids(self.organizations)
        ids(self.staff)
        if not isinstance(self.kind, ScopeKind):
            raise SubscriptionError("Invalid scope")
        if self.authority is not None and not isinstance(self.authority, Authority):
            raise SubscriptionError("Invalid calendar authority")
        if self.department is not None:
            identity(self.department)
        if self.kind in (ScopeKind.PERSONAL_BOOKINGS, ScopeKind.PERSONAL_BUSY):
            valid = not (self.organizations or self.staff or self.department or self.authority)
        elif self.kind is ScopeKind.STAFF_SELF:
            valid = bool(self.organizations) and not (self.staff or self.department or self.authority)
        else:
            valid = len(self.organizations) == 1 and isinstance(self.authority, Authority)
            if self.kind is ScopeKind.STAFF_SELECTED:
                valid = valid and len(self.staff) == 1 and self.department is None
            elif self.kind is ScopeKind.STAFF_GROUP:
                valid = valid and len(self.staff) >= 2 and self.department is None
            elif self.kind is ScopeKind.DEPARTMENT:
                valid = valid and not self.staff and self.department is not None
            else:
                valid = valid and not self.staff and self.department is None
        if not valid:
            raise SubscriptionError("Invalid calendar scope shape")


class BlockKind(StrEnum):
    BREAK = "break"
    BLOCK = "block"
    LEAVE = "leave"
    EXCEPTION = "exception"
    PERSONAL_BUSY = "personal_busy"


@dataclass(frozen=True, slots=True, kw_only=True)
class TimeBlock:
    """Trusted internal block ID, never a provider's external event ID.

    Personal busy uses profile_id as subject, no organization; work blocks
    use local staff_id as subject plus organization_id. No free-text payload.
    """
    id: int
    subject_id: int
    kind: BlockKind
    starts_at: datetime
    ends_at: datetime
    created_at: datetime
    updated_at: datetime
    sequence: int = 0
    organization_id: int | None = None

    def __post_init__(self) -> None:
        identity(self.id)
        identity(self.subject_id)
        if not isinstance(self.kind, BlockKind):
            raise SubscriptionError("Invalid block kind")
        if self.kind is BlockKind.PERSONAL_BUSY:
            if self.organization_id is not None:
                raise SubscriptionError("Personal busy has no organization")
        elif self.organization_id is None:
            raise SubscriptionError("Work block requires organization")
        else:
            identity(self.organization_id)
        # Compare absolute instants even in a repeated local hour (PEP 495).
        for name in ("starts_at", "ends_at", "created_at", "updated_at"):
            object.__setattr__(self, name, utc_datetime(getattr(self, name), precise=True))
        if self.ends_at <= self.starts_at:
            raise SubscriptionError("Invalid block interval")
        if self.created_at > self.updated_at:
            raise SubscriptionError("Invalid block timestamps")
        if type(self.sequence) is not int or not 0 <= self.sequence <= 2**31 - 1:
            raise SubscriptionError("Invalid block sequence")


def resolve_color(subscription: str | None, staff: str | None,
                  organization: str | None, system: str | None = None) -> str | None:
    """System None delegates default color to the calendar client."""
    for color in (subscription, staff, organization, system):
        validate_color(color)
    return next((color.upper() for color in (subscription, staff, organization, system)
                 if color is not None), None)


@dataclass(frozen=True, slots=True, kw_only=True)
class BlockPresentation:
    """Authorized block-only projection; no external event payload."""
    block: TimeBlock
    staff_name: str | None = field(default=None, repr=False)
    staff_color: str | None = None
    organization_color: str | None = None
    shared_identity: tuple[int, int] | None = None
    describe_kind: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.block, TimeBlock) or type(self.describe_kind) is not bool:
            raise SubscriptionError("Invalid block projection")
        validate_text(self.staff_name)
        validate_color(self.staff_color)
        validate_color(self.organization_color)
        if self.shared_identity is not None:
            if (self.block.kind is not BlockKind.PERSONAL_BUSY or not isinstance(self.shared_identity, tuple)
                    or len(self.shared_identity) != 2):
                raise SubscriptionError("Invalid shared busy projection")
            identity(self.shared_identity[0])
            identity(self.shared_identity[1])
