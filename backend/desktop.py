"""Opt-in local desktop preview. No browser-supplied profile IDs."""
from datetime import date
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .database import get_db
from .desktop_sessions import PreviewSessions
from .desktop_roles import Assignment, Role, Team
from .models import Booking, Owner, Service, Slot


class Login(BaseModel):
    code: str = Field(max_length=128)
    label: str = Field(default="Браузер", max_length=48)


def mount_desktop(app, owner_id, code, add_slot):
    if not code.isascii() or len(code) < 32 or owner_id <= 0:
        raise ValueError("Desktop preview needs an owner and a random access code")
    team = Team()
    stores = {0: PreviewSessions(owner_id, code)}
    stores.update({i: PreviewSessions(owner_id, None) for i in team.members})
    cookie = "booking_desktop"

    def local(request: Request, response: Response):
        if request.headers.get("host", "").split(":")[0] not in {"localhost", "127.0.0.1"}:
            raise HTTPException(403)
        if request.headers.get("x-booking-desktop") != "1":
            raise HTTPException(403)
        if request.headers.get("origin", str(request.base_url).rstrip("/")) != str(request.base_url).rstrip("/"):
            raise HTTPException(403)
        response.headers["Cache-Control"] = "no-store"

    api = APIRouter(prefix="/desktop/api", dependencies=[Depends(local)])

    @api.post("/login")
    def login(body: Login, response: Response, request: Request):
        previous = request.cookies.get(cookie, "")
        with team.lock:
            for sessions in stores.values():
                token = sessions.login(body.code, body.label.strip() or "Браузер", previous)
                if token:
                    for other in stores.values():
                        other.logout(previous)
                    break
            else:
                raise HTTPException(401)
        response.set_cookie(cookie, token, max_age=sessions.lifetime, httponly=True,
                            samesite="strict", path="/desktop/api")

    @api.post("/logout")
    def logout(request: Request, response: Response):
        for sessions in stores.values():
            sessions.logout(request.cookies.get(cookie, ""))
        response.delete_cookie(cookie, path="/desktop/api")

    def principal(request):
        token = request.cookies.get(cookie, "")
        for member, sessions in stores.items():
            try:
                profile = sessions.access(token)
            except PermissionError:
                continue
            if profile.owner_id == owner_id:
                return member, sessions, token
        raise HTTPException(401)

    def access(request, action, target=None):
        with team.lock:
            _, sessions, token = principal(request)
            try:
                return sessions.access(token, action, target)
            except PermissionError:
                raise HTTPException(401) from None

    def owner_only(request: Request):
        if principal(request)[0] != 0:
            raise HTTPException(403)

    admin = APIRouter(prefix="/team", dependencies=[Depends(owner_only)])

    @admin.get("")
    def team_settings():
        return team.snapshot()

    @admin.post("/roles")
    def save_role(body: Role, key: int | None = None):
        return team.save(body, key)

    @admin.post("/members/{member}")
    def assign(member: int, body: Assignment):
        with team.lock:
            result = team.assign(member, body)
            if body.role is None:
                stores[member].disable()
            return result

    @admin.post("/members/{member}/code")
    def employee_code(member: int):
        with team.lock:
            if member not in team.members:
                raise HTTPException(404)
            team.permissions(member)
            return {"code": stores[member].employee_code()}

    api.include_router(admin)

    @api.get("/sessions")
    def list_sessions(request: Request):
        return access(request, "list")

    @api.post("/sessions/invite")
    def invite(request: Request):
        return access(request, "invite")

    @api.post("/sessions/cancel")
    def cancel(request: Request):
        return access(request, "cancel")

    @api.post("/sessions/revoke")
    def revoke(request: Request, target: str | None = None):
        return access(request, "revoke", target)

    def current(request: Request, db: Session = Depends(get_db)):
        principal(request)
        owner = db.get(Owner, owner_id)
        if not owner:
            raise HTTPException(403)
        return owner

    @api.get("/schedule")
    def schedule(request: Request, start: date, end: date, owner: Owner = Depends(current), db: Session = Depends(get_db)):
        if not 0 <= (end - start).days <= 41:
            raise HTTPException(422)
        rights = team.permissions(principal(request)[0])
        if not rights["schedule"]:
            return {"name": owner.business_name or owner.name, "rights": rights, "rows": []}
        rows = (db.query(Slot, Booking, Service)
                .outerjoin(Booking, (Booking.slot_id == Slot.id) & (Booking.owner_id == owner.id))
                .outerjoin(Service, (Service.id == Booking.service_id) & (Service.owner_id == owner.id))
                .filter(Slot.owner_id == owner.id, Slot.date.between(start, end))
                .order_by(Slot.date, Slot.time))
        return {"name": owner.business_name or owner.name, "rights": rights, "rows": [
            {"id": slot.id, "date": slot.date.isoformat(), "time": slot.time.strftime("%H:%M"),
             "client": (booking.client_name if rights["names"] else "Занято") if booking else None,
             "service": service.name if service and rights["names"] else None,
             "duration": service.duration_minutes if service and rights["names"] else None}
            for slot, booking, service in rows]}

    @api.post("/slots")
    def slots(request: Request, day: date, at: str, owner: Owner = Depends(current), db: Session = Depends(get_db)):
        with team.lock:
            if not team.permissions(principal(request)[0])["slots"]:
                raise HTTPException(403)
            return add_slot(day.isoformat(), at, owner, db)

    app.include_router(api)
    app.mount("/desktop", StaticFiles(directory=Path(__file__).resolve().parents[1] / "desktop",
                                      html=True), name="desktop")
