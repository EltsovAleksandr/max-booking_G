"""Reproducible, synthetic smoke checks. Native and Compose results are distinct."""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import hmac
import json
import os
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import urlencode

import httpx

ROOT = Path(__file__).resolve().parents[1]


def port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def fixture(uid: int, token: str) -> str:
    data = {"auth_date": str(int(time.time())), "user": json.dumps({"user_id": uid})}
    msg = "\n".join(f"{key}={data[key]}" for key in sorted(data))
    data["hash"] = hmac.new(hmac.digest(b"WebAppData", token.encode(), "sha256"),
                            msg.encode(), hashlib.sha256).hexdigest()
    return urlencode(data)


def wait_http(url: str, *, verify=True, timeout=30) -> None:
    deadline = time.monotonic() + timeout
    with httpx.Client(verify=verify, trust_env=False, timeout=2) as client:
        while time.monotonic() < deadline:
            try:
                if client.get(url).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.15)
    raise RuntimeError("HTTP readiness timed out")


def expect(response: httpx.Response, code: int) -> httpx.Response:
    if response.status_code != code:
        # Never echo URLs, bodies or headers.
        raise AssertionError(f"Expected HTTP {code}, got {response.status_code}")
    return response


def check_compose_config(rendered: dict, https_port: int) -> None:
    """Check effective Compose config with all optional profiles enabled.

    Never print the rendered config: it contains synthetic runtime credentials.
    """
    services = rendered["services"]
    if set(services) != {"backend", "bot", "proxy", "postgres"}:
        raise AssertionError("Unexpected staging service set")
    proxy = services["proxy"]
    for name in ("backend", "bot", "proxy"):
        service = services[name]
        if service.get("cap_drop") != ["ALL"] or "no-new-privileges:true" not in service.get("security_opt", []):
            raise AssertionError("Staging capability drop or no-new-privileges changed")
    if proxy.get("cap_add") != ["NET_BIND_SERVICE"]:
        raise AssertionError("Only the required Caddy capability must be added")
    for name in ("backend", "bot", "postgres"):
        if services[name].get("cap_add") or services[name].get("ports"):
            raise AssertionError("Non-proxy service received extra capability or a published port")
    if str(proxy.get("environment", {}).get("STAGING_HTTPS_PORT")) != str(https_port):
        raise AssertionError("Proxy redirect environment differs from selected HTTPS port")
    ports = proxy.get("ports", [])
    if len(ports) != 2 or any(p.get("host_ip") != "127.0.0.1" for p in ports):
        raise AssertionError("Both proxy ports must remain loopback-only")
    targets = {int(p["target"]): str(p["published"]) for p in ports}
    if set(targets) != {8080, 8443} or targets[8443] != str(https_port):
        raise AssertionError("HTTPS redirect port does not match mapping to container 8443")


def static_checks(client: httpx.Client) -> None:
    assert "Запись" in expect(client.get("/"), 200).text
    assert expect(client.get("/style.css"), 200).content
    assert expect(client.get("/app.js"), 200).content
    for path in ["/desktop/", "/docs", "/openapi.json", "/ready", "/live"]:
        expect(client.get(path), 404)
    expect(client.get("/health"), 200)
    expect(client.get("/api/me"), 401)
    expect(client.post("/api/auth", json={"debug_uid": 900001}), 401)
    expect(client.post("/api/auth", content=b"x" * (1024 * 1024 + 1)), 413)
    assert client.get("/").headers["cache-control"] == "no-store"


