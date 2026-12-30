"""Provision only newly named, local, synthetic PostgreSQL 17.12 instances.

No existing container/database/volume is reused. Files stay outside the Git
checkout; output contains names/results, never passwords. All Docker commands
are pinned to the same verified local endpoint.
"""

from __future__ import annotations
import argparse
import hashlib
import json
import os
import secrets
import shlex
import subprocess
import time
from pathlib import Path
import psycopg
from psycopg import sql

from experiments.postgres213.guard import ADMIN, APP, MIGRATOR, IDENT
from scripts.staging_docker import resolve_local_docker

LABEL = "io.timepolis.pg213.instance"
ROOT = Path(__file__).resolve().parents[2]


def enabled():
    if (
        os.environ.get("TP213_ENABLE") != "1"
        or os.environ.get("BOOKING_PG_TARGET") != "test"
    ):
        raise ValueError("Explicit experimental test flags required")


def private_write(path, data):
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as file:
        file.write(data)


def docker():
    return resolve_local_docker(dict(os.environ), ROOT)


def command(d, *args, **kwargs):
    return subprocess.run(
        d.command(*map(str, args)), env=d.env(dict(os.environ)), check=True, **kwargs
    )


def checked_dir(path: Path):
    path = path.resolve()
    if path == ROOT or ROOT in path.parents or path.is_symlink():
        raise ValueError("Lab must be outside repository")
    return path


def load(path):
    path = checked_dir(path)
    data = json.loads((path / "instance.json").read_text())
    if not IDENT.fullmatch(data["instance"]):
        raise ValueError("Invalid instance marker")
    if (
        data["name"] != "tp213-" + data["instance"]
        or data["volume"] != data["name"] + "-data"
    ):
        raise ValueError("Invalid instance identity")
    return data


def verify_container(d, data):
    info = json.loads(
        command(d, "inspect", data["id"], capture_output=True, text=True).stdout
    )[0]
    if (
        info["Id"] != data["id"]
        or info["Name"] != "/" + data["name"]
        or info["Config"]["Labels"].get(LABEL) != data["instance"]
        or info["Config"]["Image"] != "postgres:17.12"
        or not any(m.get("Name") == data["volume"] for m in info["Mounts"])
    ):
        raise ValueError("Refuse to operate on an unregistered container")
    return info


def port(d, data):
    verify_container(d, data)
    result = command(
        d, "port", data["id"], "5432/tcp", capture_output=True, text=True
    ).stdout.strip()
    if not result.startswith("127.0.0.1:") or not result.split(":")[1].isdigit():
        raise ValueError("Expected exactly one loopback port")
    return int(result.split(":")[1])


def admin(d, data, database="booking_test", *, bootstrap=False):
    if database not in ("booking_test", "booking_dev"):
        raise ValueError("Invalid admin database")
    conn = psycopg.connect(
        host="127.0.0.1",
        port=port(d, data),
        dbname=database,
        user=ADMIN,
        password=data["admin_pw"],
        connect_timeout=5,
        autocommit=False,
    )
    try:
        actual = conn.execute(
            "select current_database(),current_user,current_setting('server_version_num')::int"
        ).fetchone()
        if actual != (database, ADMIN, 170012):
            raise ValueError("Unexpected database/role/version")
        if not bootstrap:
            marker = conn.execute(
                "select instance_id from tp213_control.instance where singleton"
            ).fetchone()
            if marker != (data["instance"],):
                raise ValueError("Instance marker mismatch")
        conn.rollback()
        return conn
    except BaseException:
        conn.close()
        raise


def ready(d, data):
    for _ in range(90):
        try:
            with admin(d, data, bootstrap=True):
                return
        except (psycopg.OperationalError, subprocess.CalledProcessError):
            time.sleep(1)
    raise RuntimeError("New container did not become ready")


