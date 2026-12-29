"""Management contracts. No secrets, HTTP, actual notification delivery or role CRUD."""
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum


class ActorKind(StrEnum):
    PROFILE = "profile"
    PLATFORM = "platform"
    AUTHORITY = "authority"


class ManagementAction(StrEnum):
    CREATE = "create"
    CONFIGURE = "configure"
    PAUSE = "pause"
    ENABLE = "enable"
    ROTATE = "rotate"
    REVOKE = "revoke"
    REVOKE_ALL = "revoke_all"
    ACCESS_LOST = "access_lost"
    AUTHORITY_CHANGE = "authority_change"
    LIMIT = "limit"
    CONSENT_GRANT = "consent_grant"
    CONSENT_WITHDRAW = "consent_withdraw"
    ADMIN_READ = "admin_read"


SafeValue = str | int | bool | None | tuple[int, ...]
SafeValues = tuple[tuple[str, SafeValue], ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class ManagementAudit:
    id: int
    operation_id: str
    actor_kind: ActorKind
    actor_id: int | None
    object_id: int | None
    action: ManagementAction
    at: datetime
    reason: str | None = None
    result: str = "allowed"
    before: SafeValues = ()
    after: SafeValues = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class CreationNotice:
    id: str
    idempotency_key: str
    recipient_id: int
    subscription_id: int
    created_at: datetime
    action: ManagementAction = ManagementAction.CREATE


@dataclass(frozen=True, slots=True)
class MutationReceipt:
    """No bearer secrets; inputs stay internal and never enter audit/outbox."""
    signature: tuple[object, ...] = field(repr=False)
    affected: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class LimitState:
    value: int = 10
    revision: int = 1