def book(client: httpx.Client, token: str) -> tuple[dict[str, str], int]:
    def auth(uid: int):
        result = expect(client.post("/api/auth", json={"init_data": fixture(uid, token)}), 200).json()
        return {"Authorization": "Bearer " + result["token"]}
    owner, customer = auth(900001), auth(900002)
    expect(client.post("/api/auth", json={"init_data": "SECRET-CANARY"}), 401)
    expect(client.post("/api/my/services", headers=customer, json={"title": "Forbidden"}), 403)
    svc = expect(client.post("/api/my/services", headers=owner,
                             json={"title": "Синтетическая стрижка", "price": 10}), 200).json()["id"]
    owner_id = expect(client.get("/api/me", headers=owner), 200).json()["owner_id"]
    expect(client.post("/api/my/slots", headers=owner,
                       json={"date": "2099-01-02", "times": ["10:00", "11:00"], "service_id": svc}), 200)
    slots = expect(client.get("/api/slots", params={"owner_id": owner_id, "date": "2099-01-02"}), 200).json()
    payload = dict(slot_id=slots[0]["id"], service_id=svc, client_name="Synthetic", client_phone="000")
    booking_id = expect(client.post("/api/bookings", headers=customer, json=payload), 200).json()["booking_id"]
    expect(client.post("/api/bookings", headers=customer, json=payload), 409)
    assert expect(client.get("/api/my/bookings", headers=customer), 200).json()[0]["id"] == booking_id
    return customer, booking_id


def check_persisted(client: httpx.Client, customer: dict[str, str], booking_id: int) -> None:
    assert expect(client.get("/api/my/bookings", headers=customer), 200).json()[0]["id"] == booking_id


def synthetic_env(db: Path) -> dict[str, str]:
    # Avoid loading the user's .env, tokens, URLs or PG flags.
    return {**{k: v for k, v in os.environ.items() if not k.startswith(("BOOKING_", "MAX_BOT_", "STAGING_", "POSTGRES_", "PG_"))
               and not k.startswith("COMPOSE_")
               and k not in {"BOT_TOKEN", "SESSION_SECRET", "MINIAPP_URL", "ALLOW_DEBUG_LOGIN"}},
            "STAGING_ENV": "staging", "BOOKING_DB": str(db), "ALLOW_DEBUG_LOGIN": "0",
            "BOOKING_DESKTOP_PREVIEW": "0", "SESSION_SECRET": secrets.token_hex(32),
            "BOT_TOKEN": secrets.token_hex(32), "MINIAPP_URL": "https://staging.example.test/",
            "STAGING_BOT_ENABLED": "0"}


