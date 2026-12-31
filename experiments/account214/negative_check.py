"""Mutation controls on fresh copies and individually allocated disposable schemas."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from experiments.postgres213 import lab as pg
from experiments.account214 import lab
from experiments.account214.restore_check import load_env

CASES = (
    (
        "totp_replay",
        "experiments/account214/security.py",
        'ok and counter > row["last_counter"]',
        "ok",
        "AccountTests.test_otp_reuse_and_expiry",
    ),
    (
        "revived_session",
        "experiments/account214/security.py",
        "AND s.revoked_at IS NULL AND s.issued_at<=:now AND s.expires_at>:now",
        "AND s.issued_at<=:now AND s.expires_at>:now",
        "AccountTests.test_block_recover_preserves_history_roles",
    ),
    (
        "missing_mfa",
        "experiments/account214/security.py",
        "def owner_check(self, token, org):\n        with self.user(token) as (c, s):\n            self.mfa_session(s)",
        "def owner_check(self, token, org):\n        with self.user(token) as (c, s):\n            pass",
        "AccountTests.test_optional_client_role_promotion_no_escalation",
    ),
    (
        "ignored_delivery",
        "experiments/recovery/trusted.py",
        "and evidence.prior_channel_notified is True",
        "and True",
        "TrustedTests.test_evidence_revoked_and_no_session",
    ),
    (
        "no_rollback_probe",
        "experiments/account214/recovery.py",
        "self.fault()  # guard:",
        "pass  # guard:",
        "TrustedTests.test_recovery_atomic_rollback_and_retry_vote",
    ),
    (
        "no_login_idempotency",
        "experiments/account214/security.py",
        'prior = self.replay(c, p.profile, operation, "login", values)',
        "prior = None",
        "AccountTests.test_login_loss_of_response",
    ),
)


def run(source, output):
    root = Path(__file__).resolve().parents[2]
    output.mkdir(mode=0o700, parents=False, exist_ok=False)
    for name, file, old, new, method in CASES:
        f = pg.allocate(source, disposable=True)
        load_env(f)
        load_env(source / "account.env")
        subprocess.run(
            [
                sys.executable,
                "-m",
                "alembic",
                "-c",
                "experiments/account214/alembic.ini",
                "upgrade",
                "head",
            ],
            cwd=root,
            check=True,
        )
        lab.open_empty(source, os.environ["TP213_RUN"])
        with tempfile.TemporaryDirectory(prefix="account214-mut-", dir=output) as temp:
            repo = Path(temp) / "repo"
            shutil.copytree(
                root,
                repo,
                ignore=shutil.ignore_patterns(
                    ".git", "__pycache__", ".env", "*.sqlite3", "*.db", ".venv"
                ),
            )
            target = repo / file
            text = target.read_text()
            assert text.count(old) == 1, (name, "mutation anchor not unique")
            target.write_text(text.replace(old, new, 1))
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "unittest",
                    "-v",
                    "experiments.account214.test_security." + method,
                ],
                cwd=repo,
                env={**os.environ, "TP214_LIVE": "1"},
                capture_output=True,
                text=True,
                timeout=120,
            )
            # Defect must be observed in the intended test, not a harness/fixture failure.
            (output / (name + ".log")).write_text(result.stdout + result.stderr)
            assert (
                result.returncode != 0
                and "Ran 1 test" in result.stderr
                and "FAILED (" in result.stderr
                and ("AssertionError" in result.stderr or "Denied" in result.stderr)
            ), name
            print("DETECTED", name, flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("source", type=Path)
    p.add_argument("output", type=Path)
    a = p.parse_args()
    run(a.source, a.output)
