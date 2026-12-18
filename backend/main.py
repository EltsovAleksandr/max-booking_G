from fastapi import FastAPI
from sqlalchemy import select

from .models import SessionLocal, Slot

app = FastAPI(title="Запись клиентов")


@app.get("/health")
def health():
    with SessionLocal() as session:
        session.execute(select(Slot.id, Slot.is_free).limit(1))
    return {"status": "ok"}
