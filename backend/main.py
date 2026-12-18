import os
from datetime import date, datetime, timedelta
from typing import Optional, List

from fastapi import FastAPI, HTTPException, Depends, Header

from pydantic import BaseModel
from sqlalchemy.orm import Session

from pathlib import Path
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import IntegrityError
from sqlalchemy import select
from pydantic import Field
from datetime import timezone
from .database import get_db
from .auth import (VERIFY_INIT_DATA, parse_init_data, verify_init_data,
                   create_session_token, read_session_token)
from .models import Owner, Service, Slot, Booking

ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "")



app = FastAPI(title="Booking MVP for MAX")
def utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@app.get("/health")
def health(db: Session = Depends(get_db)):
    db.execute(select(Slot.id, Slot.is_free).limit(1))
    return {"status": "ok"}


# ---------- зависимости ----------

def get_current_user(authorization: str = Header(default="")):
    if not authorization.startswith("Bearer "):
        raise HTTPException(401, "Нет токена сессии")
    payload = read_session_token(authorization[7:])
    if not payload:
        raise HTTPException(401, "Сессия истекла, перезагрузите мини-апп")
    return payload


def get_current_owner(user=Depends(get_current_user), db: Session = Depends(get_db)) -> Owner:
    owner = db.query(Owner).filter(Owner.max_user_id == user["uid"]).first()
    if not owner:
        raise HTTPException(403, "Вы не привязаны как владелец. Напишите боту: Я владелец")
    return owner


# ---------- схемы ----------

class AuthIn(BaseModel):
    init_data: Optional[str] = None
    debug_uid: Optional[int] = None


class ServiceIn(BaseModel):
    title: str
    price: int = Field(0, ge=0, le=1000000000)
    duration_min: int = Field(60, gt=0)


class SlotsIn(BaseModel):
    date: str                      # YYYY-MM-DD
    times: List[str]               # ["10:00", "11:00"]
    service_id: Optional[int] = None


class BookingIn(BaseModel):
    slot_id: int
    service_id: int
    client_name: str
    client_phone: str


class ProfileIn(BaseModel):
    business_name: str


# ---------- авторизация ----------

@app.post("/api/auth")
def auth(body: AuthIn, db: Session = Depends(get_db)):
    uid = None
    if body.init_data:
        if not verify_init_data(body.init_data):
            raise HTTPException(401, "Подпись initData не прошла проверку")
        try:
            parsed = parse_init_data(body.init_data)
        except ValueError:
            raise HTTPException(401, "Некорректный пользователь")
        uid = parsed["user"].get("user_id") or parsed["user"].get("id")
        if isinstance(uid, str) and uid.isdigit():
            uid = int(uid)
    elif body.debug_uid is not None:
        if VERIFY_INIT_DATA:
            raise HTTPException(401, "Dev-режим отключён (VERIFY_INIT_DATA=1)")
        uid = body.debug_uid
    if not isinstance(uid, int) or uid <= 0 or uid >= 2**63:
        raise HTTPException(401, "Не удалось определить пользователя MAX")
    is_owner = db.query(Owner).filter(Owner.max_user_id == uid).first() is not None
    role = "owner" if is_owner else "client"
    return {"token": create_session_token(uid, role), "user_id": uid, "role": role}


@app.get("/api/me")
def me(user=Depends(get_current_user), db: Session = Depends(get_db)):
    owner = db.query(Owner).filter(Owner.max_user_id == user["uid"]).first()
    if owner:
        return {
            "is_owner": True,
            "owner_id": owner.id,
            "business_name": owner.business_name or owner.name,
            "subscription_until": owner.subscription_until.isoformat() if owner.subscription_until else None,
        }
    return {"is_owner": False, "owner_id": None}


# ---------- публичные (клиент) ----------

@app.get("/api/owners")
def owners_list(db: Session = Depends(get_db)):
    owners = db.query(Owner).all()
    return [{"id": o.id, "name": o.business_name or o.name} for o in owners]


@app.get("/api/owners/{owner_id}/services")
def owner_services(owner_id: int, db: Session = Depends(get_db)):
    services = db.query(Service).filter(Service.owner_id == owner_id, Service.active == True).all()  # noqa: E712
    return [{"id": s.id, "title": s.title, "price": s.price, "duration_min": s.duration_min} for s in services]


