"""Opt-in local desktop preview. No browser-supplied profile IDs."""
from datetime import date
from pathlib import Path
import secrets
from threading import Lock
from time import monotonic

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy.orm import Session

from .database import get_db
from .models import Booking, Owner, Service, Slot


class Login(BaseModel):
    code: str


def mount_desktop(app, owner_id, code, add_slot):
    if not code.isascii() or len(code) < 32 or owner_id <= 0:
        raise ValueError("Desktop preview needs an owner and a random access code")
    sessions = {}
    lock = Lock()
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
        if not secrets.compare_digest(body.code.encode(), code.encode()):
            raise HTTPException(401)
        token = secrets.token_urlsafe(32)
        now = monotonic()
        with lock:
            for key, expiry in list(sessions.items()):
                if expiry <= now or key == request.cookies.get(cookie):
                    del sessions[key]
            sessions[token] = now + 3600
        response.set_cookie(cookie, token, max_age=3600, httponly=True,
                            samesite="strict", path="/desktop/api")

    @api.post("/logout")
    def logout(request: Request, response: Response):
        with lock:
            sessions.pop(request.cookies.get(cookie), None)
        response.delete_cookie(cookie, path="/desktop/api")

    def current(request: Request, db: Session = Depends(get_db)):
        with lock:
            if sessions.get(request.cookies.get(cookie), 0) <= monotonic():
                raise HTTPException(401)
        owner = db.get(Owner, owner_id)
        if not owner:
            raise HTTPException(403)
        return owner

    @api.get("/schedule")
    def schedule(start: date, end: date, owner: Owner = Depends(current), db: Session = Depends(get_db)):
        if not 0 <= (end - start).days <= 41:
            raise HTTPException(422)
        rows = (db.query(Slot, Booking, Service)
                .outerjoin(Booking, (Booking.slot_id == Slot.id) & (Booking.owner_id == owner.id))
                .outerjoin(Service, (Service.id == Booking.service_id) & (Service.owner_id == owner.id))
                .filter(Slot.owner_id == owner.id, Slot.date.between(start, end))
                .order_by(Slot.date, Slot.time))
        return {"name": owner.business_name or owner.name, "rows": [
            {"id": slot.id, "date": slot.date.isoformat(), "time": slot.time.strftime("%H:%M"),
             "client": booking.client_name if booking else None,
             "service": service.name if service else None,
             "duration": service.duration_minutes if service else None}
            for slot, booking, service in rows]}

    @api.post("/slots")
    def slots(day: date, at: str, owner: Owner = Depends(current), db: Session = Depends(get_db)):
        return add_slot(day.isoformat(), at, owner, db)

    app.include_router(api)
    app.mount("/desktop", StaticFiles(directory=Path(__file__).resolve().parents[1] / "desktop",
                                      html=True), name="desktop")
