"""Private, explicitly enabled API factory. No default mount or database setup.

Identity is supplied by a trusted server adapter; IDs/roles from request
bodies are never used as the current actor. No real provider is implemented.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, Query, Request, Path as ApiPath
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    field_validator,
)
from sqlalchemy.exc import SQLAlchemyError
from .service import BookingCore, CoreError

Positive = Annotated[StrictInt, Field(gt=0, lt=2**63)]
Version = Annotated[StrictInt, Field(ge=0)]
Page = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[str | None, Query(max_length=512)]
View = Literal["upcoming", "history"]
ID = Annotated[str, Field(min_length=1, max_length=128)]
ResourceID = Annotated[int, ApiPath(gt=0, lt=2**63)]
QueryID = Annotated[int, Query(gt=0, lt=2**63)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OrganizationIn(Input):
    name: str
    timezone: str


class StaffIn(Input):
    name: str
    # Opaque proof interpreted only by an injected trusted test adapter, not
    # an arbitrary profile ID; real linking/recovery remains unimplemented.
    accepted_link: str | None = None


class ServiceIn(Input):
    name: str
    duration_minutes: Annotated[StrictInt, Field(gt=0, lt=2**31)]
    price_kopecks: Annotated[StrictInt, Field(ge=0, lt=2**63)]


class ServiceEdit(ServiceIn):
    is_active: StrictBool


class StaffEdit(Input):
    name: str
    is_active: StrictBool


class ActiveIn(Input):
    is_active: StrictBool


class TimezoneIn(Input):
    timezone: str


class AssignmentIn(Input):
    service_id: Positive
    is_active: StrictBool = True


class GrantStaffIn(Input):
    profile_id: Positive


class RevokeStaffIn(GrantStaffIn):
    member_id: Positive


class WeeklyItem(Input):
    weekday: Annotated[StrictInt, Field(ge=1, le=7)]
    start_minute: Annotated[StrictInt, Field(ge=0, lt=1440)]
    end_minute: Annotated[StrictInt, Field(gt=0, le=1440)]


class WeeklyIn(Input):
    version: Version
    intervals: list[WeeklyItem]


class ExceptionItem(Input):
    kind: Literal["closed", "replace", "block"]
    start_minute: StrictInt | None = None
    end_minute: StrictInt | None = None


class ExceptionIn(Input):
    version: Version
    changes: list[ExceptionItem]


class TimestampInput(Input):
    @field_validator("starts_at", mode="before", check_fields=False)
    @classmethod
    def iso_timestamp(cls, value):
        if not isinstance(value, str):
            raise ValueError("ISO timestamp required")
        return value


class BookingIn(TimestampInput):
    staff_id: Positive
    service_id: Positive
    starts_at: AwareDatetime
    client_name: str
    client_phone: str | None = None
    operation_id: ID
    offer_token: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class CancelIn(Input):
    version: Positive
    operation_id: ID


class MoveIn(CancelIn, TimestampInput):
    starts_at: AwareDatetime


def create_app(
    core: BookingCore,
    authenticate: Callable[[str], int | None],
    clock: Callable[[], datetime],
    *,
    enabled: bool = False,
    accepted_staff_link: Callable[[int, int, str], int | None] | None = None,
) -> FastAPI:
    app = FastAPI(
        title="TIMEPOLIS booking core — private experiment",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    if not enabled:
        return app

    @app.middleware("http")
    async def privacy(request: Request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.exception_handler(CoreError)
    async def domain_error(request: Request, exc: CoreError):
        return JSONResponse(
            status_code=exc.status,
            content={
                "error": exc.code,
                **({"offer": exc.offer} if exc.offer is not None else {}),
            },
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        # Never echo contact data, proof or credentials through framework errors.
        return JSONResponse(status_code=422, content={"error": "invalid_input"})

    @app.exception_handler(SQLAlchemyError)
    async def storage_error(request: Request, exc: SQLAlchemyError):
        return JSONResponse(status_code=503, content={"error": "storage_unavailable"})

    def actor(authorization: Annotated[str | None, Header()] = None) -> int:
        if not authorization or not authorization.startswith("Bearer "):
            raise CoreError(401, "unauthenticated")
        principal = authenticate(authorization[7:])
        if type(principal) is not int or principal <= 0:
            raise CoreError(401, "unauthenticated")
        return principal

    # Postponed annotations cannot resolve a local type alias in FastAPI, so
    # dependencies are declared with Depends defaults on individual endpoints.
    @app.get("/api/v2/organizations")
    def organizations(
        cursor: Cursor = None, limit: Page = 50, user: int = Depends(actor)
    ):
        return core.organizations_page(user, cursor, limit)

    @app.post("/api/v2/organizations", status_code=201)
    def create_organization(body: OrganizationIn, user: int = Depends(actor)):
        return {"id": core.create_organization(user, body.name, body.timezone, clock())}

    @app.get("/api/v2/organizations/{org}")
    def organization_info(org: ResourceID, user: int = Depends(actor)):
        return core.organization_info(user, org)

    @app.patch("/api/v2/organizations/{org}/activity")
    def org_activity(org: ResourceID, body: ActiveIn, user: int = Depends(actor)):
        core.set_organization_active(user, org, body.is_active, clock())
        return {"ok": True}

    @app.patch("/api/v2/organizations/{org}/timezone")
    def org_timezone(org: ResourceID, body: TimezoneIn, user: int = Depends(actor)):
        core.change_timezone(user, org, body.timezone, clock())
        return {"ok": True}

    @app.get("/api/v2/organizations/{org}/catalog")
    def catalog(org: ResourceID, user: int = Depends(actor)):
        return core.catalog(user, org)

    @app.post("/api/v2/organizations/{org}/staff", status_code=201)
    def staff(org: ResourceID, body: StaffIn, user: int = Depends(actor)):
        principal = None
        if body.accepted_link is not None:
            if accepted_staff_link is None:
                raise CoreError(422, "staff_link_unavailable")
            principal = accepted_staff_link(user, org, body.accepted_link)
            if type(principal) is not int or principal <= 0:
                raise CoreError(403, "invalid_staff_link")
        return {"id": core.create_staff(user, org, body.name, clock(), principal)}

    @app.get("/api/v2/organizations/{org}/staff/{staff_id}/access")
    def staff_access(org: ResourceID, staff_id: ResourceID, user: int = Depends(actor)):
        return core.staff_access(user, org, staff_id)

    @app.post(
        "/api/v2/organizations/{org}/staff/{staff_id}/grant-own-schedule",
        status_code=201,
    )
    def grant_own(
        org: ResourceID,
        staff_id: ResourceID,
        body: GrantStaffIn,
        user: int = Depends(actor),
    ):
        return {
            "id": core.grant_own_schedule(
                user, org, staff_id, clock(), expected_profile_id=body.profile_id
            )
        }

    @app.post("/api/v2/organizations/{org}/staff/{staff_id}/revoke-access")
    def revoke(
        org: ResourceID,
        staff_id: ResourceID,
        body: RevokeStaffIn,
        user: int = Depends(actor),
    ):
        core.revoke_access(
            user, org, staff_id, body.profile_id, body.member_id, clock()
        )
        return {"ok": True}

    @app.post("/api/v2/organizations/{org}/services", status_code=201)
    def service(org: ResourceID, body: ServiceIn, user: int = Depends(actor)):
        return {
            "id": core.create_service(
                user, org, body.name, body.duration_minutes, body.price_kopecks, clock()
            )
        }

    @app.put("/api/v2/organizations/{org}/services/{service_id}")
    def service_edit(
        org: ResourceID,
        service_id: ResourceID,
        body: ServiceEdit,
        user: int = Depends(actor),
    ):
        core.edit_service(
            user,
            org,
            service_id,
            body.name,
            body.duration_minutes,
            body.price_kopecks,
            body.is_active,
            clock(),
        )
        return {"ok": True}

    @app.put("/api/v2/organizations/{org}/staff/{staff_id}")
    def staff_edit(
        org: ResourceID,
        staff_id: ResourceID,
        body: StaffEdit,
        user: int = Depends(actor),
    ):
        core.edit_staff(user, org, staff_id, body.name, body.is_active, clock())
        return {"ok": True}

    @app.put("/api/v2/organizations/{org}/staff/{staff_id}/services")
    def assignment(
        org: ResourceID,
        staff_id: ResourceID,
        body: AssignmentIn,
        user: int = Depends(actor),
    ):
        core.assign(
            user, org, staff_id, body.service_id, clock(), is_active=body.is_active
        )
        return {"ok": True}

    @app.get("/api/v2/organizations/{org}/staff/{staff_id}/schedule")
    def schedule(org: ResourceID, staff_id: ResourceID, user: int = Depends(actor)):
        return core.get_schedule(user, org, staff_id)

    @app.put("/api/v2/organizations/{org}/staff/{staff_id}/schedule")
    def weekly(
        org: ResourceID,
        staff_id: ResourceID,
        body: WeeklyIn,
        user: int = Depends(actor),
    ):
        core.set_weekly(
            user,
            org,
            staff_id,
            [(x.weekday, x.start_minute, x.end_minute) for x in body.intervals],
            clock(),
            expected_version=body.version,
        )
        return {"ok": True}

    @app.get("/api/v2/organizations/{org}/staff/{staff_id}/exceptions/{day}")
    def exception_list(
        org: ResourceID, staff_id: ResourceID, day: date, user: int = Depends(actor)
    ):
        return core.get_exceptions(user, org, staff_id, day)

    @app.put("/api/v2/organizations/{org}/staff/{staff_id}/exceptions/{day}")
    def exceptions(
        org: ResourceID,
        staff_id: ResourceID,
        day: date,
        body: ExceptionIn,
        user: int = Depends(actor),
    ):
        core.set_exceptions(
            user,
            org,
            staff_id,
            day,
            [(x.kind, x.start_minute, x.end_minute) for x in body.changes],
            clock(),
            expected_version=body.version,
        )
        return {"ok": True}

    @app.get("/api/v2/organizations/{org}/availability")
    def availability(
        org: ResourceID,
        staff_id: QueryID,
        service_id: QueryID,
        day: date,
        user: int = Depends(actor),
    ):
        return core.availability_offer(user, org, staff_id, service_id, day, clock())

    @app.post("/api/v2/organizations/{org}/bookings", status_code=201)
    def booking(org: ResourceID, body: BookingIn, user: int = Depends(actor)):
        result = core.create_booking(
            user,
            org,
            body.staff_id,
            body.service_id,
            body.starts_at,
            body.client_name,
            body.client_phone,
            body.operation_id,
            clock(),
            offer_token=body.offer_token,
        )
        return JSONResponse(
            status_code=200 if result["replayed"] else 201, content=result
        )

    @app.get("/api/v2/me/bookings")
    def my_bookings(
        view: View = "upcoming",
        cursor: Cursor = None,
        limit: Page = 50,
        user: int = Depends(actor),
    ):
        return core.my_bookings_page(user, clock(), view, cursor, limit)

    @app.get("/api/v2/organizations/{org}/bookings/{bid}/reschedule-options")
    def move_options(
        org: ResourceID,
        bid: ResourceID,
        day: date,
        version: QueryID,
        user: int = Depends(actor),
    ):
        return core.reschedule_options(user, org, bid, version, day, clock())

    @app.post("/api/v2/organizations/{org}/bookings/{bid}/reschedule")
    def move(
        org: ResourceID, bid: ResourceID, body: MoveIn, user: int = Depends(actor)
    ):
        return core.reschedule(
            user, org, bid, body.version, body.starts_at, body.operation_id, clock()
        )

    @app.post("/api/v2/organizations/{org}/bookings/{bid}/cancel")
    def cancel(
        org: ResourceID, bid: ResourceID, body: CancelIn, user: int = Depends(actor)
    ):
        return core.cancel(user, org, bid, body.version, body.operation_id, clock())

    @app.get("/api/v2/organizations/{org}/bookings/{bid}/history")
    def history(org: ResourceID, bid: ResourceID, user: int = Depends(actor)):
        return core.booking_history(user, org, bid)

    @app.get("/api/v2/organizations/{org}/calendar")
    def calendar(
        org: ResourceID,
        staff_id: Annotated[int | None, Query(gt=0, lt=2**63)] = None,
        view: View = "upcoming",
        cursor: Cursor = None,
        limit: Page = 50,
        user: int = Depends(actor),
    ):
        return core.calendar_page(user, org, staff_id, clock(), view, cursor, limit)

    @app.get("/api/v2/organizations/{org}/clients")
    def clients(
        org: ResourceID,
        cursor: Cursor = None,
        limit: Page = 50,
        user: int = Depends(actor),
    ):
        return core.client_cards_page(user, org, cursor, limit)

    return app