@app.get("/api/slots")
def free_slots(owner_id: int, date: str, service_id: Optional[int] = None, db: Session = Depends(get_db)):
    try:
        d = datetime.strptime(date, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(400, "Дата в формате YYYY-MM-DD")
    owner = db.get(Owner, owner_id)
    if not owner or owner.subscription_until <= utc_now():
        return []
    slots = db.query(Slot).filter(Slot.owner_id == owner_id, Slot.date == d,
                                  Slot.is_free).order_by(Slot.time)
    services = db.query(Service).filter_by(owner_id=owner_id, active=True).all()
    return [{"id": s.id, "time": s.time.strftime("%H:%M"),
             "service_id": svc.id, "service_title": svc.title}
            for s in slots for svc in services
            if s.service_id in (None, svc.id) and service_id in (None, svc.id)]


@app.post("/api/bookings")
def create_booking(body: BookingIn, user=Depends(get_current_user), db: Session = Depends(get_db)):
    slot = db.get(Slot, body.slot_id)
    if not slot:
        raise HTTPException(404, "Слот не найден")
    if db.get(Owner, slot.owner_id).subscription_until <= utc_now():
        raise HTTPException(403, "Подписка истекла")
    svc = db.get(Service, body.service_id)
    if (not svc or not svc.active or svc.owner_id != slot.owner_id
            or slot.service_id not in (None, svc.id)):
        raise HTTPException(400, "Недоступная услуга")
    if not body.client_name.strip() or not body.client_phone.strip():
        raise HTTPException(422, "Укажите имя и телефон")
    booking = Booking(owner_id=slot.owner_id, service_id=svc.id, slot_id=slot.id,
                      client_name=body.client_name.strip()[:120],
                      client_phone=body.client_phone.strip()[:32], client_max_user_id=user["uid"])
    db.add(booking)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Это время уже занято")
    db.refresh(booking)
    return {"ok": True, "booking_id": booking.id, "date": slot.date.isoformat(), "time": slot.time}


@app.get("/api/my/bookings")
def my_bookings(user=Depends(get_current_user), db: Session = Depends(get_db)):
    rows = (db.query(Booking, Slot, Owner)
              .join(Slot, Booking.slot_id == Slot.id)
              .join(Owner, Slot.owner_id == Owner.id)
              .filter(Booking.client_max_user_id == user["uid"])
              .order_by(Slot.date, Slot.time)
              .all())
    result = []
    for b, s, o in rows:
        result.append({"id": b.id, "date": s.date.isoformat(), "time": s.time,
                       "business": o.business_name or o.name,
                       "service": (db.get(Service, b.service_id).title)})
    return result


# ---------- кабинет владельца ----------

@app.get("/api/my/services")
def my_services(owner: Owner = Depends(get_current_owner), db: Session = Depends(get_db)):
    services = db.query(Service).filter(Service.owner_id == owner.id).order_by(Service.id).all()
    return [{"id": s.id, "title": s.title, "price": s.price, "duration_min": s.duration_min,
             "active": s.active} for s in services]


@app.post("/api/my/services")
def create_service(body: ServiceIn, owner: Owner = Depends(get_current_owner), db: Session = Depends(get_db)):
    if not body.title.strip():
        raise HTTPException(422, "Укажите название")
    svc = Service(owner_id=owner.id, title=body.title.strip()[:120], price=body.price, duration_min=body.duration_min)
    db.add(svc)
    db.commit()
    db.refresh(svc)
    return {"id": svc.id}


@app.patch("/api/my/services/{service_id}")
def toggle_service(service_id: int, active: bool, owner: Owner = Depends(get_current_owner), db: Session = Depends(get_db)):
    svc = db.get(Service, service_id)
    if not svc or svc.owner_id != owner.id:
        raise HTTPException(404, "Услуга не найдена")
    svc.active = active
    db.commit()
    return {"ok": True}


@app.post("/api/my/slots")
def create_slots(body: SlotsIn, owner: Owner = Depends(get_current_owner), db: Session = Depends(get_db)):
    try:
        d = datetime.strptime(body.date, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(400, "Дата в формате YYYY-MM-DD")
    if body.service_id is not None:
        svc = db.get(Service, body.service_id)
        if not svc or svc.owner_id != owner.id:
            raise HTTPException(400, "Услуга не найдена")
    created = 0
    for t in sorted(set(body.times)):
        t = t.strip()
        try:
            t = datetime.strptime(t, "%H:%M").time()
        except ValueError:
            raise HTTPException(422, "Время в формате ЧЧ:ММ")
        else:
            exists = (db.query(Slot)
                        .filter(Slot.owner_id == owner.id, Slot.date == d, Slot.time == t)
                        .first())
            if not exists:
                db.add(Slot(owner_id=owner.id, service_id=body.service_id, date=d, time=t))
                created += 1
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Окно уже существует")
    return {"created": created}


@app.get("/api/owner/bookings")
def owner_bookings(date: Optional[str] = None, owner: Owner = Depends(get_current_owner), db: Session = Depends(get_db)):
    q = (db.query(Booking, Slot, Service)
           .join(Slot, Booking.slot_id == Slot.id)
           .outerjoin(Service, Booking.service_id == Service.id)
           .filter(Slot.owner_id == owner.id))
    if date:
        d = datetime.strptime(date, "%Y-%m-%d").date()
        q = q.filter(Slot.date == d)
    rows = q.order_by(Slot.date, Slot.time).all()
    return [{"id": b.id, "date": s.date.isoformat(), "time": s.time,
             "client": b.client_name, "phone": b.client_phone,
             "service": (svc.title if svc else None)} for b, s, svc in rows]


@app.post("/api/owner/profile")
def update_profile(body: ProfileIn, owner: Owner = Depends(get_current_owner), db: Session = Depends(get_db)):
    owner.business_name = body.business_name[:160]
    db.commit()
    return {"ok": True}


# ---------- админ (ручная активация подписки на этапе MVP) ----------

@app.post("/api/admin/activate")
def admin_activate(body: dict, x_admin_token: str = Header(default=""), db: Session = Depends(get_db)):
    if not ADMIN_TOKEN or x_admin_token != ADMIN_TOKEN:
        raise HTTPException(403, "Неверный админ-токен")
    owner = db.get(Owner, body.get("owner_id"))
    if not owner:
        raise HTTPException(404, "Владелец не найден")
    days = int(body.get("days", 30))
    if not 1 <= days <= 3650:
        raise HTTPException(422, "Некорректный срок")
    base = max(owner.subscription_until, utc_now())
    owner.subscription_until = base + timedelta(days=days)
    db.commit()
    return {"ok": True, "subscription_until": owner.subscription_until.isoformat()}


app.mount("/", StaticFiles(directory=Path(__file__).resolve().parents[1] / "miniapp", html=True))
