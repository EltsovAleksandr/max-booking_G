"""Append-only provisioning for a *new* named tp213 Docker lab. No existing project data."""

import argparse
import os
import secrets
import shlex
from pathlib import Path
from cryptography.fernet import Fernet
from psycopg import sql
from experiments.postgres213 import lab
from experiments.postgres213.guard import IDENT
from experiments.account214.guard import AUTH, HEAD


def enabled():
    lab.enabled()
    if os.getenv("TP214_ENABLE") != "1":
        raise ValueError("Explicit TP214_ENABLE=1 required")


def prepare(path):
    enabled()
    data = lab.load(path)
    d = lab.docker()
    password = secrets.token_urlsafe(32)
    with lab.admin(d, data) as c:
        # Only a freshly provisioned lab (possibly its one empty namespace).
        if c.execute(
            "SELECT count(*) FROM pg_roles WHERE rolname=%s", (AUTH,)
        ).fetchone()[0]:
            raise ValueError("Account role already provisioned")
        if c.execute(
            "SELECT count(*) FROM pg_tables WHERE schemaname LIKE 'tp213_%' AND schemaname<>'tp213_control'"
        ).fetchone()[0]:
            raise ValueError("Prepare only a fresh lab without migrated tables")
        c.execute(
            sql.SQL(
                "CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD {}"
            ).format(sql.Identifier(AUTH), sql.Literal(password))
        )
        c.execute(f"GRANT CONNECT ON DATABASE booking_test TO {AUTH}")
        c.execute(f"GRANT USAGE ON SCHEMA public,tp213_control TO {AUTH}")
        c.execute(
            f"GRANT SELECT ON tp213_control.instance,tp213_control.runs TO {AUTH}"
        )
        c.execute(
            "CREATE TABLE tp213_control.account_gates(run_id text PRIMARY KEY REFERENCES tp213_control.runs(run_id), state text NOT NULL CHECK(state IN ('open','sealed')), source_instance text NOT NULL)"
        )
        c.execute(f"GRANT SELECT ON tp213_control.account_gates TO {AUTH}")
    lab.private_write(
        path / "account.env",
        "".join(
            f"export {k}={shlex.quote(v)}\n"
            for k, v in {
                "TP214_ENABLE": "1",
                "TP214_AUTH_PASSWORD": password,
                "TP214_KEY": Fernet.generate_key().decode(),
            }.items()
        ),
    )
    print("Account role provisioned; key and password stored privately", flush=True)


def open_empty(path, run):
    enabled()
    if not IDENT.fullmatch(run):
        raise ValueError("Invalid run")
    data = lab.load(path)
    d = lab.docker()
    schema = "tp213_" + run
    # Open only newly migrated empty source, never a restored populated copy.
    with lab.admin(d, data) as c:
        if c.execute(
            "SELECT count(*) FROM tp213_control.runs WHERE run_id=%s AND schema_name=%s",
            (run, schema),
        ).fetchone() != (1,):
            raise ValueError("Run not registered")
        if c.execute(
            sql.SQL("SELECT version_num FROM {}.alembic_version_213").format(
                sql.Identifier(schema)
            )
        ).fetchall() != [(HEAD,)]:
            raise ValueError("Wrong account revision")
        for (table,) in c.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname=%s AND tablename<>%s",
            (schema, "alembic_version_213"),
        ).fetchall():
            c.execute(
                sql.SQL("LOCK TABLE {}.{} IN SHARE ROW EXCLUSIVE MODE NOWAIT").format(
                    sql.Identifier(schema), sql.Identifier(table)
                )
            )
            if c.execute(
                sql.SQL("SELECT EXISTS(SELECT FROM {}.{} LIMIT 1)").format(
                    sql.Identifier(schema), sql.Identifier(table)
                )
            ).fetchone()[0]:
                raise ValueError("Cannot open populated schema")
        c.execute(
            sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(
                sql.Identifier(schema), sql.Identifier(AUTH)
            )
        )
        c.execute(
            "INSERT INTO tp213_control.account_gates VALUES(%s,%s,%s)",
            (run, "open", data["instance"]),
        )
    print("Empty verified source opened", flush=True)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("action", choices=["prepare", "open-empty"])
    p.add_argument("path", type=Path)
    p.add_argument("--run")
    a = p.parse_args()
    if a.action == "prepare":
        prepare(a.path)
    else:
        open_empty(a.path, a.run or "")


if __name__ == "__main__":
    main()
