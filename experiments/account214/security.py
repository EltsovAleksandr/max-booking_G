"""Local-only account service. All operations use server identity and profile locks.

No network provider, production session, role assignment or total-loss recovery path.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pyotp
from cryptography.fernet import Fernet
from sqlalchemy import text
from experiments.postgres213.guard import APP, engine
from experiments.account214.guard import auth_engine


class Denied(Exception):
    """Only fixed safe codes; never interpolate request data or credentials."""

    def __init__(self, code="denied", status=403):
        super().__init__(code)
        self.code, self.status = code, status


def require(ok, code="denied", status=403):
    if not ok:
        raise Denied(code, status)


def op_id(value):
    require(isinstance(value, (str, UUID)), "invalid_operation", 422)
    try:
        return UUID(str(value))
    except ValueError:
        raise Denied("invalid_operation", 422) from None


def aware(now):
    require(
        isinstance(now, datetime) and now.utcoffset() is not None, "invalid_clock", 503
    )
    return now.astimezone(UTC)


@dataclass(frozen=True)
class Rules:
    session: timedelta = timedelta(hours=1)
    request: timedelta = timedelta(minutes=2)
    step: timedelta = timedelta(minutes=5)

    def __post_init__(self):
        if any(
            type(x) is not timedelta or x <= timedelta(0)
            for x in (self.session, self.request, self.step)
        ):
            raise ValueError("Positive experimental periods required")


@dataclass(frozen=True)
class Principal:
    profile: int
    link: int


@dataclass(frozen=True)
class Issued:
    id: int
    token: str = field(repr=False)


@dataclass(frozen=True)
class Ticket:
    public_id: UUID
    token: str = field(repr=False)


class Vault:
    def __init__(self, key):
        self._fernet = Fernet(key.encode())
        self._mac = hmac.new(
            base64.urlsafe_b64decode(key), b"timepolis-214-hmac", hashlib.sha256
        ).digest()

    def digest(self, domain, value):
        return hmac.new(
            self._mac, domain.encode() + b"\0" + value.encode(), hashlib.sha256
        ).digest()

    def derive(self, domain, value):
        return base64.urlsafe_b64encode(self.digest(domain, value)).decode().rstrip("=")

    def encrypt(self, secret):
        return self._fernet.encrypt(secret.encode())

    def decrypt(self, ciphertext):
        return self._fernet.decrypt(bytes(ciphertext)).decode()


class SyntheticProvider:
    """Only test fixture can register opaque credentials. HTTP never supplies IDs."""

    def __init__(self, vault):
        self.vault = vault
        self._principals = {}

    def register(self, principal: Principal):
        credential = secrets.token_urlsafe(32)
        self._principals[self.vault.digest("provider", credential)] = principal
        return credential

    def verified(self, credential):
        require(
            isinstance(credential, str) and len(credential) <= 200,
            "invalid_primary",
            401,
        )
        p = self._principals.get(self.vault.digest("provider", credential))
        require(p is not None, "invalid_primary", 401)
        return p


class Account:
    def __init__(
        self,
        provider,
        *,
        vault=None,
        clock=None,
        rules=Rules(),
        db=None,
        app=None,
        fault=None,
    ):
        self.vault = vault or Vault(os.environ["TP214_KEY"])
        self.provider = provider
        self.db = db or auth_engine()
        require(hasattr(self.db, "_tp214_target"), "unverified_engine")
        self.app = app or engine(APP)
        require(
            self.app._tp213_target.schema == self.db._tp214_target.schema
            and self.app._tp213_target.instance == self.db._tp214_target.instance,
            "wrong_schema",
        )
        self.s = f'"{self.db._tp214_target.schema}"'
        self.clock = clock or (lambda: datetime.now(UTC))
        self.rules = rules
        self.fault = fault or (lambda: None)  # test-only injection in same transaction

    def q(self, c, stmt, **params):
        return c.execute(text(stmt.replace("S.", self.s + ".")), params)

    def one(self, c, stmt, **params):
        return self.q(c, stmt, **params).mappings().one_or_none()

    def now(self):
        return aware(self.clock())

    def lock_profiles(self, c, *ids, write=True):
        ids = sorted(set(ids))
        require(all(type(x) is int and x > 0 for x in ids), "invalid_principal", 401)
        rows = self.q(
            c,
            "SELECT id,is_active FROM S.user_profiles WHERE id=ANY(:ids) ORDER BY id FOR "
            + ("UPDATE" if write else "SHARE"),
            ids=ids,
        ).all()
        require(len(rows) == len(ids), "denied", 401)
        return dict(rows)

    def primary(self, c, p, *, blocked=False):
        states = self.lock_profiles(c, p.profile)
        require(states[p.profile] or blocked, "profile_blocked", 401)
        link = self.one(
            c,
            "SELECT id,channel FROM S.channel_links WHERE id=:l AND profile_id=:p AND is_active AND verified_at IS NOT NULL FOR SHARE",
            p=p.profile,
            l=p.link,
        )
        require(link is not None, "invalid_primary", 401)
        return states[p.profile]

    def session_row(self, c, token):
        require(isinstance(token, str) and len(token) <= 200, "login_required", 401)
        row = self.one(
            c,
            "SELECT id,profile_id FROM S.profile_sessions WHERE token_digest=:d",
            d=self.vault.digest("session-store", token),
        )
        require(row is not None, "login_required", 401)
        return row

    def session(self, c, token, now, *, write=True, extra=()):
        row = self.session_row(c, token)
        states = self.lock_profiles(c, row["profile_id"], *extra, write=write)
        require(states[row["profile_id"]], "login_required", 401)
        return self.checked_session(c, row["profile_id"], row["id"], now)

    def checked_session(self, c, p, sid, now):
        row = self.one(
            c,
            """SELECT s.id,s.profile_id,s.link_id,s.device_label,s.issued_at,s.expires_at,s.second_factor_at,s.second_factor_kind
             FROM S.profile_sessions s JOIN S.channel_links l ON l.id=s.link_id AND l.profile_id=s.profile_id
             JOIN S.user_profiles p ON p.id=s.profile_id WHERE s.id=:sid AND s.profile_id=:p AND p.is_active
             AND l.is_active AND l.verified_at IS NOT NULL AND l.verified_at<=s.issued_at
             AND s.revoked_at IS NULL AND s.issued_at<=:now AND s.expires_at>:now""",
            sid=sid,
            p=p,
            now=now,
        )
        require(row is not None, "login_required", 401)
        return row

    def privileged(self, c, p):
        return bool(
            self.q(
                c,
                """SELECT EXISTS(SELECT FROM S.organization_owners o JOIN S.organizations g ON g.id=o.organization_id
                 WHERE o.profile_id=:p AND o.is_active AND g.is_active) OR EXISTS(SELECT FROM S.account_platform_roles WHERE profile_id=:p AND active AND role IN ('superadmin','reviewer'))""",
                p=p,
            ).scalar_one()
        )

    def mfa_session(self, s):
        require(
            s["second_factor_kind"] in ("totp", "recovery_code"),
            "second_factor_required",
            403,
        )

    def actor_is(self, c, p, role):
        return bool(
            self.q(
                c,
                "SELECT EXISTS(SELECT FROM S.account_platform_roles WHERE profile_id=:p AND role=:r AND active)",
                p=p,
                r=role,
            ).scalar_one()
        )

    def check_totp(self, c, p, code, now):
        require(
            isinstance(code, str) and re.fullmatch(r"[0-9]{6}", code) is not None,
            "factor_required",
            401,
        )
        row = self.one(
            c,
            """SELECT f.id,m.encrypted_secret,m.last_counter FROM S.security_factors f JOIN S.account_factor_material m ON m.factor_id=f.id
               WHERE f.profile_id=:p AND f.kind='totp' AND f.verified_at<=:now AND f.revoked_at IS NULL ORDER BY f.id DESC LIMIT 1 FOR UPDATE OF m""",
            p=p,
            now=now,
        )
        require(row is not None, "factor_required", 401)
        counter = int(now.timestamp()) // 30
        try:
            ok = pyotp.TOTP(self.vault.decrypt(row["encrypted_secret"])).verify(
                code, for_time=now, valid_window=0
            )
        except Exception:
            raise Denied("factor_unavailable", 503) from None
        require(ok and counter > row["last_counter"], "factor_invalid_or_used", 401)
        self.q(
            c,
            "UPDATE S.account_factor_material SET last_counter=:counter WHERE factor_id=:id",
            counter=counter,
            id=row["id"],
        )
        return "totp"

    def consume_code(self, c, p, code, now):
        require(isinstance(code, str) and len(code) <= 200, "factor_required", 401)
        row = self.one(
            c,
            """SELECT c.set_id,c.ordinal FROM S.recovery_codes c JOIN S.recovery_code_sets s ON s.id=c.set_id
           WHERE s.profile_id=:p AND s.revoked_at IS NULL AND s.issued_at<=:now AND c.used_at IS NULL AND c.code_digest=:d FOR UPDATE OF c""",
            p=p,
            d=self.vault.digest("backup-code", code),
            now=now,
        )
        require(row is not None, "factor_invalid_or_used", 401)
        self.q(
            c,
            "UPDATE S.recovery_codes SET used_at=:now WHERE set_id=:s AND ordinal=:o",
            now=now,
            s=row["set_id"],
            o=row["ordinal"],
        )
        return "recovery_code"

    def factor(self, c, p, otp, backup, now, *, required):
        require(not (otp and backup), "choose_one_factor", 422)
        if otp:
            return self.check_totp(c, p, otp, now)
        if backup:
            return self.consume_code(c, p, backup, now)
        require(not required, "second_factor_required", 401)
        return None

    def fingerprint(self, kind, values):
        return self.vault.digest(
            "operation",
            kind
            + "\0"
            + json.dumps(values, sort_keys=True, separators=(",", ":"), default=str),
        )

    def replay(self, c, p, operation, kind, values):
        op = op_id(operation)
        r = self.one(
            c,
            "SELECT kind,fingerprint,result FROM S.account_actions WHERE profile_id=:p AND operation_id=:op",
            p=p,
            op=op,
        )
        if r:
            require(
                r["kind"] == kind
                and hmac.compare_digest(
                    bytes(r["fingerprint"]), self.fingerprint(kind, values)
                ),
                "operation_conflict",
                409,
            )
            return r["result"]
        return None

    def record(self, c, p, operation, kind, values, result):
        self.q(
            c,
            "INSERT INTO S.account_actions VALUES(:p,:op,:kind,:fp,CAST(:result AS jsonb))",
            p=p,
            op=op_id(operation),
            kind=kind,
            fp=self.fingerprint(kind, values),
            result=json.dumps(result, default=str),
        )

    def audit(self, c, owner, actor, action, obj, op, now, *, notice=False):
        aid = self.q(
            c,
            "INSERT INTO S.account_audit(owner_id,actor_id,action,object_id,occurred_at,operation_id) VALUES(:owner,:actor,:a,:obj,:now,:op) RETURNING id",
            owner=owner,
            actor=actor,
            a=action,
            obj=str(obj),
            now=now,
            op=op_id(op),
        ).scalar_one()
        if notice:
            self.q(
                c,
                "INSERT INTO S.account_outbox VALUES(:aid,:p,:kind)",
                aid=aid,
                p=owner,
                kind=action,
            )
        return aid

    @staticmethod
    def label(value):
        # Fixed, non-sensitive synthetic device labels; not device fingerprinting.
        require(
            value in ("Desktop", "Mobile", "Tablet", "Recovery", "Test device"),
            "invalid_device",
            422,
        )
        return value

    def token_for(self, p, operation, kind):
        return self.vault.derive("session-issue", f"{p}:{op_id(operation)}:{kind}")

    def issue(self, c, p, link, device, method, op, kind, now):
        token = self.token_for(p, op, kind)
        sid = self.q(
            c,
            """INSERT INTO S.profile_sessions(profile_id,link_id,token_digest,device_label,issued_at,expires_at,second_factor_at,second_factor_kind)
                 VALUES(:p,:l,:d,:device,:now,:expires,:mfa_at,:mfa) RETURNING id""",
            p=p,
            l=link,
            d=self.vault.digest("session-store", token),
            device=device,
            now=now,
            expires=now + self.rules.session,
            mfa_at=now if method else None,
            mfa=method,
        ).scalar_one()
        self.q(
            c,
            "INSERT INTO S.login_events(profile_id,occurred_at,kind,device_label) VALUES(:p,:now,'login',:device)",
            p=p,
            now=now,
            device=device,
        )
        self.audit(c, p, p, "login", sid, op, now, notice=True)
        return Issued(sid, token)

    def login(self, credential, device, operation, *, otp=None, backup=None):
        p = self.provider.verified(credential)
        device = self.label(device)
        values = (p.link, device, otp, backup)
        with self.db.begin() as c:
            self.primary(c, p)
            now = self.now()
            prior = self.replay(c, p.profile, operation, "login", values)
            if prior:
                self.checked_session(c, p.profile, prior["session"], now)
                return Issued(
                    prior["session"], self.token_for(p.profile, operation, "login")
                )
            method = self.factor(
                c, p.profile, otp, backup, now, required=self.privileged(c, p.profile)
            )
            issued = self.issue(
                c, p.profile, p.link, device, method, operation, "login", now
            )
            self.record(
                c, p.profile, operation, "login", values, {"session": issued.id}
            )
            return issued

    def recover_known(self, credential, operation, *, otp=None, backup=None):
        p = self.provider.verified(credential)
        values = (p.link, otp, backup)
        with self.db.begin() as c:
            active = self.primary(c, p, blocked=True)
            now = self.now()
            if self.replay(c, p.profile, operation, "recover_known", values):
                return
            require(not active, "not_blocked", 409)
            self.factor(c, p.profile, otp, backup, now, required=True)
            self.q(
                c, "UPDATE S.user_profiles SET is_active=true WHERE id=:p", p=p.profile
            )
            self.audit(
                c,
                p.profile,
                p.profile,
                "recover_known",
                p.profile,
                operation,
                now,
                notice=True,
            )
            self.record(
                c, p.profile, operation, "recover_known", values, {"recovered": True}
            )
            # Never issue a session or change memberships.

    def request_login(self, credential, device, operation):
        p = self.provider.verified(credential)
        device = self.label(device)
        values = (p.link, device)
        ticket = self.vault.derive("ticket-issue", f"{p.profile}:{op_id(operation)}")
        digest = self.vault.digest("ticket-store", ticket)
        with self.db.begin() as c:
            self.primary(c, p)
            now = self.now()
            prior = self.replay(c, p.profile, operation, "request_login", values)
            if prior:
                r = self.ticket_row(c, digest)
                require(
                    r
                    and r["revoked_at"] is None
                    and r["consumed_at"] is None
                    and r["expires_at"] > now,
                    "request_inactive",
                    409,
                )
                return Ticket(UUID(prior["public_id"]), ticket)
            request = self.q(
                c,
                """INSERT INTO S.login_requests(request_digest,profile_id,issued_at,expires_at) VALUES(:d,:p,:now,:exp) RETURNING id""",
                d=digest,
                p=p.profile,
                now=now,
                exp=now + self.rules.request,
            ).scalar_one()
            public = uuid4()
            self.q(
                c,
                "INSERT INTO S.account_request_details(request_id,public_id,link_id,device_label) VALUES(:id,:pub,:link,:device)",
                id=request,
                pub=public,
                link=p.link,
                device=device,
            )
            self.audit(c, p.profile, p.profile, "request_login", public, operation, now)
            self.record(
                c,
                p.profile,
                operation,
                "request_login",
                values,
                {"public_id": str(public)},
            )
            return Ticket(public, ticket)

    def ticket_row(self, c, digest):
        return self.one(
            c,
            """SELECT r.*,d.public_id,d.link_id,d.device_label,d.redeemed_session FROM S.login_requests r
               JOIN S.account_request_details d ON d.request_id=r.id WHERE r.request_digest=:d""",
            d=digest,
        )

    def redeem(self, ticket, operation, *, otp=None, backup=None):
        require(isinstance(ticket, str) and len(ticket) <= 200, "request_inactive", 401)
        digest = self.vault.digest("ticket-store", ticket)
        with self.db.begin() as c:
            r = self.ticket_row(c, digest)
            require(r is not None, "request_inactive", 401)
            p = r["profile_id"]
            self.primary(c, Principal(p, r["link_id"]))
            now = self.now()
            r = self.ticket_row(c, digest)
            require(
                r["revoked_at"] is None and r["expires_at"] > now,
                "request_inactive",
                401,
            )
            require(r["approved_at"] is not None, "request_pending", 409)
            values = (str(r["public_id"]), otp, backup)
            prior = self.replay(c, p, operation, "redeem", values)
            if prior:
                require(
                    r["redeemed_session"] == prior["session"], "request_inactive", 401
                )
                self.checked_session(c, p, prior["session"], now)
                return Issued(prior["session"], self.token_for(p, operation, "redeem"))
            require(r["consumed_at"] is None, "request_inactive", 401)
            self.checked_session(c, p, r["approved_session_id"], now)
            method = self.factor(c, p, otp, backup, now, required=self.privileged(c, p))
            issued = self.issue(
                c, p, r["link_id"], r["device_label"], method, operation, "redeem", now
            )
            self.q(
                c,
                "UPDATE S.login_requests SET consumed_at=:now WHERE id=:id",
                now=now,
                id=r["id"],
            )
            self.q(
                c,
                "UPDATE S.account_request_details SET redeemed_session=:sid WHERE request_id=:id",
                sid=issued.id,
                id=r["id"],
            )
            self.record(c, p, operation, "redeem", values, {"session": issued.id})
            return issued

    ACTIONS = frozenset(
        {
            "approve",
            "reject",
            "block",
            "revoke_all",
            "revoke_session",
            "issue_codes",
            "unlink",
            "recovery_invite",
            "recovery_accept",
            "recovery_remove",
            "recovery_arm",
            "recovery_open",
            "recovery_approve",
            "recovery_attest",
            "recovery_stop",
            "recovery_refer",
        }
    )

    def step(self, token, action, target, operation, otp=None, *, backup=None):
        require(
            action in self.ACTIONS
            and isinstance(target, str)
            and len(target) <= 200
            and re.fullmatch(r"[0-9a-f,:-]*", target) is not None,
            "invalid_action",
            422,
        )
        with self.db.begin() as c:
            now = self.now()
            s = self.session(c, token, now)
            p = s["profile_id"]
            now = self.now()
            self.checked_session(c, p, s["id"], now)
            values = (s["id"], action, target, otp, backup)
            prior = self.replay(c, p, operation, "stepup", values)
            if prior:
                return UUID(prior["proof"])
            self.factor(c, p, otp, backup, now, required=True)
            proof = uuid4()
            self.q(
                c,
                """INSERT INTO S.account_stepups(id,profile_id,session_id,action,target,verified_at,expires_at) VALUES(:id,:p,:sid,:a,:t,:now,:exp)""",
                id=proof,
                p=p,
                sid=s["id"],
                a=action,
                t=target,
                now=now,
                exp=now + self.rules.step,
            )
            self.record(c, p, operation, "stepup", values, {"proof": str(proof)})
            return proof

    def authorize_step(self, c, s, proof, action, target, now):
        try:
            proof = op_id(proof)
        except Denied:
            raise Denied("confirm_again", 403) from None
        self.mfa_session(s)
        row = self.one(
            c,
            """SELECT verified_at FROM S.account_stepups WHERE id=:id AND profile_id=:p AND session_id=:sid AND action=:a AND target=:t AND used_at IS NULL AND verified_at<=:now AND expires_at>:now FOR UPDATE""",
            id=proof,
            p=s["profile_id"],
            sid=s["id"],
            a=action,
            t=target,
            now=now,
        )
        require(row is not None, "confirm_again", 403)
        self.q(
            c,
            "UPDATE S.account_stepups SET used_at=:now WHERE id=:id",
            now=now,
            id=proof,
        )
        return row["verified_at"]

    def act(self, token, action, target, proof, operation):
        require(
            action in self.ACTIONS and not action.startswith("recovery_"),
            "invalid_action",
            422,
        )
        require(isinstance(target, str), "invalid_action", 422)
        with self.db.begin() as c:
            now = self.now()
            s = self.session(c, token, now)
            p = s["profile_id"]
            now = self.now()
            s = self.checked_session(c, p, s["id"], now)
            values = (s["id"], action, target, str(proof))
            prior = self.replay(c, p, operation, "act", values)
            if prior:
                return {**prior, "replayed": True}
            self.authorize_step(c, s, proof, action, target, now)
            result = {"done": True}
            raw = None
            if action in ("approve", "reject"):
                r = self.one(
                    c,
                    """SELECT r.id,d.public_id FROM S.login_requests r JOIN S.account_request_details d ON d.request_id=r.id
                  JOIN S.channel_links l ON l.id=d.link_id AND l.profile_id=r.profile_id
                  WHERE d.public_id=:pub AND r.profile_id=:p AND r.revoked_at IS NULL AND r.consumed_at IS NULL AND r.approved_at IS NULL AND r.expires_at>:now AND l.is_active AND l.verified_at IS NOT NULL""",
                    pub=op_id(target),
                    p=p,
                    now=now,
                )
                require(r is not None, "request_inactive", 409)
                if action == "approve":
                    self.q(
                        c,
                        "UPDATE S.login_requests SET approved_at=:now,approved_profile_id=:p,approved_session_id=:sid WHERE id=:r",
                        now=now,
                        p=p,
                        sid=s["id"],
                        r=r["id"],
                    )
                else:
                    self.q(
                        c,
                        "UPDATE S.login_requests SET revoked_at=:now WHERE id=:r",
                        now=now,
                        r=r["id"],
                    )
            elif action in ("block", "revoke_all"):
                require(target == "", "invalid_action", 422)
                self.revoke_all(c, p, now)
                if action == "block":
                    self.q(
                        c, "UPDATE S.user_profiles SET is_active=false WHERE id=:p", p=p
                    )
                    self.q(
                        c,
                        "UPDATE S.calendar_subscription_handles SET revoked_at=greatest(issued_at,:now) WHERE profile_id=:p AND revoked_at IS NULL",
                        p=p,
                        now=now,
                    )
            elif action == "revoke_session":
                require(target.isdigit(), "invalid_action", 422)
                sid = int(target)
                require(
                    self.q(
                        c,
                        "UPDATE S.profile_sessions SET revoked_at=greatest(issued_at,:now) WHERE profile_id=:p AND id=:sid AND revoked_at IS NULL",
                        p=p,
                        sid=sid,
                        now=now,
                    ).rowcount
                    == 1,
                    "session_inactive",
                    409,
                )
            elif action == "unlink":
                require(target.isdigit(), "invalid_action", 422)
                lid = int(target)
                # Trigger protects the last confirmed link. Explicitly revoke even unapproved requests bound to this link.
                count = self.q(
                    c,
                    "SELECT count(*) FROM S.channel_links WHERE profile_id=:p AND is_active AND verified_at IS NOT NULL",
                    p=p,
                ).scalar_one()
                require(count > 1, "last_link", 409)
                require(
                    self.q(
                        c,
                        "UPDATE S.channel_links SET is_active=false WHERE profile_id=:p AND id=:lid AND is_active",
                        p=p,
                        lid=lid,
                    ).rowcount
                    == 1,
                    "link_inactive",
                    409,
                )
                self.q(
                    c,
                    """UPDATE S.login_requests r SET revoked_at=greatest(r.issued_at,:now) FROM S.account_request_details d WHERE d.request_id=r.id AND d.link_id=:lid AND r.profile_id=:p AND r.consumed_at IS NULL AND r.revoked_at IS NULL""",
                    lid=lid,
                    p=p,
                    now=now,
                )
            elif action == "issue_codes":
                require(target == "", "invalid_action", 422)
                self.q(
                    c,
                    "UPDATE S.recovery_code_sets SET revoked_at=greatest(issued_at,:now) WHERE profile_id=:p AND revoked_at IS NULL",
                    p=p,
                    now=now,
                )
                sid = self.q(
                    c,
                    "INSERT INTO S.recovery_code_sets(profile_id,issued_at) VALUES(:p,:now) RETURNING id",
                    p=p,
                    now=now,
                ).scalar_one()
                raw = [secrets.token_urlsafe(18) for _ in range(10)]
                for i, code in enumerate(raw, 1):
                    self.q(
                        c,
                        "INSERT INTO S.recovery_codes(set_id,ordinal,code_digest) VALUES(:s,:o,:d)",
                        s=sid,
                        o=i,
                        d=self.vault.digest("backup-code", code),
                    )
                result["set_id"] = sid
            self.fault()  # rollback state and proof if an exception occurs before audit
            self.audit(
                c,
                p,
                p,
                action,
                target or p,
                operation,
                now,
                notice=action in ("block", "revoke_all", "issue_codes", "unlink"),
            )
            self.record(c, p, operation, "act", values, result)
            return result if raw is None else {**result, "codes": raw}

    def revoke_all(self, c, p, now):
        self.q(
            c,
            "UPDATE S.profile_sessions SET revoked_at=greatest(issued_at,:now) WHERE profile_id=:p AND revoked_at IS NULL",
            p=p,
            now=now,
        )
        self.q(
            c,
            "UPDATE S.login_requests SET revoked_at=greatest(issued_at,:now) WHERE profile_id=:p AND consumed_at IS NULL AND revoked_at IS NULL",
            p=p,
            now=now,
        )

    @contextmanager
    def user(self, token):
        """Hold profile SHARE across any read or core transaction: block/revoke waits.
        Core checks organization rights itself. No owner mutation exposed here.
        """
        with self.db.begin() as c:
            now = self.now()
            s = self.session(c, token, now, write=False)
            s = self.checked_session(c, s["profile_id"], s["id"], self.now())
            yield c, s

    def dashboard(self, token):
        with self.user(token) as (c, s):
            p = s["profile_id"]
            now = self.now()
            devices = [
                dict(x)
                for x in self.q(
                    c,
                    """SELECT id,device_label,issued_at,expires_at,revoked_at FROM S.profile_sessions WHERE profile_id=:p ORDER BY id""",
                    p=p,
                ).mappings()
            ]
            history = [
                dict(x)
                for x in self.q(
                    c,
                    "SELECT occurred_at,kind,device_label,approximate_location FROM S.login_events WHERE profile_id=:p ORDER BY id DESC LIMIT 50",
                    p=p,
                ).mappings()
            ]
            requests = [
                dict(x)
                for x in self.q(
                    c,
                    """SELECT d.public_id,d.device_label,r.expires_at FROM S.login_requests r JOIN S.account_request_details d ON d.request_id=r.id WHERE r.profile_id=:p AND r.revoked_at IS NULL AND r.consumed_at IS NULL AND r.approved_at IS NULL AND r.expires_at>:now""",
                    p=p,
                    now=now,
                ).mappings()
            ]
            links = [
                dict(x)
                for x in self.q(
                    c,
                    "SELECT id,channel,is_active,verified_at FROM S.channel_links WHERE profile_id=:p",
                    p=p,
                ).mappings()
            ]
            remaining = self.q(
                c,
                """SELECT count(*) FROM S.recovery_codes c JOIN S.recovery_code_sets z ON z.id=c.set_id WHERE z.profile_id=:p AND z.revoked_at IS NULL AND c.used_at IS NULL""",
                p=p,
            ).scalar_one()
            roles = [
                dict(x)
                for x in self.q(
                    c,
                    """SELECT o.organization_id,'owner' AS role FROM S.organization_owners o JOIN S.organizations g ON g.id=o.organization_id WHERE profile_id=:p AND o.is_active AND g.is_active UNION ALL SELECT e.organization_id,'employee' FROM S.employees e JOIN S.organizations g ON g.id=e.organization_id WHERE profile_id=:p AND e.is_active AND g.is_active""",
                    p=p,
                ).mappings()
            ]
            return {
                "profile": p,
                "session": s["id"],
                "mfa": s["second_factor_at"] is not None,
                "devices": devices,
                "history": history,
                "requests": requests,
                "links": links,
                "codes_remaining": remaining,
                "roles": roles,
                "platform": self.actor_is(c, p, "superadmin"),
            }

    def owner_check(self, token, org):
        with self.user(token) as (c, s):
            self.mfa_session(s)
            require(
                self.q(
                    c,
                    """SELECT EXISTS(SELECT FROM S.organization_owners o JOIN S.organizations g ON g.id=o.organization_id WHERE o.profile_id=:p AND o.organization_id=:org AND o.is_active AND g.is_active)""",
                    p=s["profile_id"],
                    org=org,
                ).scalar_one(),
                "denied",
                403,
            )
            return True

    def platform_check(self, token):
        with self.user(token) as (c, s):
            self.mfa_session(s)
            require(self.actor_is(c, s["profile_id"], "superadmin"), "denied", 403)
            return True
