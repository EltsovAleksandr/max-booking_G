"""Loopback-only synthetic booking core preview. Never starts the SQLite app."""

from __future__ import annotations

import argparse
import os
import secrets
from datetime import UTC, datetime
from pathlib import Path
from typing import Callable

import uvicorn
from fastapi.responses import FileResponse
from sqlalchemy import insert, select
from starlette.middleware.trustedhost import TrustedHostMiddleware
from backend.booking_core import schema as m
from backend.booking_core.api import create_app
from backend.booking_core.audit_database import (
    create_test_schema,
    test_engine,
    verify_existing_test_schema,
)
from backend.booking_core.service import BookingCore, ident

ROOT = Path(__file__).resolve().parents[1]
ROLES = {
    "owner": "Владелец (тест)",
    "customer": "Клиент (тест)",
    "master": "Мастер (тест)",
}


def preview(engine, clock: Callable[[], datetime] | None = None):
    """Only for an already provisioned isolated test schema. Returns runtime credentials."""
    if (
        os.environ.get("BOOKING_CORE_PREVIEW") != "1"
        or os.environ.get("BOOKING_CORE_TESTS") != "1"
    ):
        raise ValueError("Explicit local preview and test flags required")
    with engine.begin() as c:
        identities = dict(
            c.execute(
                select(m.channels.c.external_user_id, m.channels.c.profile_id).where(
                    m.channels.c.channel == "core-preview"
                )
            ).all()
        )
        if not identities:
            for role, name in ROLES.items():
                profile = ident(c, m.profiles, display_name=name)
                c.execute(
                    insert(m.channels).values(
                        profile_id=profile,
                        channel="core-preview",
                        external_user_id=role,
                    )
                )
                identities[role] = profile
        if set(identities) != set(ROLES):
            raise ValueError("Unexpected synthetic identities")
    credentials = {role: secrets.token_urlsafe(32) for role in ROLES}
    principals = {credentials[role]: identities[role] for role in ROLES}
    proof = secrets.token_urlsafe(32)

    # Explicit, synthetic pre-approved link; not a production invitation or
    # a real account binding mechanism. No arbitrary profile ID from the UI.
    def accepted(actor, org, value):
        if actor == identities["owner"] and secrets.compare_digest(
            value.encode("utf-8"), proof.encode("utf-8")
        ):
            return identities["master"]
        return None

    app = create_app(
        BookingCore(engine),
        principals.get,
        clock or (lambda: datetime.now(UTC)),
        enabled=True,
        accepted_staff_link=accepted,
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @app.middleware("http")
    async def preview_headers(request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
        )
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.get("/")
    def index():
        return FileResponse(ROOT / "desktop/booking-core-preview.html")

    @app.get("/core-preview.js")
    def js():
        return FileResponse(
            ROOT / "desktop/booking-core-preview.js", media_type="text/javascript"
        )

    @app.get("/core-preview.css")
    def css():
        return FileResponse(
            ROOT / "desktop/booking-core-preview.css", media_type="text/css"
        )

    return app, credentials, proof


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--schema", help="Previously created isolated audit schema; omit for a new one"
    )
    parser.add_argument("--port", type=int, default=8766)
    args = parser.parse_args()
    if (
        os.environ.get("BOOKING_CORE_PREVIEW") != "1"
        or os.environ.get("BOOKING_CORE_TESTS") != "1"
    ):
        parser.error("set BOOKING_CORE_PREVIEW=1 and BOOKING_CORE_TESTS=1 explicitly")
    if args.schema:
        engine = test_engine(args.schema)
        verify_existing_test_schema(engine, args.schema)
        schema = args.schema
    else:
        engine, schema = create_test_schema()
    try:
        app, credentials, proof = preview(engine)
        print(
            f"Private synthetic preview: http://127.0.0.1:{args.port}/ ; schema={schema}",
            flush=True,
        )
        for role, credential in credentials.items():
            print(f"{ROLES[role]}: {credential}", flush=True)
        print("Synthetic pre-approved staff link: " + proof, flush=True)
        print(
            "Tokens are runtime-only; do not share screenshots of this terminal.",
            flush=True,
        )
        uvicorn.run(
            app, host="127.0.0.1", port=args.port, access_log=False, proxy_headers=False
        )
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
