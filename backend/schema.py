import sqlite3
from pathlib import Path

HERE = Path(__file__).resolve().parent


def initialize(connection: sqlite3.Connection):
    connection.executescript((HERE / "schema.sql").read_text(encoding="utf-8"))


    # Совместимость с первой версией базы, без удаления записей.
    for table, field, definition in [
        ("owners", "business_name", "TEXT"),
        ("slots", "service_id", "INTEGER REFERENCES services(id)"),
    ]:
        columns = connection.execute(f"PRAGMA table_info({table})")
        if field not in {row[1] for row in columns}:
            connection.execute(f"ALTER TABLE {table} ADD COLUMN {field} {definition}")
