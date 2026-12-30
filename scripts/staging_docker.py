"""Resolve a Docker CLI endpoint once and pin every subsequent staging command."""
from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path


class DockerEndpointError(ValueError):
    """Fixed diagnostic without endpoint or environment values."""


def _metadata(args: list[str], env: dict[str, str], cwd: Path) -> str:
    # Context show/inspect only read local CLI metadata; never query a daemon.
    try:
        result = subprocess.run(["docker", *args], env=env, cwd=cwd,
                                check=True, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise DockerEndpointError("Cannot determine Docker endpoint safely") from None
    value = result.stdout.removesuffix("\n").removesuffix("\r")
    if not value or value != value.strip() or "\n" in value or "\r" in value:
        raise DockerEndpointError("Cannot determine Docker endpoint safely")
    return value


def _local(endpoint: str) -> bool:
    # No TCP (even localhost), SSH, relative paths or remote Windows UNC pipes.
    if endpoint.startswith("unix:///"):
        return os.name == "posix" and bool(re.fullmatch(r"unix:///[^\x00-\x1f?#]+", endpoint))
    return os.name == "nt" and bool(re.fullmatch(r"npipe:////\./pipe/[A-Za-z0-9_.-]+", endpoint))


@dataclass(frozen=True)
class LocalDocker:
    endpoint: str

    def env(self, source: dict[str, str]) -> dict[str, str]:
        # CLI --host and this environment agree. Empty context also prevents
        # Compose dotenv from supplying a different selector to its subprocesses.
        # Use the daemon's built-in builder, not a user-selected remote builder.
        result = {k: v for k, v in source.items()
                  if k not in {"DOCKER_TLS", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH",
                               "BUILDKIT_HOST", "DOCKER_CONTEXT", "DOCKER_HOST",
                               "BUILDX_BUILDER", "COMPOSE_BAKE"}}
        result.update(DOCKER_HOST=self.endpoint, DOCKER_CONTEXT="",
                      BUILDX_BUILDER="default", COMPOSE_BAKE="false")
        return result

    def command(self, *args: str) -> list[str]:
        return ["docker", "--host", self.endpoint, *args]


def resolve_local_docker(env: dict[str, str], cwd: Path) -> LocalDocker:
    # DOCKER_CONTEXT overrides DOCKER_HOST for named contexts. Docker's special
    # "default" context is host-based, including DOCKER_HOST if supplied.
    context = env.get("DOCKER_CONTEXT")
    host = env.get("DOCKER_HOST")
    if context:
        endpoint = _metadata(["context", "inspect", "--format",
                              "{{.Endpoints.docker.Host}}", "--", context], env, cwd)
    elif host:
        endpoint = host
    else:
        context = _metadata(["context", "show"], env, cwd)
        endpoint = _metadata(["context", "inspect", "--format",
                              "{{.Endpoints.docker.Host}}", "--", context], env, cwd)
    if not _local(endpoint):
        raise DockerEndpointError("Refuse Docker: a verified local socket is required")
    connection = LocalDocker(endpoint)
    # Verify connectivity through the exact pinned command/environment before
    # any build, up, exec, backup, rollback, stop or other daemon operation.
    try:
        result = subprocess.run(connection.command("info", "--format", "{{.ServerVersion}}"),
                                cwd=cwd, env=connection.env(env), check=True,
                                capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise DockerEndpointError("Cannot connect to the verified local Docker socket") from None
    if not result.stdout.strip():
        raise DockerEndpointError("Cannot confirm local Docker daemon")
    return connection
