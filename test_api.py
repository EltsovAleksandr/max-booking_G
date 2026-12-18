import os
import tempfile
import unittest
from datetime import datetime
from unittest.mock import patch


class BookingTest(unittest.TestCase):
    def test_flow(self):
        from fastapi.testclient import TestClient
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, BOOKING_DB=tmp + "/test.sqlite3"):
            from backend.main import app
            from backend.models import Owner, SessionLocal, engine
            from backend.auth import create_session_token
            try:
                with SessionLocal() as db, TestClient(app) as client:
                    owner = Owner(name="Ира", max_user_id=1)
                    db.add(owner)
                    db.commit()
                    staff = {"Authorization": "Bearer " + create_session_token(1, "owner")}
                    user = {"Authorization": "Bearer " + create_session_token(2, "client")}
                    self.assertEqual(client.get("/health").status_code, 200)
                    service = client.post("/api/my/services", headers=staff,
                                          json={"title": "Урок", "price": 100})
                    self.assertEqual(service.status_code, 200, service.text)
                    day = "2099-01-01"
                    slots = client.post("/api/my/slots", headers=staff,
                                        json={"date": day, "times": ["10:00", "11:00"]})
                    self.assertEqual(slots.json()["created"], 2)
                    free = client.get("/api/slots", params={"owner_id": owner.id, "date": day}).json()
                    body = dict(slot_id=free[0]["id"], service_id=free[0]["service_id"],
                                client_name="Иван", client_phone="123")
                    def book():
                        return client.post("/api/bookings", headers=user, json=body).status_code
                    self.assertEqual(book(), 200)
                    self.assertEqual(book(), 409)
                    self.assertEqual(client.get("/api/my/bookings", headers=user).json()[0]["service"], "Урок")
                    owner.subscription_until = datetime(2000, 1, 1)
                    db.commit()
                    remaining = client.get("/api/slots", params={"owner_id": owner.id, "date": day})
                    self.assertEqual(remaining.status_code, 200, remaining.text)
                    self.assertEqual([slot["id"] for slot in remaining.json()], [free[1]["id"]])
                    body["slot_id"] = remaining.json()[0]["id"]
                    self.assertEqual(book(), 200)
                    self.assertEqual(book(), 409)
            finally:
                engine.dispose()
