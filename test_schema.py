import sqlite3
import unittest
from pathlib import Path


class SchemaTest(unittest.TestCase):
    def setUp(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        self.run_sql = db.execute
        db.execute("PRAGMA foreign_keys=ON")
        sql = Path(__file__).with_name("backend") / "schema.sql"
        for _ in range(2):
            db.executescript(sql.read_text(encoding="utf-8"))
        db.execute("INSERT INTO owners(max_user_id,name) VALUES (10,'Анна'),(20,'Иван')")
        db.execute("""INSERT INTO services(owner_id,name,price_kopecks,duration_minutes)
                      VALUES (1,'Урок',90000,60),(2,'Стрижка',50000,30)""")
        db.execute("INSERT INTO slots(owner_id,date,time) VALUES (1,'2027-01-01','10:00:00')")

    def test_upgrade(self):
        from backend.schema import initialize
        db = self.run_sql("SELECT 1").connection
        initialize(db)
        initialize(db)
        self.run_sql("UPDATE slots SET service_id=1")
        self.assertEqual(self.run_sql("SELECT count(*) FROM owners").fetchone()[0], 2)

    def test_trial(self):
        days = self.run_sql("SELECT julianday(subscription_until)-julianday('now') FROM owners")
        self.assertAlmostEqual(days.fetchone()[0], 14, places=3)

    def test_booking(self):
        insert = """INSERT INTO bookings(owner_id,slot_id,service_id,client_max_user_id,
                    client_name,client_phone) VALUES (1,1,?,30,'Ира','+70000000000')"""
        with self.assertRaises(sqlite3.IntegrityError):
            self.run_sql(insert, (2,))
        self.run_sql(insert, (1,))
        with self.assertRaises(sqlite3.IntegrityError):
            self.run_sql(insert, (1,))

    def test_constraints(self):
        for sql in [
            "INSERT INTO slots(owner_id,date,time) SELECT owner_id,date,time FROM slots",
            "UPDATE services SET duration_minutes=0",
            "UPDATE services SET price_kopecks=-1",
            "UPDATE services SET owner_id=99",
            "UPDATE owners SET max_user_id=1",
        ]:
            with self.subTest(sql=sql), self.assertRaises(sqlite3.IntegrityError):
                self.run_sql(sql)


if __name__ == "__main__":
    unittest.main()
