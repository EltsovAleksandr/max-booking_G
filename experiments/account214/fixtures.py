"""Synthetic test setup ONLY after a checked disposable namespace. No real contacts."""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import uuid4
import os
import pyotp
from sqlalchemy import text
from backend.booking_core import schema as m
from backend.booking_core.service import BookingCore, ident
from experiments.postgres213.guard import MIGRATOR, APP, engine
from experiments.account214.security import (
    Account,
    Vault,
    SyntheticProvider,
    Principal,
    Rules,
)


class Clock:
    def __init__(self, value=None):
        self.value = value or datetime.now(UTC).replace(microsecond=0)

    def __call__(self):
        return self.value

    def advance(self, seconds=31):
        self.value += timedelta(seconds=seconds)
        return self.value


@dataclass(frozen=True)
class Person:
    id: int
    link: int
    credential: str = field(repr=False)
    secret: str = field(repr=False)

    def otp(self, now):
        return pyotp.TOTP(self.secret).at(now)


class Fixture:
    def __init__(self, clock=None):
        self.clock = clock or Clock()
        self.vault = Vault(os.environ["TP214_KEY"])
        self.provider = SyntheticProvider(self.vault)
        self.a = Account(
            self.provider,
            vault=self.vault,
            clock=self.clock,
            rules=Rules(session=timedelta(hours=2)),
        )
        self.mg = engine(MIGRATOR, disposable=True)
        self.app = engine(APP, disposable=True)
        self.core = BookingCore(self.app)
        self.s = f'"{self.mg._tp213_target.schema}"'

    def close(self):
        self.mg.dispose()
        self.app.dispose()
        self.a.db.dispose()
        self.a.app.dispose()

    def q(self, stmt, **params):
        with self.mg.begin() as c:
            r = c.execute(text(stmt.replace("S.", self.s + ".")), params)
            return r.fetchall() if r.returns_rows else r.rowcount

    def person(self, role=None, channel="max"):
        secret = pyotp.random_base32()
        now = self.clock()
        with self.mg.begin() as c:
            p = ident(c, m.profiles, display_name="Synthetic profile")
            link = c.execute(
                text(
                    f"INSERT INTO {self.s}.channel_links(profile_id,channel,external_user_id,verified_at) VALUES(:p,:ch,:ext,:now) RETURNING id"
                ),
                {"p": p, "ch": channel, "ext": str(uuid4()), "now": now},
            ).scalar_one()
            f = c.execute(
                text(
                    f"INSERT INTO {self.s}.security_factors(profile_id,kind,created_at,verified_at) VALUES(:p,'totp',:now,:now) RETURNING id"
                ),
                {"p": p, "now": now},
            ).scalar_one()
            c.execute(
                text(
                    f"INSERT INTO {self.s}.account_factor_material(factor_id,encrypted_secret) VALUES(:id,:sec)"
                ),
                {"id": f, "sec": self.vault.encrypt(secret)},
            )
            if role:
                c.execute(
                    text(
                        f"INSERT INTO {self.s}.account_platform_roles VALUES(:p,:role,true)"
                    ),
                    {"p": p, "role": role},
                )
        return Person(p, link, self.provider.register(Principal(p, link)), secret)

    def secondary(self, person, channel="telegram"):
        lid = self.q(
            "INSERT INTO S.channel_links(profile_id,channel,external_user_id,verified_at) VALUES(:p,:ch,:ext,:now) RETURNING id",
            p=person.id,
            ch=channel,
            ext=str(uuid4()),
            now=self.clock(),
        )[0][0]
        return Person(
            person.id,
            lid,
            self.provider.register(Principal(person.id, lid)),
            person.secret,
        )

    def login(self, person, device="Mobile", mfa=True, operation=None):
        self.clock.advance()
        return self.a.login(
            person.credential,
            device,
            operation or uuid4(),
            otp=person.otp(self.clock()) if mfa else None,
        )

    def proof(self, person, session, action, target=""):
        self.clock.advance()
        return self.a.step(
            session.token, action, target, uuid4(), person.otp(self.clock())
        )

    def act(self, person, session, action, target="", op=None):
        return self.a.act(
            session.token,
            action,
            target,
            self.proof(person, session, action, target),
            op or uuid4(),
        )

    def business(self, owner, master):
        now = self.clock()
        start = (now + timedelta(days=2)).replace(
            hour=9, minute=0, second=0, microsecond=0
        )
        org = self.core.create_organization(owner.id, "Synthetic Studio", "UTC", now)
        staff = self.core.create_staff(
            owner.id, org, "Synthetic Master", now, master.id
        )
        svc = self.core.create_service(
            owner.id, org, "Synthetic Service", 60, 250000, now
        )
        self.core.assign(owner.id, org, staff, svc, now)
        self.core.set_weekly(
            owner.id, org, staff, [(start.isoweekday(), 480, 1080)], now
        )
        return org, staff, svc, start
