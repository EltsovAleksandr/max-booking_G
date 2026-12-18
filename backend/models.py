"""Схема SQLite в schema.sql. Временные метки UTC, слоты по местному времени бизнеса."""
from pathlib import Path
import sqlite3

from sqlalchemy import URL, Table, create_engine, event, select
from sqlalchemy.orm import DeclarativeBase, column_property, sessionmaker

HERE = Path(__file__).resolve().parent


def enable_foreign_keys(connection, _record):
    connection.execute("PRAGMA foreign_keys = ON")


def initialize(connection: sqlite3.Connection):
    connection.executescript((HERE / "schema.sql").read_text(encoding="utf-8"))


engine = create_engine(
    URL.create("sqlite", database=str(HERE / "booking.sqlite3")),
    connect_args={"check_same_thread": False},
)
event.listen(engine, "connect", enable_foreign_keys)
SessionLocal = sessionmaker(bind=engine)

# Создаём недостающие таблицы перед чтением их структуры через SQLAlchemy.
with engine.begin() as conn:
    initialize(conn.connection.driver_connection)


class Base(DeclarativeBase):
    pass


class Owner(Base):
    __table__ = Table("owners", Base.metadata, autoload_with=engine)


class Service(Base):
    __table__ = Table("services", Base.metadata, autoload_with=engine)


class Booking(Base):
    __table__ = Table("bookings", Base.metadata, autoload_with=engine)


class Slot(Base):
    __table__ = Table("slots", Base.metadata, autoload_with=engine)
    is_free = column_property(
        ~select(Booking.id)
        .where(Booking.slot_id == __table__.c.id)
        .correlate_except(Booking.__table__)
        .exists()
    )


if __name__ == "__main__":
    with SessionLocal() as session:
        session.execute(select(Slot).limit(1))
    print("База готова:", engine.url.database)
