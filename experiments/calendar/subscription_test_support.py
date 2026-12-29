"""Synthetic fixtures only; no deployed secret or real client."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from uuid import UUID

from .calendar_changes import CalendarContent, ChangeKind, Operation, OperationResult
from .calendar_feed import CalendarFeed
from .calendar_subscriptions import Detail, SubscriptionManager, SubscriptionSettings
from .subscription_repository import DisplayField, EventGrant, MemorySubscriptionRepository

NOW = datetime(2027, 1, 10, 10, tzinfo=timezone.utc)
NAMESPACE = UUID("00000000-0000-4000-8000-000000000001")
BASE_URL = "https://calendar.example.org/subscriptions"
SETTINGS = SubscriptionSettings(timezone="UTC", past_days=30, future_days=30, show_reminders=False)
FULL = replace(SETTINGS, detail=Detail.SELECTED, show_organization=True,
               show_service=True, show_staff=True, show_address=True,
               show_description=True, show_price=True, show_reminders=True, show_phone=True)
GRANT = EventGrant(fields=frozenset(DisplayField), is_master=True, phone_permission=True,
                   price_kopecks=123456, phone="TEST-PHONE")
CONTENT = CalendarContent(summary="PRIVATE-SUMMARY", starts_at=NOW+timedelta(days=3),
                          ends_at=NOW+timedelta(days=3, hours=1), timezone="Europe/Moscow",
                          organization="Организация Тест", staff="Мастер Тест",
                          service="Услуга 🐈", address="Тестовый адрес",
                          description="Строка, перенос; \\ и emoji 🐈\n" + "Ж"*80,
                          url="https://example.org/PRIVATE-PATH")


class Clock:
    def __init__(self, now: datetime = NOW) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


class Entropy:
    """Deterministic fake entropy for tests only."""
    def __init__(self) -> None:
        self.counter = 0

    def __call__(self, n: int) -> bytes:
        self.counter += 1
        return self.counter.to_bytes(n, "big")


def fixture() -> tuple[MemorySubscriptionRepository, Clock, SubscriptionManager, CalendarFeed]:
    repo = MemorySubscriptionRepository()
    repo.add_profile(1)
    repo.add_profile(2)
    clock = Clock()
    manager = SubscriptionManager(repo, clock=clock, base_url=BASE_URL,
                                  random_bytes=Entropy())
    feed = CalendarFeed(repo, clock=clock, namespace=NAMESPACE)
    return repo, clock, manager, feed


def booking(repo: MemorySubscriptionRepository, *, booking_id: int = 1,
            org: int = 1, profile: int = 1, content: CalendarContent = CONTENT,
            grant: EventGrant = GRANT, now: datetime = NOW) -> OperationResult:
    op = Operation(organization_id=org, booking_id=booking_id,
                   operation_id="create", source_revision=1, occurred_at=now,
                   kind=ChangeKind.CREATE, content=content)
    result = repo.apply_booking(op, now=now, namespace=NAMESPACE)
    repo.grant(profile, org, booking_id, grant)
    return result


def change(repo: MemorySubscriptionRepository, *, revision: int = 2,
           kind: ChangeKind = ChangeKind.UPDATE, content: CalendarContent | None = None,
           now: datetime = NOW, booking_id: int = 1, org: int = 1) -> OperationResult:
    op = Operation(organization_id=org, booking_id=booking_id,
                   operation_id=f"op-{revision}", source_revision=revision,
                   occurred_at=now, kind=kind, content=content)
    return repo.apply_booking(op, now=now, namespace=NAMESPACE)
