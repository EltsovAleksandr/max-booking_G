"""Staging unit tests; never use the working database or network providers."""
import asyncio
import contextlib
import io
import json
import os
import secrets
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.staging import ConfigError, StagingApp, ready, validate, poll
from scripts.staging_sqlite import backup, checksum, retention, snapshot, verify_restore


class StagingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.db = self.dir / "synthetic.sqlite3"
        self.env = dict(STAGING_ENV="staging", SESSION_SECRET=secrets.token_hex(32),
                        MINIAPP_URL="https://staging.example.test/", BOOKING_DB=str(self.db))

    def seed(self):
        with contextlib.closing(sqlite3.connect(self.db)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE slots (id INTEGER PRIMARY KEY)")
            db.execute("INSERT INTO slots VALUES (42)")
            db.commit()

    def test_valid_config(self):
        self.assertEqual(validate(self.env), self.db)
        self.assertFalse(self.db.exists())

    def test_invalid_config(self):
        for field, values in {
            "STAGING_ENV": ["", "production", "test"],
            "SESSION_SECRET": ["", "secret-DO-NOT-PRINT", "a" * 64],
            "ALLOW_DEBUG_LOGIN": ["1", "true", ""],
            "BOOKING_DESKTOP_PREVIEW": ["1", "true"],
            "MINIAPP_URL": ["http://staging.example.test", "https://", "https://x:y@staging.example.test", "https://staging.example.test/?secret=hidden", "https://[bad"],
            "BOOKING_DB": ["", "relative.sqlite3", str(self.dir / "missing" / "a.sqlite3")],
            "STAGING_BOT_ENABLED": ["yes", "2"],
            "MAX_BOT_API_URL": ["https://example.test"],
        }.items():
            for value in values:
                with self.subTest(field=field, value=value[:10]):
                    with self.assertRaises(ConfigError) as ctx:
                        validate({**self.env, field: value})
                    self.assertIn(field, str(ctx.exception))
                    self.assertNotIn("DO-NOT-PRINT", str(ctx.exception))
                    self.assertNotIn("hidden", str(ctx.exception))

    def test_poll_opt_in(self):
        with self.assertRaises(ConfigError):
            validate(self.env, polling=True)
        with self.assertRaises(ConfigError):
            validate({**self.env, "STAGING_BOT_ENABLED": "1"}, polling=True)
        validate({**self.env, "STAGING_BOT_ENABLED": "1", "BOT_TOKEN": "synthetic-only"}, polling=True)

    @unittest.skipUnless(os.name == "posix", "Linux/macOS volume lock")
    def test_poll_volume_lock(self):
        import fcntl
        with (self.dir / ".polling.lock").open("w+b") as holder:
            fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with patch.dict(os.environ, {**self.env, "STAGING_BOT_ENABLED": "1", "BOT_TOKEN": "synthetic-only"}, clear=True):
                with patch("backend.staging._poll_loop") as loop:
                    with self.assertRaises(ConfigError):
                        poll()
                    loop.assert_not_called()

    def test_readiness(self):
        self.assertFalse(ready(self.db))
        self.assertFalse(self.db.exists())
        self.seed()
        self.assertTrue(ready(self.db))
        self.db.unlink()
        self.assertFalse(ready(self.db))
        self.assertFalse(self.db.exists())

    def test_readiness_locked(self):
        self.seed()
        with contextlib.closing(sqlite3.connect(self.db)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            self.assertFalse(ready(self.db))
            writer.rollback()
        self.assertTrue(ready(self.db))

    @unittest.skipUnless(os.name == "posix", "POSIX symlink permissions")
    def test_symlink_rejected(self):
        self.seed()
        link = self.dir / "link.sqlite3"
        link.symlink_to(self.db)
        with self.assertRaises(ConfigError):
            validate({**self.env, "BOOKING_DB": str(link)})
        with self.assertRaises(ValueError):
            backup(link, self.dir)

    def test_backup_live_wal_and_restore(self):
        with contextlib.closing(sqlite3.connect(self.db)) as writer:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("CREATE TABLE slots(id INTEGER PRIMARY KEY)")
            writer.execute("INSERT INTO slots VALUES (42)")
            writer.commit()
            self.assertTrue(Path(str(self.db) + "-wal").is_file())
            writer.execute("INSERT INTO slots VALUES (43)")  # uncommitted
            saved = backup(self.db, self.dir)
            verify_restore(saved)
            with contextlib.closing(sqlite3.connect(saved)) as restored:
                self.assertEqual(restored.execute("SELECT id FROM slots").fetchall(), [(42,)])
            writer.rollback()
            self.assertEqual(writer.execute("SELECT id FROM slots").fetchall(), [(42,)])
        if os.name == "posix":
            self.assertEqual(saved.stat().st_mode & 0o777, 0o600)
        self.assertEqual(saved.with_suffix(".sha256").read_text().strip(), checksum(saved))

    def test_backup_during_writes(self):
        self.seed()
        gate = threading.Barrier(2)
        errors = []
        def writer():
            try:
                with contextlib.closing(sqlite3.connect(self.db, timeout=5)) as db:
                    gate.wait(timeout=5)
                    for i in range(100, 130):
                        db.execute("INSERT INTO slots VALUES (?)", (i,))
                        db.commit()
            except BaseException as exc:
                errors.append(exc)
        thread = threading.Thread(target=writer)
        thread.start()
        gate.wait(timeout=5)
        saved = backup(self.db, self.dir)
        thread.join(timeout=10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        verify_restore(saved)
        with contextlib.closing(sqlite3.connect(saved)) as db:
            values = [r[0] for r in db.execute("SELECT id FROM slots ORDER BY id")]
        self.assertEqual(values, [42] + list(range(100, 100 + len(values) - 1)))

    def test_no_overwrite_and_retention(self):
        self.seed()
        first = backup(self.db, self.dir)
        second = backup(self.db, self.dir)
        self.assertNotEqual(first, second)
        old = checksum(first)
        with self.assertRaises(FileExistsError):
            snapshot(self.db, first)
        self.assertEqual(checksum(first), old)
        self.assertEqual(len(retention(self.dir, 1)), 1)
        self.assertTrue(first.exists() and second.exists())
        with self.assertRaises(ValueError):
            retention(self.dir, 0)

    def test_tampered_backup_and_missing_source(self):
        with self.assertRaises(ValueError):
            backup(self.db, self.dir)
        self.assertFalse(self.db.exists())
        self.seed()
        saved = backup(self.db, self.dir)
        with saved.open("ab") as f:
            f.write(b"tamper")
        with self.assertRaises(ValueError):
            verify_restore(saved)
        self.assertTrue(ready(self.db))

    def test_log_privacy_and_readiness_status(self):
        async def broken(scope, receive, send):
            raise RuntimeError("SECRET-CANARY")
        async def invoke(path):
            messages = []
            async def send(value):
                messages.append(value)
            async def receive():
                return {"type": "http.request", "body": b"SECRET-CANARY"}
            scope = {"type": "http", "path": path, "query_string": b"token=SECRET-CANARY",
                     "headers": [(b"authorization", b"SECRET-CANARY")]}
            await StagingApp(broken, self.db)(scope, receive, send)
            return messages
        log = io.StringIO()
        with contextlib.redirect_stdout(log):
            self.assertEqual(asyncio.run(invoke("/live"))[0]["status"], 200)
            self.assertEqual(asyncio.run(invoke("/ready"))[0]["status"], 503)
            self.seed()
            self.assertEqual(asyncio.run(invoke("/ready"))[0]["status"], 200)
            self.assertEqual(asyncio.run(invoke("/desktop/api"))[0]["status"], 404)
            self.assertEqual(asyncio.run(invoke("/api/SECRET-CANARY"))[0]["status"], 500)
        self.assertNotIn("SECRET-CANARY", log.getvalue())
        for line in log.getvalue().splitlines():
            record = json.loads(line)
            self.assertIn("request_id", record)
            self.assertIn("time", record)


class ReleasePolicyTest(unittest.TestCase):
    """Pure policy checks, not a substitute for Docker execution."""
    def test_hash_and_environment(self):
        from scripts.staging_release import clean_env, require_sha
        good = "a" * 40
        self.assertEqual(require_sha(good), good)
        for bad in ("main", "1234567", "a" * 39, "A" * 40, "a" * 40 + " "):
            with self.assertRaises(ValueError):
                require_sha(bad)
        self.assertEqual(clean_env({"PATH": "/bin", "SESSION_SECRET": "secret", "COMPOSE_FILE": "wrong",
                                    "STAGING_IMAGE_REF": "wrong", "BOOKING_DB": "wrong"}, good),
                         {"PATH": "/bin", "STAGING_IMAGE_REF": good})

    def test_release_scope_and_private_env(self):
        from scripts.staging_release import Release
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / "env"
            env.touch(mode=0o600)
            with self.assertRaises(ValueError):
                Release(env, "production", "a" * 40)
            release = Release(env, "timepolis-staging-audit", "a" * 40)
            self.assertIn("--project-name", release.cmd)
            self.assertIn("timepolis-staging-audit", release.cmd)
            if os.name == "posix":
                env.chmod(0o644)
                with self.assertRaises(ValueError):
                    Release(env, "timepolis-staging", "a" * 40)

    def test_rollback_requires_compatible_schema(self):
        from scripts.staging_release import Release
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / "env"
            env.touch(mode=0o600)
            release = Release(env, "timepolis-staging", "a" * 40)
            with patch.object(release, "require_local_daemon"), patch.object(release, "check"), patch.object(release, "no_polling"), \
                    patch.object(release, "current", return_value="b" * 40), patch.object(release, "dc") as dc:
                with self.assertRaises(ValueError):
                    release.rollback("b" * 40, False)
                dc.assert_not_called()


class ComposeConfigRegressionTest(unittest.TestCase):
    def test_proxy_capability_and_dynamic_port_source(self):
        # No Docker CLI or extra YAML dependency required for this source guard.
        # The real Compose smoke also checks the resolved JSON with every profile.
        import re
        root = Path(__file__).resolve().parent
        source = (root / "docker-compose.staging.yml").read_text()
        self.assertEqual(re.findall(r"(?m)^\s*cap_add:.*$", source), ["    cap_add: [NET_BIND_SERVICE]"])
        proxy = source.split("\n  proxy:\n", 1)[1].split("\n  postgres:\n", 1)[0]
        self.assertIn("cap_drop: [ALL]", proxy)
        self.assertIn("cap_add: [NET_BIND_SERVICE]", proxy)
        self.assertIn("STAGING_HTTPS_PORT: ${STAGING_HTTPS_PORT:-18443}", proxy)
        self.assertIn('127.0.0.1:${STAGING_HTTPS_PORT:-18443}:8443', proxy)
        tls = (root / "docker/staging/Caddyfile.tls").read_text()
        self.assertIn("redir https://staging.example.test:{$STAGING_HTTPS_PORT}{uri} 308", tls)
        self.assertNotIn("staging.example.test:18443", tls)
        self.assertIn("https://staging.example.test:8443", tls)

    def test_resolved_configuration_rejects_security_and_port_regressions(self):
        from copy import deepcopy
        from scripts.staging_smoke import check_compose_config
        security = {"cap_drop": ["ALL"], "security_opt": ["no-new-privileges:true"]}
        effective = {"services": {"backend": deepcopy(security), "bot": deepcopy(security), "postgres": {},
                     "proxy": {**deepcopy(security), "cap_add": ["NET_BIND_SERVICE"],
                               "environment": {"STAGING_HTTPS_PORT": "25443"},
                               "ports": [{"host_ip": "127.0.0.1", "target": 8080, "published": "25080"},
                                         {"host_ip": "127.0.0.1", "target": 8443, "published": "25443"}]}}}
        check_compose_config(effective, 25443)
        for name, changes in (("proxy", {"cap_add": []}), ("proxy", {"cap_drop": []}),
                              ("proxy", {"cap_add": ["NET_BIND_SERVICE", "SYS_ADMIN"]}),
                              ("backend", {"cap_add": ["NET_BIND_SERVICE"]}),
                              ("bot", {"cap_add": ["NET_BIND_SERVICE"]}),
                              ("postgres", {"cap_add": ["NET_BIND_SERVICE"]}),
                              ("proxy", {"environment": {"STAGING_HTTPS_PORT": "18443"}}),
                              ("proxy", {"security_opt": []}),
                              ("proxy", {"ports": [{"host_ip": "0.0.0.0", "target": 8443, "published": "25443"}]})):
            with self.subTest(service=name, fields=list(changes)):
                broken = deepcopy(effective)
                broken["services"][name].update(changes)
                with self.assertRaises(AssertionError):
                    check_compose_config(broken, 25443)



class DockerEndpointRegressionTest(unittest.TestCase):
    """No daemon calls: verify precedence, fail-closed and command pinning."""
    def resolve(self, env, outputs):
        import subprocess
        from scripts.staging_docker import resolve_local_docker
        with patch("scripts.staging_docker.subprocess.run", side_effect=[
            subprocess.CompletedProcess([], 0, stdout=value + "\n")
            if isinstance(value, str) else value for value in outputs
        ]) as run:
            result = resolve_local_docker(env, Path("."))
            return result, run.call_args_list

    @unittest.skipUnless(os.name == "posix", "POSIX socket")
    def test_explicit_context_overrides_remote_host(self):
        local = "unix:///var/run/docker.sock"
        connection, calls = self.resolve({"DOCKER_HOST": "ssh://example.invalid", "DOCKER_CONTEXT": "local"},
                                         [local, "29.0"])
        self.assertEqual(calls[0].args[0], ["docker", "context", "inspect", "--format",
                         "{{.Endpoints.docker.Host}}", "--", "local"])
        self.assertEqual(calls[1].args[0], ["docker", "--host", local, "info", "--format", "{{.ServerVersion}}"])
        self.assertEqual(calls[1].kwargs["env"]["DOCKER_CONTEXT"], "")
        self.assertEqual(calls[1].kwargs["env"]["DOCKER_HOST"], local)
        self.assertEqual(connection.endpoint, local)

    def test_remote_context_overrides_local_host_before_daemon_call(self):
        from scripts.staging_docker import resolve_local_docker, DockerEndpointError
        import subprocess
        with patch("scripts.staging_docker.subprocess.run", return_value=subprocess.CompletedProcess(
                [], 0, stdout="ssh://example.invalid\n")) as run:
            with self.assertRaises(DockerEndpointError):
                resolve_local_docker({"DOCKER_HOST": "unix:///var/run/docker.sock",
                                      "DOCKER_CONTEXT": "remote"}, Path("."))
            self.assertEqual(run.call_count, 1)
            self.assertIn("remote", run.call_args.args[0])

    @unittest.skipUnless(os.name == "posix", "POSIX socket")
    def test_host_without_context_and_pin(self):
        local = "unix:///var/run/docker.sock"
        connection, calls = self.resolve({"DOCKER_HOST": local}, ["29.0"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].args[0], connection.command("info", "--format", "{{.ServerVersion}}"))
        env = connection.env({"DOCKER_CONTEXT": "changed", "DOCKER_HOST": "ssh://example.invalid",
                              "BUILDX_BUILDER": "remote", "COMPOSE_BAKE": "true", "BUILDKIT_HOST": "tcp://example.invalid"})
        self.assertEqual(env["DOCKER_CONTEXT"], "")
        self.assertEqual(env["DOCKER_HOST"], local)
        self.assertEqual(env["BUILDX_BUILDER"], "default")
        self.assertEqual(env["COMPOSE_BAKE"], "false")
        self.assertNotIn("BUILDKIT_HOST", env)
        for args in (("compose", "up"), ("compose", "stop"), ("inspect", "id"), ("stats",)):
            self.assertEqual(connection.command(*args), ["docker", "--host", local, *args])

    @unittest.skipUnless(os.name == "posix", "POSIX socket")
    def test_selected_context_is_inspected_by_name(self):
        local = "unix:///var/run/docker.sock"
        _, calls = self.resolve({}, ["desktop-linux", local, "29.0"])
        self.assertEqual(calls[0].args[0], ["docker", "context", "show"])
        self.assertEqual(calls[1].args[0][-2:], ["--", "desktop-linux"])

    def test_default_context_is_host_based(self):
        import subprocess
        from scripts.staging_docker import DockerEndpointError, resolve_local_docker
        with patch("scripts.staging_docker.subprocess.run", return_value=subprocess.CompletedProcess(
                [], 0, stdout="tcp://example.invalid:2375\n")) as run:
            with self.assertRaises(DockerEndpointError):
                resolve_local_docker({"DOCKER_CONTEXT": "default", "DOCKER_HOST": "tcp://example.invalid:2375"}, Path("."))
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.args[0][-1], "default")

    def test_malformed_and_remote_hosts_fail_closed(self):
        from scripts.staging_docker import resolve_local_docker, DockerEndpointError
        for endpoint in ("tcp://127.0.0.1:2375", "ssh://example.invalid", "unix://relative",
                         "unix:///socket?bad", "npipe:////remote/pipe/docker", "unix:///a\nssh://else"):
            with self.subTest(endpoint=endpoint), patch("scripts.staging_docker.subprocess.run") as run:
                with self.assertRaises(DockerEndpointError):
                    resolve_local_docker({"DOCKER_HOST": endpoint}, Path("."))
                run.assert_not_called()

    def test_missing_ambiguous_failed_metadata_and_daemon(self):
        import subprocess
        from scripts.staging_docker import resolve_local_docker, DockerEndpointError
        for output in ("", "one\ntwo", " unix:///socket", subprocess.CalledProcessError(1, ["docker"]),
                       subprocess.TimeoutExpired(["docker"], 15), FileNotFoundError()):
            with self.subTest(output=type(output).__name__), patch("scripts.staging_docker.subprocess.run", side_effect=[
                subprocess.CompletedProcess([], 0, stdout=output) if isinstance(output, str) else output
            ]) as run:
                with self.assertRaises(DockerEndpointError):
                    resolve_local_docker({"DOCKER_CONTEXT": "unresolved"}, Path("."))
                self.assertEqual(run.call_count, 1)
        if os.name == "posix":
            with patch("scripts.staging_docker.subprocess.run", side_effect=subprocess.CalledProcessError(1, ["docker"])) as run:
                with self.assertRaises(DockerEndpointError):
                    resolve_local_docker({"DOCKER_HOST": "unix:///missing"}, Path("."))
                self.assertEqual(run.call_count, 1)

    @unittest.skipUnless(os.name == "posix", "POSIX socket")
    def test_release_all_docker_commands_are_pinned(self):
        import subprocess
        from scripts.staging_docker import LocalDocker
        from scripts.staging_release import Release
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / "env"
            env_file.touch(mode=0o600)
            release = Release(env_file, "timepolis-staging-audit", "a" * 40)
            with patch("scripts.staging_release.resolve_local_docker", return_value=LocalDocker("unix:///socket")) as resolver, \
                 patch("scripts.staging_release.subprocess.run", return_value=subprocess.CompletedProcess([], 0, stdout="")) as run:
                release.check()
                release.env["DOCKER_CONTEXT"] = "remote"
                release.env["DOCKER_HOST"] = "ssh://example.invalid"
                release.dc("up")
                release.run(["docker", "inspect", "container"], capture=True)
                self.assertEqual(resolver.call_count, 1)
                self.assertEqual(run.call_count, 3)
                for call in run.call_args_list:
                    self.assertEqual(call.args[0][:3], ["docker", "--host", "unix:///socket"])
                    self.assertEqual(call.kwargs["env"]["DOCKER_CONTEXT"], "")
                    self.assertEqual(call.kwargs["env"]["DOCKER_HOST"], "unix:///socket")

    def test_release_and_smoke_refuse_before_mutation(self):
        from scripts.staging_docker import DockerEndpointError
        from scripts.staging_release import Release
        from scripts.staging_smoke import compose
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / "env"
            env_file.touch(mode=0o600)
            release = Release(env_file, "timepolis-staging-audit", "a" * 40)
            for operation in (release.check, lambda: release.deploy(None), lambda: release.rollback("b" * 40, True)):
                with patch("scripts.staging_release.resolve_local_docker", side_effect=DockerEndpointError("refused")), \
                     patch("scripts.staging_release.subprocess.run") as run:
                    with self.assertRaises(DockerEndpointError):
                        operation()
                    run.assert_not_called()
        with patch("scripts.staging_smoke.resolve_local_docker", side_effect=DockerEndpointError("refused")), \
             patch("scripts.staging_smoke.subprocess.run") as run:
            with self.assertRaises(DockerEndpointError):
                compose()
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
