"""Opt-in checks, never mutate an existing account schema."""

import os
import unittest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from experiments.postgres213.guard import APP, MIGRATOR, engine, GuardError
from experiments.account214.guard import auth_engine, auth_target, HEAD


class Config(unittest.TestCase):
    def test_explicit_opt_in(self):
        with self.assertRaises(GuardError):
            auth_target({})


@unittest.skipUnless(
    os.getenv("TP214_LIVE") == "1", "Explicit account live flag required"
)
class Storage(unittest.TestCase):
    def test_permissions(self):
        auth = auth_engine()
        app = engine(APP)
        mg = engine(MIGRATOR)
        t = auth._tp214_target
        s = f'"{t.schema}"'
        try:
            with mg.connect() as c:
                self.assertEqual(
                    c.execute(
                        text(f"SELECT version_num FROM {s}.alembic_version_213")
                    ).scalar_one(),
                    HEAD,
                )
            with auth.connect() as c:
                self.assertEqual(
                    c.execute(text("SELECT current_user")).scalar_one(), "tp214_auth"
                )
                self.assertFalse(
                    c.execute(
                        text("SELECT has_schema_privilege(current_user,:s,'CREATE')"),
                        {"s": t.schema},
                    ).scalar_one()
                )
                self.assertEqual(
                    c.execute(
                        text(f"SELECT count(*) FROM {s}.account_factor_material")
                    ).scalar_one(),
                    0,
                )
            for eng, statement in [
                (app, f"SELECT * FROM {s}.account_factor_material"),
                (app, f"SELECT * FROM {s}.profile_sessions"),
                (auth, f"CREATE TABLE {s}.forbidden(id int)"),
                (auth, f"UPDATE {s}.bookings SET status=status WHERE false"),
                (auth, f"DELETE FROM {s}.account_audit WHERE false"),
                (auth, f"SELECT display_name FROM {s}.user_profiles"),
                (auth, f"SELECT external_user_id FROM {s}.channel_links"),
                (auth, f"SELECT name FROM {s}.organizations"),
                (auth, f"UPDATE {s}.security_factors SET revoked_at=now() WHERE false"),
                (auth, f"UPDATE {s}.profile_sessions SET expires_at=now() WHERE false"),
                (
                    auth,
                    f"UPDATE {s}.account_factor_material SET encrypted_secret=decode('00','hex') WHERE false",
                ),
            ]:
                with self.assertRaises(DBAPIError) as err:
                    with eng.begin() as c:
                        c.execute(text(statement))
                self.assertEqual(err.exception.orig.sqlstate, "42501")
        finally:
            auth.dispose()
            app.dispose()
            mg.dispose()