def start(path, *, empty=False):
    enabled()
    path = checked_dir(path)
    path.mkdir(mode=0o700, parents=False, exist_ok=False)
    inst = secrets.token_hex(16)
    name = "tp213-" + inst
    data = {
        "instance": inst,
        "name": name,
        "volume": name + "-data",
        **{
            x + "_pw": secrets.token_urlsafe(32)
            for x in ("admin", "migrator", "app", "legacy")
        },
    }
    d = docker()
    existing = command(
        d, "volume", "ls", "--format", "{{.Name}}", capture_output=True, text=True
    ).stdout.splitlines()
    if data["volume"] in existing:
        raise ValueError("Refuse to reuse any existing volume")
    command(
        d,
        "volume",
        "create",
        "--label",
        f"{LABEL}={inst}",
        data["volume"],
        stdout=subprocess.DEVNULL,
    )
    volume = json.loads(
        command(
            d, "volume", "inspect", data["volume"], capture_output=True, text=True
        ).stdout
    )[0]
    if volume.get("Labels", {}).get(LABEL) != inst:
        raise ValueError("New volume marker mismatch")
    private_write(
        path / "docker.env",
        f"POSTGRES_USER={ADMIN}\nPOSTGRES_DB=booking_test\nPOSTGRES_PASSWORD={data['admin_pw']}\n",
    )
    # Unique names and named new volume; no existing container is removed.
    result = command(
        d,
        "run",
        "-d",
        "--name",
        name,
        "--label",
        f"{LABEL}={inst}",
        "--env-file",
        path / "docker.env",
        "-p",
        "127.0.0.1::5432",
        "-v",
        data["volume"] + ":/var/lib/postgresql/data",
        "--health-cmd",
        f"pg_isready -U {ADMIN} -d booking_test",
        "--health-interval",
        "2s",
        "--health-retries",
        "60",
        "postgres:17.12",
        "-c",
        "max_connections=160",
        capture_output=True,
        text=True,
    )
    data["id"] = result.stdout.strip()
    private_write(path / "instance.json", json.dumps(data))
    ready(d, data)
    with admin(d, data, bootstrap=True) as c:
        # First use, only newly provisioned named container.
        if c.execute(
            "select count(*) from pg_namespace where nspname like 'tp213_%'"
        ).fetchone()[0]:
            raise ValueError("Instance is not empty")
        for role, pw in [
            (MIGRATOR, data["migrator_pw"]),
            (APP, data["app_pw"]),
            ("booking_migrator", data["legacy_pw"]),
        ]:
            c.execute(
                sql.SQL(
                    "CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD {}"
                ).format(sql.Identifier(role), sql.Literal(pw))
            )
        c.execute("REVOKE ALL ON DATABASE booking_test FROM PUBLIC")
        c.execute(
            "GRANT CONNECT ON DATABASE booking_test TO tp213_migrator,tp213_app,booking_migrator"
        )
        c.execute("GRANT CREATE,TEMPORARY ON DATABASE booking_test TO booking_migrator")
        c.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
        c.execute(
            "GRANT USAGE ON SCHEMA public TO tp213_migrator,tp213_app,booking_migrator"
        )
        c.execute("GRANT CREATE ON SCHEMA public TO booking_migrator")
        c.execute("CREATE EXTENSION btree_gist WITH SCHEMA public")
        c.execute("CREATE SCHEMA tp213_control AUTHORIZATION tp213_admin")
        c.execute(
            "CREATE TABLE tp213_control.instance(singleton boolean PRIMARY KEY CHECK(singleton),instance_id text NOT NULL)"
        )
        c.execute("INSERT INTO tp213_control.instance VALUES(true,%s)", (inst,))
        c.execute(
            "CREATE TABLE tp213_control.runs(run_id text PRIMARY KEY, schema_name text UNIQUE NOT NULL, disposable boolean NOT NULL)"
        )
        c.execute("GRANT USAGE ON SCHEMA tp213_control TO tp213_migrator,tp213_app")
        c.execute(
            "GRANT SELECT ON ALL TABLES IN SCHEMA tp213_control TO tp213_migrator,tp213_app"
        )
        c.commit()
        c.autocommit = True
        c.execute("CREATE DATABASE booking_dev")
    with admin(d, data, "booking_dev", bootstrap=True) as c:
        c.execute("CREATE EXTENSION btree_gist WITH SCHEMA public")
        c.execute("GRANT CONNECT,TEMPORARY ON DATABASE booking_dev TO booking_migrator")
        c.execute("GRANT USAGE,CREATE ON SCHEMA public TO booking_migrator")
        c.execute("REVOKE CONNECT ON DATABASE booking_dev FROM PUBLIC")
    if not empty:
        allocate(path, disposable=False)
    print("New isolated PostgreSQL 17.12:", name, "loopback", port(d, data), flush=True)


def write_env(path, d, data, run, *, replace=False):
    values = dict(
        TP213_ENABLE="1",
        TP213_INSTANCE=data["instance"],
        TP213_RUN=run,
        TP213_HOST="127.0.0.1",
        TP213_PORT=str(port(d, data)),
        TP213_MIGRATOR_PASSWORD=data["migrator_pw"],
        TP213_APP_PASSWORD=data["app_pw"],
        BOOKING_PG_TARGET="test",
        BOOKING_PG_DB_TEST="booking_test",
        BOOKING_PG_DB_DEV="booking_dev",
        BOOKING_PG_HOST="127.0.0.1",
        BOOKING_PG_PORT=str(port(d, data)),
        BOOKING_PG_USER="booking_migrator",
        PG_MIGRATOR_PASSWORD=data["legacy_pw"],
    )
    file = path / f"run-{run}.env"
    contents = "".join(f"export {k}={shlex.quote(v)}\n" for k, v in values.items())
    if replace:
        tmp = path / f".run-{run}-{secrets.token_hex(8)}.env"
        private_write(tmp, contents)
        os.replace(tmp, file)
    else:
        private_write(file, contents)
    print("Environment file:", file, flush=True)
    return file


def allocate(path, disposable=False):
    enabled()
    data = load(path)
    d = docker()
    run = secrets.token_hex(16)
    schema = "tp213_" + run
    with admin(d, data) as c:
        c.execute(
            sql.SQL("CREATE SCHEMA {} AUTHORIZATION {}").format(
                sql.Identifier(schema), sql.Identifier(MIGRATOR)
            )
        )
        c.execute(
            sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(
                sql.Identifier(schema), sql.Identifier(APP)
            )
        )
        c.execute(
            "INSERT INTO tp213_control.runs VALUES(%s,%s,%s)", (run, schema, disposable)
        )
    return write_env(path, d, data, run)


