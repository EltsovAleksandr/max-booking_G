"""Start the PC workspace with disposable demo data on loopback only."""
from datetime import date, time, timedelta
import os
from pathlib import Path
import secrets
import tempfile


def main():
    import uvicorn

    with tempfile.TemporaryDirectory(prefix="booking-desktop-") as directory:
        code = secrets.token_urlsafe(32)
        os.environ.update(BOOKING_DB=str(Path(directory) / "preview.sqlite3"),
                          BOOKING_DESKTOP_PREVIEW="1", BOOKING_DESKTOP_OWNER_ID="1",
                          BOOKING_DESKTOP_CODE=code, ALLOW_DEBUG_LOGIN="0",
                          SESSION_SECRET=secrets.token_urlsafe(32), BOT_TOKEN="")
        from backend.main import app
        from backend.models import Owner, SessionLocal, Service, Slot, Booking, engine

        with SessionLocal() as db:
            db.add(Owner(id=1, name="Студия Линия", max_user_id=1))
            db.flush()
            for i, name in enumerate(["Стрижка", "Укладка", "Окрашивание"], 1):
                db.add(Service(id=i, owner_id=1, name=name, price_kopecks=i*125000,
                               duration_minutes=i*30))
            db.flush()
            names = ["Елена К.", "Олег М.", "Анна В.", "Мария С.", "Дарья Л.", "Вера Р."]
            for offset in range(-14, 22):
                for i, hour in enumerate((9, 11, 13, 15, 17)):
                    slot = Slot(owner_id=1, date=date.today()+timedelta(days=offset),
                                time=time(hour, 30 if i % 2 else 0))
                    db.add(slot)
                    db.flush()
                    if (offset+i) % 4:
                        db.add(Booking(owner_id=1, slot_id=slot.id, service_id=1+(offset+i)%3,
                                       client_name=names[(offset+i)%len(names)],
                                       client_phone="demo", client_max_user_id=10+(offset+i)%len(names)))
            db.commit()
        print("http://127.0.0.1:8765/desktop/\nКод входа:", code, flush=True)
        try:
            uvicorn.run(app, host="127.0.0.1", port=8765, access_log=False)
        finally:
            engine.dispose()


if __name__ == "__main__":
    main()
