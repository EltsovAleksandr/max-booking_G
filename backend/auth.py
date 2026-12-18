import base64
import hashlib
import hmac
import json
import os
import time

from urllib.parse import parse_qsl
import secrets

SECRET_KEY = os.getenv("SESSION_SECRET") or secrets.token_hex(32)
VERIFY_INIT_DATA = os.getenv("ALLOW_DEBUG_LOGIN") != "1"
SESSION_TTL = 86400


def parse_init_data(raw):
    data = dict(parse_qsl(raw, keep_blank_values=True))
    user = json.loads(data.get("user", "{}"))
    return {"user": user if isinstance(user, dict) else {}}


def verify_init_data(raw):
    token = os.getenv("BOT_TOKEN")
    if not token:
        return False
    pairs = parse_qsl(raw, keep_blank_values=True)
    data = dict(pairs)
    if len(data) != len(pairs):
        return False
    signature = data.pop("hash", "")
    try:
        if not -60 <= time.time() - int(data["auth_date"]) <= 3600:
            return False
    except (ValueError, KeyError):
        return False
    message = "\n".join(f"{k}={data[k]}" for k in sorted(data))
    key = hmac.digest(b"WebAppData", token.encode(), "sha256")
    expected = hmac.digest(key, message.encode(), "sha256").hex()
    return hmac.compare_digest(expected.encode(), signature.encode())


def create_session_token(user_id: int, role: str) -> str:
    payload = {"uid": user_id, "role": role, "exp": int(time.time()) + SESSION_TTL}
    raw = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    sig = hmac.new(SECRET_KEY.encode(), raw.encode(), hashlib.sha256).hexdigest()[:32]
    return raw + "." + sig


def read_session_token(token: str):
    try:
        raw, sig = token.rsplit(".", 1)
    except ValueError:
        return None
    good = hmac.new(SECRET_KEY.encode(), raw.encode(), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(good.encode(), sig.encode()):
        return None
    try:
        payload = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
    except Exception:
        return None
    if payload.get("exp", 0) < time.time():
        return None
    return payload
