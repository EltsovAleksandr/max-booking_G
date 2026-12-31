"""Local-only FastAPI adapter, never mounted in backend.main."""

from pathlib import Path
import re
from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response
from backend.booking_core.service import BookingCore, CoreError
from experiments.account214.security import Denied, require, op_id

COOKIE = "tp214_session"
TICKET = "tp214_request"


def preview(a, recovery, business):
    require(hasattr(a.db, "_tp214_target"), "experiment_required")
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    core = BookingCore(a.app)
    org, staff, svc, start = business

    @app.middleware("http")
    async def local_only(req, call_next):
        host = req.headers.get("host", "")
        if not re.fullmatch(r"127\.0\.0\.1:[0-9]{1,5}", host) or (
            req.client and req.client.host != "127.0.0.1"
        ):
            return JSONResponse({"code": "local_only"}, 403)
        if req.method != "GET" and (
            req.headers.get("origin") != "http://" + host
            or not req.headers.get("content-type", "").startswith("application/json")
        ):
            return JSONResponse({"code": "local_only"}, 403)
        try:
            answer = await call_next(req)
        except Exception:
            answer = JSONResponse({"code": "temporary_failure"}, 503)
        answer.headers["Cache-Control"] = "no-store"
        answer.headers["Referrer-Policy"] = "no-referrer"
        answer.headers["X-Content-Type-Options"] = "nosniff"
        answer.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; form-action 'none'; base-uri 'none'"
        )
        return answer

    @app.exception_handler(Denied)
    async def denied(req, err):
        return JSONResponse({"code": err.code}, err.status)

    @app.exception_handler(CoreError)
    async def core_error(req, err):
        return JSONResponse({"code": err.code}, err.status)

    @app.exception_handler(RequestValidationError)
    async def invalid(req, err):
        return JSONResponse({"code": "invalid_request"}, 422)

    def reply(value, issued=None, ticket=None, clear=False):
        res = JSONResponse(jsonable_encoder(value))
        if issued:
            res.set_cookie(
                COOKIE,
                issued.token,
                httponly=True,
                samesite="strict",
                path="/",
                secure=False,
            )
            res.delete_cookie(TICKET, path="/")
        if ticket:
            res.set_cookie(
                TICKET,
                ticket.token,
                httponly=True,
                samesite="strict",
                path="/",
                secure=False,
            )
        if clear:
            res.delete_cookie(COOKIE, path="/")
        return res

    def body(data, required, optional=()):
        require(
            type(data) is dict
            and set(required) <= set(data) <= set(required) | set(optional),
            "invalid_request",
            422,
        )
        return data

    def token(req):
        return req.cookies.get(COOKIE)

    def factors(data):
        return {"otp": data.get("otp"), "backup": data.get("backup")}

    @app.get("/")
    def index():
        return HTMLResponse((Path(__file__).with_name("preview.html")).read_text())

    @app.get("/account.js")
    def javascript():
        return Response(
            Path(__file__).with_name("preview.js").read_text(),
            media_type="application/javascript",
        )

    @app.post("/login")
    def login(data: dict):
        data = body(data, ("credential", "device", "operation"), ("otp", "backup"))
        return reply(
            {"ok": True},
            issued=a.login(
                data["credential"], data["device"], data["operation"], **factors(data)
            ),
        )

    @app.post("/recover-known")
    def recover(data: dict):
        data = body(data, ("credential", "operation"), ("otp", "backup"))
        a.recover_known(data["credential"], data["operation"], **factors(data))
        return reply({"ok": True}, clear=True)

    @app.post("/request-login")
    def request_login(data: dict):
        data = body(data, ("credential", "device", "operation"))
        t = a.request_login(data["credential"], data["device"], data["operation"])
        return reply({"public_id": t.public_id}, ticket=t)

    @app.post("/redeem")
    def redeem(req: Request, data: dict):
        data = body(data, ("operation",), ("otp", "backup"))
        return reply(
            {"ok": True},
            issued=a.redeem(
                req.cookies.get(TICKET), data["operation"], **factors(data)
            ),
        )

    @app.post("/step")
    def step(req: Request, data: dict):
        data = body(data, ("action", "target", "operation"), ("otp", "backup"))
        return {
            "proof": str(
                a.step(
                    token(req),
                    data["action"],
                    data["target"],
                    data["operation"],
                    **factors(data),
                )
            )
        }

    @app.post("/action")
    def action(req: Request, data: dict):
        data = body(data, ("action", "target", "proof", "operation"))
        result = a.act(
            token(req), data["action"], data["target"], data["proof"], data["operation"]
        )
        return reply(result, clear=data["action"] in ("block", "revoke_all"))

    @app.get("/dashboard")
    def dashboard(req: Request):
        d = a.dashboard(token(req))
        d["trusted"] = recovery.view(token(req))
        return d

    @app.post("/trusted")
    def trusted(req: Request, data: dict):
        # Client cannot supply actor, owner, reviewer or external evidence.
        data = body(data, ("action", "arg", "proof", "operation"))
        return recovery.apply(
            token(req), data["action"], data["arg"], data["proof"], data["operation"]
        )

    @app.get("/owner-check")
    def owner_check(req: Request):
        a.owner_check(token(req), org)
        return {"ok": True}

    @app.get("/visits")
    def visits(req: Request):
        with a.user(token(req)) as (_, s):
            actor = s["profile_id"]
            visits = core.my_bookings(actor)
            for b in visits:
                b["history"] = core.booking_history(
                    actor, b["organization_id"], b["id"]
                )
            return {
                "items": visits,
                "offer": core.offer_for(actor, org, staff, svc),
                "start": start,
            }

    @app.post("/book")
    def book(req: Request, data: dict):
        data = body(data, ("operation", "offer"))
        with a.user(token(req)) as (_, s):
            return core.create_booking(
                s["profile_id"],
                org,
                staff,
                svc,
                start,
                "Synthetic booking",
                None,
                str(op_id(data["operation"])),
                a.now(),
                offer_token=data["offer"],
            )

    @app.post("/cancel")
    def cancel(req: Request, data: dict):
        data = body(data, ("operation", "id", "version"))
        require(
            type(data["id"]) is int and type(data["version"]) is int,
            "invalid_request",
            422,
        )
        with a.user(token(req)) as (_, s):
            actor = s["profile_id"]
            require(
                any(
                    b["id"] == data["id"] and b["organization_id"] == org
                    for b in core.my_bookings(actor)
                ),
                "denied",
                404,
            )
            return core.cancel(
                actor,
                org,
                data["id"],
                data["version"],
                str(op_id(data["operation"])),
                a.now(),
            )

    return app
