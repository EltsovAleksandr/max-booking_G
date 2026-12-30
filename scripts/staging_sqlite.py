"""SQLite online backup and isolated restore verification. Never replaces source."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import tempfile
import time
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

NAME = re.compile(r"booking-\d{8}T\d{6}Z-[a-f0-9]{32}\.sqlite3")


def checksum(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def check(connection: sqlite3.Connection) -> None:
    if connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("SQLite integrity check failed")
    if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ValueError("SQLite foreign key check failed")


def safe_source(path: Path) -> Path:
    path = path.absolute()
    if path.is_symlink() or not path.is_file():
        raise ValueError("Source must be an existing regular SQLite file")
    return path


def snapshot(source: Path, destination: Path) -> None:
    source = safe_source(source)
    # O_EXCL prevents overwrite even under competing processes.
    fd = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    try:
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=5)) as src:
            with closing(sqlite3.connect(destination, timeout=5)) as dst:
                deadline = time.monotonic() + 60
                def progress(_status: int, _remaining: int, _total: int) -> None:
                    if time.monotonic() > deadline:
                        raise TimeoutError("SQLite backup deadline exceeded")
                src.backup(dst, pages=128, sleep=0.01, progress=progress)
                check(dst)
                dst.commit()
        with destination.open("rb") as result:
            os.fsync(result.fileno())
    except BaseException:
        destination.unlink(missing_ok=True)
        raise


def backup(source: Path, directory: Path) -> Path:
    directory = directory.absolute()
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("Backup directory must exist and not be a symlink")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    name = f"booking-{stamp}-{uuid.uuid4().hex}.sqlite3"
    dest = directory / name
    # A partial copy is never named as a finished backup.
    temp = dest.with_suffix(".partial")
    snapshot(source, temp)
    manifest = dest.with_suffix(".sha256")
    fd = None
    try:
        digest = checksum(temp)
        os.link(temp, dest)
        fd = os.open(manifest, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as output:
            fd = None
            output.write(digest + "\n")
            output.flush()
            os.fsync(output.fileno())
    finally:
        if fd is not None:
            os.close(fd)
        temp.unlink(missing_ok=True)
    return dest


def verify_restore(source: Path) -> None:
    source = safe_source(source)
    manifest = source.with_suffix(".sha256")
    if not NAME.fullmatch(source.name) or manifest.is_symlink() or not manifest.is_file():
        raise ValueError("Missing or invalid backup manifest")
    expected = manifest.read_text(encoding="ascii").strip()
    if not re.fullmatch(r"[a-f0-9]{64}", expected) or checksum(source) != expected:
        raise ValueError("Backup checksum mismatch")
    with tempfile.TemporaryDirectory(prefix="booking-restore-") as temporary:
        snapshot(source, Path(temporary) / "restored.sqlite3")


def retention(directory: Path, keep: int) -> list[str]:
    # Report only, never automatically delete backups. Owner can inspect before cleanup.
    if type(keep) is not int or keep < 1:
        raise ValueError("keep must be a positive integer")
    complete = sorted((p.name for p in directory.iterdir() if NAME.fullmatch(p.name)
                       and p.is_file() and not p.is_symlink()
                       and p.with_suffix(".sha256").is_file()), reverse=True)
    return complete[keep:]


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)
    save = sub.add_parser("backup")
    save.add_argument("--source", type=Path, default=Path("/data/booking.sqlite3"))
    save.add_argument("--directory", type=Path, default=Path("/backups"))
    restore = sub.add_parser("verify-restore")
    restore.add_argument("source", type=Path)
    plan = sub.add_parser("retention-plan")
    plan.add_argument("--directory", type=Path, default=Path("/backups"))
    plan.add_argument("--keep", type=int, required=True)
    args = parser.parse_args()
    try:
        result: object = "ok"
        if args.action == "backup":
            path = backup(args.source, args.directory)
            verify_restore(path)
            result = {"backup": path.name, "sha256": checksum(path), "restore": "verified"}
        elif args.action == "verify-restore":
            verify_restore(args.source)
        else:
            result = {"eligible_for_manual_cleanup": retention(args.directory, args.keep)}
        print(json.dumps({"time": datetime.now(timezone.utc).isoformat(), "operation": args.action,
                          "result": result}), flush=True)
        return 0
    except Exception:
        print(json.dumps({"time": datetime.now(timezone.utc).isoformat(), "operation": args.action,
                          "result": "failed", "error_id": uuid.uuid4().hex}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