def process_stop(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def native(caddy: Path) -> None:
    import ssl
    from scripts.staging_sqlite import backup, verify_restore
    # No public listeners: temporary adapted copies bind loopback only.
    with tempfile.TemporaryDirectory(prefix="timepolis-native-smoke-") as temp:
        work = Path(temp)
        env = synthetic_env(work / "fixture.sqlite3")
        env.update(XDG_DATA_HOME=str(work / "caddy-data"), XDG_CONFIG_HOME=str(work / "caddy-config"))
        backend_port, proxy_port, tls_port = port(), port(), port()
        while len({backend_port, proxy_port, tls_port}) != 3 or tls_port == 18443:
            backend_port, proxy_port, tls_port = port(), port(), port()
        base_url = f"http://127.0.0.1:{proxy_port}"
        native_url = f"http://127.0.0.1:{backend_port}"
        cfg = work / "Caddyfile"
        src = ROOT / "docker/staging/Caddyfile"
        cfg.write_text(src.read_text().replace("http://:8080 {", f"http://:{proxy_port} {{\n    bind 127.0.0.1")
                       .replace("backend:8000", f"127.0.0.1:{backend_port}"))
        logs = work / "backend.log"
        command = [sys.executable, "-m", "backend.staging", "serve", "--host", "127.0.0.1", "--port", str(backend_port)]
        with logs.open("wb") as backend_log, (work / "proxy.log").open("wb") as proxy_log:
            backend = subprocess.Popen(command, cwd=ROOT, env=env, stdout=backend_log, stderr=subprocess.STDOUT)
            proxy = None
            try:
                wait_http(native_url + "/ready")
                with contextlib.closing(sqlite3.connect(env["BOOKING_DB"])) as db:
                    db.execute("INSERT INTO owners(max_user_id,name) VALUES (900001,'Synthetic')")
                    db.commit()
                proxy = subprocess.Popen([str(caddy), "run", "--config", str(cfg), "--adapter", "caddyfile"],
                                         env=env, stdout=proxy_log, stderr=subprocess.STDOUT)
                wait_http(base_url + "/_proxy_health")
                with httpx.Client(base_url=base_url, timeout=10, trust_env=False) as client:
                    static_checks(client)
                    expect(client.get("/", headers={"Host": "untrusted.example.test"}), 421)
                    customer, id_ = book(client, env["BOT_TOKEN"])
                    print("native HTTP: miniapp, assets, protection, synthetic signed auth and booking OK", flush=True)
                    # No performance claims about Linux/Docker.
                    elapsed = []
                    for _ in range(25):
                        t = time.perf_counter()
                        expect(client.get("/api/owners"), 200)
                        elapsed.append((time.perf_counter() - t) * 1000)
                    print(f"native HTTP 25 sequential catalogue GET; avg_ms={sum(elapsed)/len(elapsed):.2f}", flush=True)
                for overrides in ({"ALLOW_DEBUG_LOGIN": "1"},
                                  {"BOOKING_DB": str(work / "missing" / "x.sqlite3")},
                                  {"SESSION_SECRET": "SECRET-CANARY"}):
                    result = subprocess.run([sys.executable, "-m", "backend.staging", "check"],
                                            cwd=ROOT, env={**env, **overrides}, capture_output=True, timeout=5)
                    assert result.returncode == 2 and b"SECRET-CANARY" not in result.stderr
                result = subprocess.run([sys.executable, "-m", "backend.staging", "poll"], cwd=ROOT,
                                        env=env, capture_output=True, timeout=5)
                assert result.returncode == 2
                print("native invalid config/missing storage and disabled polling refused before connect OK", flush=True)
                saved = backup(Path(env["BOOKING_DB"]), work)
                verify_restore(saved)
                print("native SQLite online backup + checksum + isolated restore OK", flush=True)
                process_stop(backend)
                backend = subprocess.Popen(command, cwd=ROOT, env=env, stdout=backend_log, stderr=subprocess.STDOUT)
                wait_http(native_url + "/ready")
                with httpx.Client(base_url=base_url, timeout=10, trust_env=False) as client:
                    check_persisted(client, customer, id_)
                print("native SIGTERM + restart: booking/session retained OK", flush=True)
                process_stop(proxy)
                # Real private TLS test without modifying system trust or sending data off-host.
                tls_cfg = work / "Caddyfile.tls"
                tls_cfg.write_text((ROOT / "docker/staging/Caddyfile.tls").read_text()
                    .replace("http://:8080 {", f"http://:{proxy_port} {{\n    bind 127.0.0.1")
                    .replace("https://staging.example.test:8443 {", f"https://localhost:{tls_port} {{\n    bind 127.0.0.1")
                    .replace("https://staging.example.test:{$STAGING_HTTPS_PORT}", "https://localhost:{$STAGING_HTTPS_PORT}")
                    .replace("backend:8000", f"127.0.0.1:{backend_port}"))
                env["STAGING_HTTPS_PORT"] = str(tls_port)
                proxy = subprocess.Popen([str(caddy), "run", "--config", str(tls_cfg), "--adapter", "caddyfile"],
                                         env=env, stdout=proxy_log, stderr=subprocess.STDOUT)
                wait_http(base_url + "/_proxy_health")
                deadline = time.monotonic() + 15
                root = Path(env["XDG_DATA_HOME"]) / "caddy/pki/authorities/local/root.crt"
                while not root.exists() and time.monotonic() < deadline:
                    time.sleep(0.15)
                context = ssl.create_default_context(cafile=str(root))
                tls_url = f"https://localhost:{tls_port}"
                wait_http(tls_url + "/health", verify=context)
                with httpx.Client(trust_env=False, follow_redirects=False) as client:
                    r = expect(client.get(base_url + "/"), 308)
                    assert r.headers["location"] == tls_url + "/"
                with httpx.Client(base_url=tls_url, verify=context, trust_env=False) as client:
                    check_persisted(client, customer, id_)
                    static_checks(client)
                print("native HTTPS: CA explicitly trusted, redirect, access and assets OK", flush=True)
            finally:
                if proxy is not None:
                    process_stop(proxy)
                process_stop(backend)
        log = logs.read_text(errors="replace") + (work / "proxy.log").read_text(errors="replace")
        for forbidden in [env["SESSION_SECRET"], env["BOT_TOKEN"], "SECRET-CANARY", customer["Authorization"]]:
            assert forbidden not in log
        print("native log privacy canaries OK", flush=True)


def compose() -> None:
    # New names/volumes each time. No production secrets, network provider calls,
    # public ports, existing volumes or GitHub changes. Preserve volumes for investigation.
    with tempfile.TemporaryDirectory(prefix="timepolis-compose-smoke-") as temp:
        work = Path(temp)
        project = "timepolis-smoke-" + uuid.uuid4().hex[:12]
        env = synthetic_env(work / "unused.sqlite3")
        http_port, https_port = port(), port()
        while http_port == https_port or https_port == 18443:
            https_port = port()
        env.update(STAGING_IMAGE_REF=project, STAGING_HTTP_PORT=str(http_port), STAGING_HTTPS_PORT=str(https_port),
                   STAGING_PROXY_FILE="Caddyfile")
        env_file = work / ".env.staging"
        env_file.write_text("\n".join(f"{key}={env[key]}" for key in (
            "STAGING_ENV", "SESSION_SECRET", "BOT_TOKEN", "MINIAPP_URL", "ALLOW_DEBUG_LOGIN",
            "BOOKING_DESKTOP_PREVIEW", "STAGING_BOT_ENABLED", "STAGING_IMAGE_REF", "STAGING_HTTP_PORT",
            "STAGING_HTTPS_PORT", "STAGING_PROXY_FILE")) + "\n")
        env_file.chmod(0o600)
        cmd = ["docker", "compose", "--project-name", project, "--env-file", str(env_file),
               "-f", str(ROOT / "docker-compose.staging.yml")]
        def run(*args, capture=False):
            result = subprocess.run([*cmd, *args], env=env, cwd=ROOT, check=True,
                                    capture_output=capture, text=True, timeout=600)
            return result.stdout if capture else ""
        endpoint = env.get("DOCKER_HOST") or subprocess.run(["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
                    env=env, check=True, capture_output=True, text=True, timeout=15).stdout.strip()
        if not endpoint.startswith(("unix://", "npipe://")):
            raise RuntimeError("Refuse smoke against remote Docker context")
        subprocess.run(["docker", "info", "--format", "{{.ServerVersion}}"], env=env, check=True, timeout=15)
        print(f"Compose project={project}; volumes retained after stop", flush=True)
        try:
            run("config", "--quiet")
            check_compose_config(json.loads(run("--profile", "polling", "--profile", "pg-prep",
                                                "config", "--format", "json", capture=True)), https_port)
            print("Compose effective security/port configuration OK (profiles included)", flush=True)
            start = time.monotonic()
            run("up", "-d", "--build", "--wait", "--wait-timeout", "120")
            print(f"Compose build/start seconds={time.monotonic()-start:.2f}", flush=True)
            run("exec", "-T", "backend", "python", "-c",
                "import sqlite3; c=sqlite3.connect('/data/booking.sqlite3'); c.execute(\"INSERT INTO owners(max_user_id,name) VALUES (900001,'Synthetic')\"); c.commit(); c.close()")
            url = f"http://127.0.0.1:{http_port}"
            with httpx.Client(base_url=url, trust_env=False, timeout=10) as client:
                static_checks(client)
                expect(client.get("/", headers={"Host": "untrusted.example.test"}), 421)
                customer, id_ = book(client, env["BOT_TOKEN"])
            run("exec", "-T", "backend", "python", "-m", "scripts.staging_sqlite", "backup")
            for variable in ("ALLOW_DEBUG_LOGIN=1", "BOOKING_DB=/missing/x.sqlite3", "SESSION_SECRET=invalid"):
                result = subprocess.run([*cmd, "run", "--rm", "--no-deps", "-e", variable, "backend",
                                         "python", "-m", "backend.staging", "check"], env=env, cwd=ROOT,
                                        capture_output=True, text=True, timeout=45)
                assert result.returncode == 2
            print("Compose invalid candidate config refused; running version not replaced", flush=True)
            run("restart", "backend")
            wait_http(url + "/health")
            with httpx.Client(base_url=url, trust_env=False) as client:
                check_persisted(client, customer, id_)
            # Distinct candidate image, same tested source but different revision label.
            # This exercises actual image switching, not a schema migration or real code upgrade.
            candidate = project + "-candidate"
            env["STAGING_IMAGE_REF"] = candidate
            run("build", "backend")
            run("up", "-d", "--no-build", "--wait", "--wait-timeout", "120", "backend", "proxy")
            with httpx.Client(base_url=url, trust_env=False) as client:
                check_persisted(client, customer, id_)
            env["STAGING_IMAGE_REF"] = project
            run("up", "-d", "--no-build", "--wait", "--wait-timeout", "120", "backend", "proxy")
            with httpx.Client(base_url=url, trust_env=False) as client:
                check_persisted(client, customer, id_)
            print("Compose image switch + rollback to previous tag, booking retained OK", flush=True)
            # Exercise the actual TLS file in Docker at a randomly selected, non-default
            # published port. Trust only the synthetic CA for this single curl process.
            env["STAGING_PROXY_FILE"] = "Caddyfile.tls"
            run("up", "-d", "--no-build", "--wait", "--wait-timeout", "120", "backend", "proxy")
            with httpx.Client(base_url=url, trust_env=False, follow_redirects=False) as client:
                redirect = expect(client.get("/health?probe=1"), 308)
                assert redirect.headers["location"] == f"https://staging.example.test:{https_port}/health?probe=1"
                expect(client.get("/health", headers={"Host": "untrusted.example.test"}), 421)
            ca = work / "root.crt"
            ca.write_text(run("exec", "-T", "proxy", "cat", "/data/caddy/pki/authorities/local/root.crt", capture=True))
            tls_result = subprocess.run(["curl", "--noproxy", "*", "--fail", "--silent", "--show-error", "--max-time", "10",
                                         "--cacert", str(ca), "--resolve", f"staging.example.test:{https_port}:127.0.0.1",
                                         f"https://staging.example.test:{https_port}/health?probe=1"],
                                        env=env, check=True, capture_output=True, text=True, timeout=15)
            assert json.loads(tls_result.stdout)["status"] == "ok"
            print(f"Compose HTTPS redirect 308 and verified TLS 200 on custom port {https_port} OK", flush=True)
            # Only synthetic test containers are inspected, no environment values printed.
            ids = run("ps", "-q", capture=True).split()
            subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.Name}} {{.CPUPerc}} {{.MemUsage}}", *ids],
                           check=True, timeout=30)
            subprocess.run(["docker", "image", "inspect", "--format", "{{.Size}}", "timepolis-staging:"+project],
                           check=True, timeout=15)
            image = subprocess.run(["docker", "image", "inspect", "timepolis-staging:"+project], check=True,
                                   capture_output=True, text=True, timeout=15).stdout
            assert env["SESSION_SECRET"] not in image and env["BOT_TOKEN"] not in image
            logs = run("logs", "--no-color", capture=True)
            for forbidden in [env["SESSION_SECRET"], env["BOT_TOKEN"], "SECRET-CANARY", customer["Authorization"]]:
                assert forbidden not in logs
            # Image filesystem/metadata must not contain credentials or working DB.
            run("exec", "-T", "backend", "python", "-c",
                "import os,pathlib; assert os.getuid()!=0; p=pathlib.Path('/app'); assert not (p/'.env').exists(); assert not (p/'experiments').exists(); assert not list(p.rglob('*.sqlite3'))")
            print("Compose smoke: actual backend/proxy, auth, booking, backup/restore, restart, nonroot and log privacy OK", flush=True)
        finally:
            # Never down -v. Keep test project volumes to inspect; no global pruning.
            run("stop")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--native-caddy", type=Path)
    parser.add_argument("--compose", action="store_true")
    args = parser.parse_args()
    if (args.native_caddy is None) == (not args.compose):
        parser.error("choose exactly one of --native-caddy or --compose")
    if args.compose:
        compose()
    else:
        native(args.native_caddy.resolve())


if __name__ == "__main__":
    main()
