"""Explicit, non-destructive staging image updates/rollback. No GitHub writes."""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

from scripts.staging_docker import DockerEndpointError, LocalDocker, resolve_local_docker

ROOT = Path(__file__).resolve().parents[1]
SHA = re.compile(r"[a-f0-9]{40}")


class ReleaseError(ValueError):
    """Fixed safe operator-facing message."""


def clean_env(env: dict[str, str], sha: str) -> dict[str, str]:
    blocked = {"SESSION_SECRET", "BOT_TOKEN", "MINIAPP_URL", "ALLOW_DEBUG_LOGIN"}
    return {**{k: v for k, v in env.items() if k not in blocked and
              not k.startswith(("COMPOSE_", "STAGING_", "BOOKING_", "POSTGRES_", "PG_", "MAX_BOT_"))},
            "STAGING_IMAGE_REF": sha}


def require_sha(value: str) -> str:
    if not SHA.fullmatch(value):
        raise ReleaseError("An exact 40-character lowercase Git SHA is required")
    return value


class Release:
    def __init__(self, path: Path, project: str, sha: str):
        self.sha = require_sha(sha)
        if not re.fullmatch(r"timepolis-staging(?:-[a-z0-9][a-z0-9-]*)?", project):
            raise ReleaseError("Use a dedicated timepolis-staging project name")
        if path.is_symlink() or not path.is_file() or (os.name == "posix" and path.stat().st_mode & 0o077):
            raise ReleaseError("Private environment file required (chmod 600)")
        self.env = clean_env(dict(os.environ), sha)
        self.connection: LocalDocker | None = None
        self.cmd = ["docker", "compose", "--project-name", project, "--env-file", str(path.resolve()),
                    "-f", str(ROOT / "docker-compose.staging.yml")]

    def run(self, args: list[str], *, capture=False, check=True):
        env = self.env
        if args[0] == "docker":
            self.require_local_daemon()
            assert self.connection is not None
            args = self.connection.command(*args[1:])
            env = self.connection.env(env)
        return subprocess.run(args, cwd=ROOT, env=env, check=check, text=True,
                              stdout=subprocess.PIPE if capture else None,
                              stderr=subprocess.DEVNULL if capture else None, timeout=600)

    def dc(self, *args: str, capture=False, check=True):
        return self.run([*self.cmd, *args], capture=capture, check=check)

    def current(self) -> str | None:
        ids = self.dc("ps", "--all", "-q", "backend", capture=True).stdout.split()
        if not ids:
            return None
        if len(ids) != 1:
            raise ReleaseError("Expected a single backend container")
        ref = self.run(["docker", "inspect", "--format", "{{.Config.Image}}", ids[0]], capture=True).stdout.strip()
        if not ref.startswith("timepolis-staging:"):
            raise ReleaseError("Unexpected existing image")
        return require_sha(ref.split(":", 1)[1])

    def no_polling(self):
        running = self.dc("--profile", "polling", "ps", "--status", "running", "-q", "bot", capture=True).stdout.strip()
        if running:
            raise ReleaseError("Stop the staging polling service before updating")

    def image_revision(self, sha: str) -> bool:
        result = self.run(["docker", "image", "inspect", "--format", '{{index .Config.Labels "org.opencontainers.image.revision"}}',
                           "timepolis-staging:" + sha], check=False, capture=True)
        return result.returncode == 0 and result.stdout.strip() == sha

    def check(self):
        self.dc("config", "--quiet")

    def backup(self):
        self.dc("exec", "-T", "backend", "python", "-m", "scripts.staging_sqlite", "backup")

    def require_local_daemon(self):
        if self.connection is None:
            self.connection = resolve_local_docker(self.env, ROOT)

    def deploy(self, expected: str | None):
        self.require_local_daemon()
        # Git SHA corresponds to exactly the checked-out tracked source, not a dirty build.
        head = self.run(["git", "rev-parse", "HEAD"], capture=True).stdout.strip()
        dirty = self.run(["git", "status", "--porcelain"], capture=True).stdout
        if head != self.sha or dirty:
            raise ReleaseError("Checkout must be clean and at the requested SHA")
        self.check()
        self.no_polling()
        current = self.current()
        if current != expected:
            raise ReleaseError("Current image differs from explicit expected SHA (or initial deployment)")
        print(f"previous={current or 'none'} candidate={self.sha}", flush=True)
        if not self.image_revision(self.sha):
            # Never overwrite an existing immutable tag with a different label.
            exists = self.run(["docker", "image", "inspect", "timepolis-staging:" + self.sha],
                              capture=True, check=False)
            if exists.returncode == 0:
                raise ReleaseError("Existing image tag has wrong revision label")
            self.dc("build", "backend")
        if not self.image_revision(self.sha):
            raise ReleaseError("Candidate image revision verification failed")
        # Validate before replacing the running backend; this uses existing volume
        # but does not initialize or change a database (config check only).
        self.dc("run", "--rm", "--no-deps", "backend", "python", "-m", "backend.staging", "check")
        if current is not None:
            self.backup()  # includes integrity, checksum and isolated restore
        self.dc("up", "-d", "--no-build", "--wait", "--wait-timeout", "120", "backend", "proxy")
        self.dc("exec", "-T", "backend", "python", "-m", "backend.staging", "healthcheck")
        print(f"active={self.sha}; previous retained={current or 'none'}", flush=True)

    def rollback(self, expected: str, compatible: bool):
        self.require_local_daemon()
        self.check()
        self.no_polling()
        if self.current() != expected:
            raise ReleaseError("Running image differs from expected SHA")
        if not compatible:
            raise ReleaseError("Confirm schema/config compatibility before image rollback")
        if not self.image_revision(self.sha):
            raise ReleaseError("Previous image is absent or revision label differs")
        # No restore or delete. A broken running instance may not be able to back
        # up; use the pre-deploy backup and manually inspect the data before rollback.
        self.dc("up", "-d", "--no-build", "--wait", "--wait-timeout", "120", "backend", "proxy")
        self.dc("exec", "-T", "backend", "python", "-m", "backend.staging", "healthcheck")
        print(f"active={self.sha}; data volume preserved", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["check", "deploy", "rollback"])
    parser.add_argument("--env-file", required=True, type=Path)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--project", default="timepolis-staging")
    parser.add_argument("--expected-current")
    parser.add_argument("--confirm-compatible", action="store_true")
    args = parser.parse_args()
    try:
        release = Release(args.env_file, args.project, args.sha)
        expected = require_sha(args.expected_current) if args.expected_current else None
        if args.action == "check":
            release.check()
        elif args.action == "deploy":
            release.deploy(expected)
        else:
            if expected is None:
                raise ReleaseError("Rollback requires --expected-current")
            release.rollback(expected, args.confirm_compatible)
        return 0
    except (ReleaseError, DockerEndpointError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (ValueError, subprocess.SubprocessError, OSError):
        # Do not expose command arguments or exception details (may include paths).
        print("Staging operation failed. Preserve volumes/images and inspect safe service diagnostics; no automatic data rollback.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
