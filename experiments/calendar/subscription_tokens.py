"""Opaque bearer secrets. Do not log input URLs, even on parse failure."""
from base64 import urlsafe_b64encode, urlsafe_b64decode
from collections.abc import Callable
from dataclasses import dataclass, field
from hashlib import sha256
import re
import secrets

from .calendar_validation import validate_url


class SubscriptionError(ValueError):
    """Public errors contain only constant messages."""


class AccessDenied(SubscriptionError):
    """Unknown, unauthorized, disabled or revoked."""


class RevisionConflict(SubscriptionError):
    """Retry against the current version; no mutation performed."""


@dataclass(frozen=True, slots=True)
class SecretLink:
    token: str = field(repr=False)
    url: str = field(repr=False)


def token_digest(token: str) -> bytes:
    if type(token) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        raise AccessDenied("Calendar unavailable")
    raw = urlsafe_b64decode(token + "=")
    if len(raw) != 32 or urlsafe_b64encode(raw).decode().rstrip("=") != token:
        raise AccessDenied("Calendar unavailable")
    return sha256(b"timepolis-calendar-subscription-v1\0" + raw).digest()


def new_token(random_bytes: Callable[[int], bytes] = secrets.token_bytes) -> str:
    raw = random_bytes(32)
    if type(raw) is not bytes or len(raw) != 32:
        raise SubscriptionError("Invalid entropy source")
    return urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def secret_link(base_url: str, token: str) -> SecretLink:
    # A trusted deployment supplies a public HTTPS route, never user input.
    validate_url(base_url)
    if base_url is None:
        raise SubscriptionError("HTTPS route required")
    token_digest(token)
    return SecretLink(token, base_url.rstrip("/") + "/" + token + ".ics")