def backup(path, run):
    enabled()
    data = load(path)
    d = docker()
    if not IDENT.fullmatch(run):
        raise ValueError("Invalid run")
    schema = "tp213_" + run
    with admin(d, data) as c:
        if (
            c.execute(
                "select count(*) from tp213_control.runs r join pg_namespace n on n.nspname=r.schema_name where run_id=%s and schema_name=%s",
                (run, schema),
            ).fetchone()[0]
            != 1
        ):
            raise ValueError("Run not registered")
    dump = path / f"backup-{run}.dump"
    with open(dump, "xb") as f:
        os.chmod(dump, 0o600)
        command(
            d,
            "exec",
            data["id"],
            "pg_dump",
            "-U",
            ADMIN,
            "-d",
            "booking_test",
            "-Fc",
            "--schema=" + schema,
            stdout=f,
        )
    private_write(
        path / f"backup-{run}.json",
        json.dumps(
            {
                "run": run,
                "sha256": hashlib.sha256(dump.read_bytes()).hexdigest(),
                "instance": data["instance"],
            }
        ),
    )
    print("Backup created:", dump, flush=True)


def restore(source, path, run):
    enabled()
    old = load(source)
    data = load(path)
    d = docker()
    if (
        not IDENT.fullmatch(run)
        or old["id"] == data["id"]
        or old["instance"] == data["instance"]
    ):
        raise ValueError("Restore requires second independent instance")
    dump = source / f"backup-{run}.dump"
    manifest = json.loads((source / f"backup-{run}.json").read_text())
    if manifest != {
        "run": run,
        "instance": old["instance"],
        "sha256": hashlib.sha256(dump.read_bytes()).hexdigest(),
    }:
        raise ValueError("Backup digest/identity mismatch")
    schema = "tp213_" + run
    with admin(d, data) as c:
        if (
            c.execute("select count(*) from tp213_control.runs").fetchone()[0]
            or c.execute(
                "select count(*) from pg_namespace where nspname=%s", (schema,)
            ).fetchone()[0]
            or c.execute(
                "select count(*) from pg_namespace where nspname NOT IN ('pg_catalog','information_schema','public','tp213_control') and nspname NOT LIKE 'pg_%'"
            ).fetchone()[0]
            or c.execute(
                "select count(*) from pg_tables where schemaname='public'"
            ).fetchone()[0]
        ):
            raise ValueError("Restore target must be new and empty")
    with open(dump, "rb") as f:
        command(
            d,
            "exec",
            "-i",
            data["id"],
            "pg_restore",
            "-U",
            ADMIN,
            "-d",
            "booking_test",
            "--exit-on-error",
            "--single-transaction",
            stdin=f,
        )
    with admin(d, data) as c:
        if c.execute(
            "select nspowner=(select oid from pg_roles where rolname=%s) from pg_namespace where nspname=%s",
            (MIGRATOR, schema),
        ).fetchone() != (True,):
            raise ValueError("Restored namespace ownership mismatch")
        c.execute("INSERT INTO tp213_control.runs VALUES(%s,%s,false)", (run, schema))
    return write_env(path, d, data, run)


def restart(path):
    enabled()
    data = load(path)
    d = docker()
    verify_container(d, data)
    command(d, "restart", data["id"], stdout=subprocess.DEVNULL)
    ready(d, data)
    with admin(d, data) as c:
        runs = [
            r[0] for r in c.execute("SELECT run_id FROM tp213_control.runs").fetchall()
        ]
    for run in runs:
        write_env(path, d, data, run, replace=True)
    print(
        "Restarted and marker verified:",
        data["name"],
        "loopback",
        port(d, data),
        flush=True,
    )


def stop(path):
    enabled()
    data = load(path)
    d = docker()
    verify_container(d, data)
    command(d, "stop", data["id"], stdout=subprocess.DEVNULL)
    print("Stopped; volume preserved:", data["volume"], flush=True)


def main():
    p = argparse.ArgumentParser()
    p.add_argument(
        "action", choices=("start", "allocate", "backup", "restore", "restart", "stop")
    )
    p.add_argument("path", type=Path)
    p.add_argument("--empty", action="store_true")
    p.add_argument("--disposable", action="store_true")
    p.add_argument("--run")
    p.add_argument("--source", type=Path)
    a = p.parse_args()
    if a.action == "start":
        start(a.path, empty=a.empty)
    elif a.action == "allocate":
        allocate(a.path, disposable=a.disposable)
    elif a.action == "backup":
        backup(a.path, a.run or "")
    elif a.action == "restore":
        if not a.source:
            p.error("--source required")
        restore(a.source, a.path, a.run or "")
    elif a.action == "restart":
        restart(a.path)
    else:
        stop(a.path)


if __name__ == "__main__":
    main()
