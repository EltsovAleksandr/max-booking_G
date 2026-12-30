"""Closed staging entrypoint. Existing business routes and MAX auth are unchanged."""
from __future__ import annotations

import argparse
import json
import os
import re
import signal
import sqlite3
import sys
import time
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping
from urllib.parse import urlsplit
from urllib.request import urlopen


class ConfigError(ValueError):
    """Contains only the name of the invalid setting, never its value."""


def validate(env: Mapping[str, str], *, polling: bool = False) -> Path:
    def require(condition: bool, key: str) -> None:
        if not condition:
            raise ConfigError(f"Invalid or missing staging setting: {key}")

    require(env.get("STAGING_ENV") == "staging", "STAGING_ENV")
    require(env.get("ALLOW_DEBUG_LOGIN", "0") == "0", "ALLOW_DEBUG_LOGIN")
    require(env.get("BOOKING_DESKTOP_PREVIEW", "0") == "0", "BOOKING_DESKTOP_PREVIEW")
    require(bool(re.fullmatch(r"[0-9a-fA-F]{64}", env.get("SESSION_SECRET", "")))
            and len(set(env.get("SESSION_SECRET", ""))) >= 8, "SESSION_SECRET")
    try:
        parts = urlsplit(env.get("MINIAPP_URL", ""))
        valid_url = (parts.scheme == "https" and bool(parts.hostname) and
                     not parts.username and not parts.password and not parts.fragment and
                     not parts.query and (parts.port is None or 0 < parts.port < 65536))
    except ValueError:
        valid_url = False
    require(valid_url, "MINIAPP_URL")
    path = Path(env.get("BOOKING_DB", ""))
    require(path.is_absolute() and path.suffix == ".sqlite3", "BOOKING_DB")
    require(path.parent.is_dir() and os.access(path.parent, os.W_OK | os.X_OK), "BOOKING_DB directory")
    require(not path.is_symlink() and (not path.exists() or path.is_file()), "BOOKING_DB file")
    require(not path.exists() or os.access(path, os.R_OK | os.W_OK), "BOOKING_DB file access")
    enabled = env.get("STAGING_BOT_ENABLED", "0")
    require(enabled in {"0", "1"}, "STAGING_BOT_ENABLED")
    require(env.get("MAX_BOT_API_URL", "https://platform-api.max.ru") == "https://platform-api.max.ru",
            "MAX_BOT_API_URL")
    if polling:
        require(enabled == "1", "STAGING_BOT_ENABLED")
        token = env.get("BOT_TOKEN", "")
        require(bool(token) and token == token.strip(), "BOT_TOKEN")
    return path


def emit(service: str, operation: str, *, level: str = "INFO", **safe: object) -> None:
    # Call sites pass only generated IDs, numeric status/duration and fixed labels.
    print(json.dumps({"time": datetime.now(timezone.utc).isoformat(), "level": level,
                      "service": service, "operation": operation, **safe}), flush=True)


def ready(path: Path) -> bool:
    # mode=rw is intentionally not rwc: do not recreate missing database at runtime.
    try:
        if not path.is_file() or not os.access(path, os.R_OK | os.W_OK):
            return False
        if not os.access(path.parent, os.W_OK | os.X_OK):
            return False
        with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=1)) as db:
            try:
                db.execute("BEGIN IMMEDIATE")
                db.execute("SELECT id FROM slots LIMIT 1").fetchall()
                return True
            finally:
                db.rollback()
    except (OSError, sqlite3.Error, ValueError):
        return False


class StagingApp:
    """ASGI wrapper with separate readiness and secret-free request records."""
    def __init__(self, app, path: Path):
        self.app = app
        self.path = path

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        req_id = uuid.uuid4().hex
        started = time.monotonic()
        code = 500
        response_started = False
        path = scope.get("path", "")
        operation = ("liveness" if path == "/live" else "readiness" if path == "/ready"
                     else "api" if path.startswith("/api/") else "http")

        async def wrapped_send(message):
            nonlocal code, response_started
            if message["type"] == "http.response.start":
                code = message["status"]
                response_started = True
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() != b"x-request-id"]
                message = {**message, "headers": headers + [(b"x-request-id", req_id.encode())]}
            await send(message)

        async def respond(status: int, value: str):
            await wrapped_send({"type": "http.response.start", "status": status,
                                "headers": [(b"content-type", b"application/json"),
                                            (b"cache-control", b"no-store")]})
            await wrapped_send({"type": "http.response.body", "body": json.dumps({"status": value}).encode()})

        try:
            if path == "/live":
                await respond(200, "ok")
            elif path in {"/ready", "/health"}:
                from asyncio import to_thread
                ok = await to_thread(ready, self.path)
                await respond(200 if ok else 503, "ok" if ok else "unavailable")
            elif path == "/desktop" or path.startswith("/desktop/") or path in {"/docs", "/redoc", "/openapi.json"}:
                await respond(404, "not_found")
            else:
                await self.app(scope, receive, wrapped_send)
        except Exception:
            # No exception text, URLs, request/response data or client IDs in logs.
            emit("backend", "request_error", level="ERROR", request_id=req_id, error_id=req_id)
            if not response_started:
                await respond(500, "error")
            # Existing MVP is not a streaming application. After response-start the
            # status cannot be changed; client may observe an incomplete response.
        finally:
            emit("backend", operation, request_id=req_id, status=code,
                 duration_ms=round((time.monotonic() - started) * 1000, 3))


def poll() -> None:
    import fcntl
    path = validate(os.environ, polling=True)
    # All replicas using the same volume must contend on this file. Keep its inode
    # across invocations; removing a held lock could allow a second instance.
    lock_path = path.parent / ".polling.lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ConfigError("Another staging polling process holds the volume lock") from None
        _poll_loop()


def _poll_loop() -> None:
    # Before import, validate twice (including token and explicit opt-in). The business
    # handlers are unchanged; only the polling process lifecycle/logging are adapted.
    validate(os.environ, polling=True)
    from bot.bot import MaxBotClient, process_update
    from backend.database import SessionLocal
    stopped = False

    def stop(_signum, _frame):
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    bot = MaxBotClient(os.environ["BOT_TOKEN"])
    marker = None
    emit("bot", "started")
    try:
        while not stopped:
            try:
                response = bot.get_updates(marker)
                marker = response.get("marker", marker)
                for update in response.get("updates", []):
                    if stopped:
                        break
                    with SessionLocal() as db:
                        process_update(bot, update, db)
            except Exception:
                emit("bot", "poll_error", level="ERROR", error_id=uuid.uuid4().hex)
                if not stopped:
                    time.sleep(3)
    finally:
        bot.http.close()
        emit("bot", "stopped")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["serve", "poll", "healthcheck", "check"])
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    try:
        path = validate(os.environ, polling=args.action == "poll")
        if args.action == "check":
            return 0
        if args.action == "healthcheck":
            with urlopen("http://127.0.0.1:8000/ready", timeout=3) as response:
                return 0 if response.status == 200 else 1
        if args.action == "poll":
            poll()
            return 0
        # Load from validated environment only, before models initialize schema/auth.
        from backend.main import app
        import uvicorn
        # Avoid verbose HTTP/exception diagnostics which can include private details.
        uvicorn.run(StagingApp(app, path), host=args.host, port=args.port,
                    workers=1, proxy_headers=False, access_log=False, log_level="critical")
        return 0
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except Exception:
        emit("staging", "startup_or_check_failed", level="ERROR", error_id=uuid.uuid4().hex)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
