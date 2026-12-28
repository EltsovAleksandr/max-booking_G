"""Reproducible synthetic lifecycle examples; no real namespace or booking."""
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from .calendar_changes import CalendarContent, ChangeKind, Operation
from .calendar_lifecycle import apply_operation, render_event
from .example_data import DEMO_NAMESPACE

UTC = timezone.utc
ZONE = ZoneInfo("Europe/Moscow")
CREATED = datetime(2027, 1, 12, 11, tzinfo=UTC)
MOVED = datetime(2027, 1, 13, 10, tzinfo=UTC)
CANCELLED = datetime(2027, 1, 14, 10, tzinfo=UTC)
CONTENT = CalendarContent(
    summary="Стрижка — Студия №1",
    starts_at=datetime(2027, 1, 15, 14, tzinfo=ZONE),
    ends_at=datetime(2027, 1, 15, 15, tzinfo=ZONE),
    timezone=ZONE.key, organization="Студия №1",
    staff="Александр", service="Стрижка",
    address="Тестовый адрес", description="Учебный пример")


def example_files() -> dict[str, bytes]:
    created = apply_operation(None, Operation(
        organization_id=1, booking_id=100, operation_id="demo-create",
        source_revision=1, occurred_at=CREATED, kind=ChangeKind.CREATE,
        content=CONTENT), now=CREATED, namespace=DEMO_NAMESPACE).state
    moved = apply_operation(created, Operation(
        organization_id=1, booking_id=100, operation_id="demo-move",
        source_revision=2, occurred_at=MOVED, kind=ChangeKind.UPDATE,
        content=replace(CONTENT, starts_at=datetime(2027, 1, 16, 17, 30, tzinfo=ZONE),
                        ends_at=datetime(2027, 1, 16, 18, 30, tzinfo=ZONE))),
        now=MOVED, namespace=DEMO_NAMESPACE).state
    cancelled = apply_operation(moved, Operation(
        organization_id=1, booking_id=100, operation_id="demo-cancel",
        source_revision=3, occurred_at=CANCELLED, kind=ChangeKind.CANCEL_CLIENT),
        now=CANCELLED, namespace=DEMO_NAMESPACE).state
    return {
        name: render_event(state, now=at, namespace=DEMO_NAMESPACE, minimal=False)
        for name, state, at in (
            ("booking_created.ics", created, CREATED),
            ("booking_rescheduled.ics", moved, MOVED),
            ("booking_cancelled.ics", cancelled, CANCELLED),
        )
    }


if __name__ == "__main__":
    folder = Path(__file__).parent / "examples"
    folder.mkdir(exist_ok=True)
    for filename, raw in example_files().items():
        (folder / filename).write_bytes(raw)
