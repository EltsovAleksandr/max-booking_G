"""One local demo profile per session store. All state belongs to this process."""
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import secrets
from threading import Lock
from time import monotonic


def digest(value: str) -> bytes:
    return sha256(value.encode()).digest()


@dataclass(frozen=True)
class Profile:
    public_id: str
    owner_id: int


@dataclass
class Session:
    public_id: str
    label: str
    created: datetime
    seen: datetime
    expires: float
    invitation: bytes | None = None
    deadline: float = 0


class PreviewSessions:
    lifetime = 3600
    invitation_lifetime = 120

    def __init__(self, owner_id, code, clock=monotonic):
        self.profile = Profile(secrets.token_hex(8), owner_id)
        self._root = digest(code) if code else None
        self._entry = None
        self._clock = clock
        self._lock = Lock()
        self._sessions: dict[bytes, Session] = {}

    def _expire(self, now):
        for key, session in list(self._sessions.items()):
            if session.expires <= now:
                del self._sessions[key]
            elif session.deadline <= now:
                session.invitation = None

    def employee_code(self):
        with self._lock:
            code = secrets.token_urlsafe(18)
            self._entry = (digest(code), self._clock() + self.invitation_lifetime)
            return code

    def disable(self):
        with self._lock:
            self._entry = None
            self._sessions.clear()

    def login(self, code, label, previous=''):
        with self._lock:
            now = self._clock()
            self._expire(now)
            submitted = digest(code)
            if self._entry and now < self._entry[1] and secrets.compare_digest(submitted, self._entry[0]):
                self._entry = None
            elif not self._root or not secrets.compare_digest(submitted, self._root):
                for session in self._sessions.values():
                    if session.invitation and secrets.compare_digest(session.invitation, submitted):
                        session.invitation = None
                        break
                else:
                    return None
            self._sessions.pop(digest(previous), None)
            token = secrets.token_urlsafe(32)
            created = datetime.now(timezone.utc)
            self._sessions[digest(token)] = Session(
                secrets.token_hex(12), label, created, created, now + self.lifetime)
            return token

    def logout(self, token):
        with self._lock:
            self._sessions.pop(digest(token), None)

    def access(self, token, action='check', target=None):
        with self._lock:
            now = self._clock()
            self._expire(now)
            me = self._sessions.get(digest(token))
            if not me:
                raise PermissionError
            me.seen = datetime.now(timezone.utc)
            if action == 'check':
                return self.profile
            if action == 'invite':
                code = secrets.token_urlsafe(18)
                me.invitation = digest(code)
                me.deadline = min(me.expires, now + self.invitation_lifetime)
                return {'code': code, 'seconds': int(me.deadline - now)}
            if action == 'cancel':
                me.invitation = None
            elif action == 'revoke':
                for key, session in list(self._sessions.items()):
                    if session is not me and (target is None or session.public_id == target):
                        del self._sessions[key]
                if target is None:
                    me.invitation = None
            elif action != 'list':
                raise ValueError('Invalid session action')
            return {'profile': self.profile.public_id, 'sessions': [
                {'id': s.public_id, 'label': s.label, 'current': s is me,
                 'created': s.created, 'seen': s.seen,
                 'pending': s is me and s.invitation is not None}
                for s in self._sessions.values()]}
