"""Transactional adapter to the accepted in-memory Recovery state machine.

The model makes each decision; PostgreSQL serializes the aggregate, records
idempotency, events and notification intents atomically. No login grant exists.
"""

from __future__ import annotations

from datetime import datetime
import json
from uuid import UUID

from experiments.account214.security import Denied, require, op_id
from experiments.recovery.trusted import (
    Case,
    Contact,
    Event,
    Notice,
    Policy,
    Proof,
    Recovery,
    Refused,
    Review,
    Snapshot,
    State,
)


def time_value(x):
    return datetime.fromisoformat(x) if x is not None else None


def ts(x):
    return x.isoformat() if x is not None else None


def encode(state, case_version=None):
    c = state.case
    return {
        "contacts": [
            {
                "invitation_id": str(x.invitation_id),
                "person": x.person,
                "expires_at": ts(x.expires_at),
                "accepted": x.accepted,
            }
            for x in state.contacts
        ],
        "usable_from": ts(state.usable_from),
        "case_version": case_version,
        "case": None
        if c is None
        else {
            "key": str(c.key),
            "opened_by": c.opened_by,
            "voters": sorted(c.voters),
            "expires_at": ts(c.expires_at),
            "approvals": sorted(c.approvals),
            "checked_by": c.checked_by,
            "review_from": ts(c.review_from),
            "referred_at": ts(c.referred_at),
            "stopped": c.stopped,
        },
    }


def decode(payload):
    c = payload["case"]
    contacts = tuple(
        Contact(
            UUID(x["invitation_id"]),
            x["person"],
            time_value(x["expires_at"]),
            x["accepted"],
        )
        for x in payload["contacts"]
    )
    case = (
        None
        if c is None
        else Case(
            UUID(c["key"]),
            c["opened_by"],
            frozenset(c["voters"]),
            time_value(c["expires_at"]),
            frozenset(c["approvals"]),
            c["checked_by"],
            time_value(c["review_from"]),
            time_value(c["referred_at"]),
            c["stopped"],
        )
    )
    return State(contacts, time_value(payload["usable_from"]), case)


class HydratedRecovery(Recovery):
    """The only private-model seam, reuses all accepted transitions unchanged."""

    def hydrate(self, snapshot, last):
        self._snapshot = snapshot
        self._last = last


class RecoveryStore:
    def __init__(self, accounts, owner, reviewers, *, policy=Policy(), fault=None):
        self.a = accounts
        self.owner = owner
        self.reviewers = frozenset(reviewers)
        self.policy = policy
        self.fault = fault or (lambda: None)
        # Model rejects malformed configuration and reviewer==owner.
        Recovery(
            owner,
            self.reviewers,
            clock=accounts.clock,
            review_for=lambda _: None,
            policy=policy,
        )

    def load(self, c):
        row = self.a.one(
            c,
            "SELECT state,roster_version,last_at FROM S.account_recovery_states WHERE owner_id=:p",
            p=self.owner,
        )
        if row is None:
            return State(), 0, None, None
        return (
            decode(row["state"]),
            row["roster_version"],
            row["last_at"],
            row["state"]["case_version"],
        )

    def snapshot(self, c, state):
        ev = tuple(
            Event(
                x["number"],
                x["occurred_at"],
                x["actor_id"],
                x["action"],
                x["object_id"],
                x["stopped_case"],
            )
            for x in self.a.q(
                c,
                "SELECT * FROM S.account_recovery_events WHERE owner_id=:o ORDER BY number",
                o=self.owner,
            ).mappings()
        )
        # Keep ordering identical to trusted.Recovery, including case_closed notices after normal ones.
        out = tuple(
            Notice(x["event_number"], x["recipient_id"], x["kind"])
            for x in self.a.q(
                c,
                "SELECT * FROM S.account_recovery_notices WHERE owner_id=:o ORDER BY event_number,(kind='case_closed'),recipient_id,kind",
                o=self.owner,
            ).mappings()
        )
        return Snapshot(state, ev, out)

    def review(self, c, key, case, now):
        if not case or case.key != key:
            return None
        row = self.a.one(
            c,
            """SELECT e.*,l.is_active AS link_active,l.verified_at AS link_verified,p.is_active AS reviewer_active
             FROM S.account_recovery_evidence e JOIN S.user_profiles p ON p.id=e.reviewer_id
             LEFT JOIN S.channel_links l ON l.id=e.delivery_link_id AND l.profile_id=e.owner_id
             WHERE e.owner_id=:o AND e.case_id=:case""",
            o=self.owner,
            case=key,
        )
        if (
            not row
            or row["revoked_at"] is not None
            or not row["reviewer_active"]
            or not self.a.actor_is(c, row["reviewer_id"], "reviewer")
            or row["reviewer_id"] not in self.reviewers
        ):
            return None
        opened = self.a.q(
            c,
            "SELECT occurred_at FROM S.account_recovery_events WHERE owner_id=:o AND object_id=:k AND action='open'",
            o=self.owner,
            k=key,
        ).scalar_one_or_none()
        identity = row["identity_verified_at"]
        delivery = row["delivered_at"]
        verified = row["link_verified"]
        return Review(
            self.owner,
            row["reviewer_id"],
            key,
            bool(opened and identity and opened <= identity <= now),
            bool(
                opened
                and delivery
                and opened <= delivery <= now
                and row["link_active"]
                and verified
                and verified <= opened
            ),
        )

    @staticmethod
    def target(owner, action, arg):
        if action == "arm":
            require(
                isinstance(arg, dict)
                and type(arg.get("version")) is int
                and isinstance(arg.get("invitations"), list),
                "invalid_action",
                422,
            )
            ids = sorted(str(op_id(x)) for x in arg["invitations"])
            require(len(ids) == len(set(ids)) and len(ids) <= 3, "invalid_action", 422)
            return f"{owner}:{arg['version']}:" + ",".join(ids)
        if action == "invite":
            require(type(arg) is int and arg > 0, "invalid_action", 422)
            return f"{owner}:{arg}"
        if action == "open":
            require(arg is None, "invalid_action", 422)
            return f"{owner}:"
        require(
            action in {"accept", "remove", "approve", "attest", "stop", "refer"},
            "invalid_action",
            422,
        )
        return f"{owner}:{op_id(arg)}"

    def lock(self, c, token, *, invite=None, write=True):
        # Read candidates first, then acquire all profile locks in stable ID order.
        # If the aggregate changed before acquisition, refuse rather than locking
        # another profile out of order. Retry with same operation at caller.
        before, _, _, _ = self.load(c)
        people = (
            set(x.person for x in before.contacts) | set(self.reviewers) | {self.owner}
        )
        if invite is not None:
            people.add(invite)
        row = self.a.session_row(c, token)
        people.add(row["profile_id"])
        statuses = self.a.lock_profiles(c, *people, write=write)
        require(statuses[row["profile_id"]], "login_required", 401)
        now = self.a.now()
        s = self.a.checked_session(c, row["profile_id"], row["id"], now)
        state, version, last, case_version = self.load(c)
        require(all(x.person in people for x in state.contacts), "roster_changed", 409)
        return s, now, statuses, state, version, last, case_version

    def apply(self, token, action, arg, proof, operation):
        target = self.target(self.owner, action, arg)
        with self.a.db.begin() as c:
            s, now, statuses, state, version, last, case_version = self.lock(
                c, token, invite=arg if action == "invite" else None
            )
            actor = s["profile_id"]
            self.a.mfa_session(s)
            # This experiment is for the specifically configured protected profile.
            require(
                self.a.actor_is(c, self.owner, "superadmin"),
                "recovery_unavailable",
                403,
            )
            allowed_reviewers = frozenset(
                p
                for p in self.reviewers
                if statuses[p] and self.a.actor_is(c, p, "reviewer")
            )
            if actor in self.reviewers:
                require(actor in allowed_reviewers, "denied", 403)
            if action == "invite":
                require(statuses[arg] and arg not in self.reviewers, "denied", 403)
            if action in ("open", "attest", "refer"):
                require(all(statuses[p] for p in state.voters), "roster_changed", 409)
                require(len(allowed_reviewers) >= 2, "review_unavailable", 403)
            values = (s["id"], action, target, str(proof))
            prior = self.a.replay(c, actor, operation, "trusted", values)
            if prior:
                return {**prior, "replayed": True}
            if action == "arm":
                require(version == arg["version"], "roster_changed", 409)
            if action in ("approve", "attest", "refer"):
                require(case_version == version, "roster_changed", 409)
            checked = self.a.authorize_step(
                c, s, proof, "recovery_" + action, target, now
            )
            old = self.snapshot(c, state)
            model = HydratedRecovery(
                self.owner,
                allowed_reviewers,
                clock=lambda: now,
                review_for=lambda key: self.review(c, key, state.case, now),
                policy=self.policy,
            )
            model.hydrate(old, last)
            try:
                command = getattr(model, {"open": "open_case"}.get(action, action))
                auth = Proof(actor, checked)
                if action == "open":
                    command(auth)
                elif action == "arm":
                    command(auth, frozenset(op_id(x) for x in arg["invitations"]))
                elif action == "invite":
                    command(auth, arg)
                else:
                    command(auth, op_id(arg))
            except Refused:
                raise Denied("recovery_refused", 409) from None
            new = model.inspect_for_test()
            event = new.audit[-1]
            old_accepted = {x.invitation_id for x in state.contacts if x.accepted}
            new_accepted = {x.invitation_id for x in new.state.contacts if x.accepted}
            if old_accepted != new_accepted:
                version += 1
            if action == "open":
                case_version = version
            payload = json.dumps(encode(new.state, case_version))
            self.a.q(
                c,
                """INSERT INTO S.account_recovery_states(owner_id,roster_version,state,last_at) VALUES(:o,:v,CAST(:state AS jsonb),:now)
                ON CONFLICT(owner_id) DO UPDATE SET roster_version=EXCLUDED.roster_version,state=EXCLUDED.state,last_at=EXCLUDED.last_at""",
                o=self.owner,
                v=version,
                state=payload,
                now=now,
            )
            self.fault()  # guard: rollback state, proof, events AND intents
            self.a.q(
                c,
                "INSERT INTO S.account_recovery_events VALUES(:o,:n,:actor,:at,:action,:object,:stopped)",
                o=self.owner,
                n=event.number,
                actor=event.actor,
                at=event.at,
                action=event.action,
                object=event.object_id,
                stopped=event.stopped_case,
            )
            for n in new.outbox[len(old.outbox) :]:
                self.a.q(
                    c,
                    "INSERT INTO S.account_recovery_notices VALUES(:o,:n,:p,:k)",
                    o=self.owner,
                    n=n.event_number,
                    p=n.recipient,
                    k=n.kind,
                )
            self.a.audit(
                c,
                self.owner,
                actor,
                "trusted_" + event.action,
                event.object_id,
                operation,
                now,
            )
            result = {
                "object": str(event.object_id),
                "event": event.number,
                "version": version,
            }
            self.a.record(c, actor, operation, "trusted", values, result)
            return result

    def view(self, token):
        with self.a.db.begin() as c:
            s, now, _, state, version, _, case_version = self.lock(
                c, token, write=False
            )
            actor = s["profile_id"]
            case = state.case
            if not self.a.actor_is(c, self.owner, "superadmin"):
                return {"kind": "unrelated"}
            if actor == self.owner:
                self.a.mfa_session(s)
                return {
                    "kind": "owner",
                    "version": version,
                    "usable_from": ts(state.usable_from),
                    "contacts": [
                        {
                            "invitation": str(x.invitation_id),
                            "person": x.person,
                            "accepted": x.accepted,
                            "expires": ts(x.expires_at),
                        }
                        for x in state.contacts
                    ],
                    "case": str(case.key) if case and case.active(now) else None,
                }
            if actor in self.reviewers and self.a.actor_is(c, actor, "reviewer"):
                self.a.mfa_session(s)
                effective = False
                if case and case.pending_review(now) and case_version == version:
                    r = self.review(c, case.key, case, now)
                    effective = bool(
                        r and r.identity_verified and r.prior_channel_notified
                    )
                return {
                    "kind": "reviewer",
                    "owner": self.owner,
                    "case": str(case.key) if case and case.active(now) else None,
                    "referred": effective,
                }
            own = [
                x
                for x in state.contacts
                if x.person == actor and (x.accepted or now < x.expires_at)
            ]
            if not own:
                return {"kind": "unrelated"}
            return {
                "kind": "participant",
                "owner": self.owner,
                "invitation": str(own[0].invitation_id),
                "accepted": own[0].accepted,
                "case": str(case.key)
                if case and case.active(now) and actor in case.voters
                else None,
                "approved": bool(case and case.active(now) and actor in case.approvals),
            }

    def evidence(
        self,
        token,
        case_id,
        *,
        identity=False,
        delivery_link=None,
        revoke=False,
        operation,
    ):
        """Synthetic provider boundary. Never route HTTP fields here.

        The caller is a designated test verifier with its own MFA session. A
        verified external check and delivery receipt would be separate inputs
        in production; this fixture writes them independently and explicitly.
        """
        key = op_id(case_id)
        with self.a.db.begin() as c:
            s, now, statuses, state, version, _, case_version = self.lock(c, token)
            require(
                self.a.actor_is(c, self.owner, "superadmin"),
                "recovery_unavailable",
                403,
            )
            require(case_version == version, "roster_changed", 409)
            actor = s["profile_id"]
            self.a.mfa_session(s)
            require(
                actor in self.reviewers and self.a.actor_is(c, actor, "reviewer"),
                "denied",
                403,
            )
            case = state.case
            require(
                case
                and case.key == key
                and case.active(now)
                and actor != case.opened_by,
                "recovery_refused",
                409,
            )
            require(
                sum((identity is True, delivery_link is not None, revoke is True)) == 1,
                "invalid_evidence",
                422,
            )
            values = (str(key), identity, delivery_link, revoke)
            if self.a.replay(c, actor, operation, "evidence", values):
                return
            old = self.a.one(
                c,
                "SELECT reviewer_id,revoked_at FROM S.account_recovery_evidence WHERE owner_id=:o AND case_id=:k",
                o=self.owner,
                k=key,
            )
            require(
                old is None
                or (old["reviewer_id"] == actor and old["revoked_at"] is None),
                "evidence_unavailable",
                409,
            )
            if revoke:
                require(old is not None, "evidence_unavailable", 409)
                self.a.q(
                    c,
                    "UPDATE S.account_recovery_evidence SET revoked_at=:now WHERE owner_id=:o AND case_id=:k",
                    o=self.owner,
                    k=key,
                    now=now,
                )
            else:
                if old is None:
                    self.a.q(
                        c,
                        "INSERT INTO S.account_recovery_evidence(owner_id,case_id,reviewer_id) VALUES(:o,:k,:a)",
                        o=self.owner,
                        k=key,
                        a=actor,
                    )
                if identity:
                    self.a.q(
                        c,
                        "UPDATE S.account_recovery_evidence SET identity_verified_at=:now WHERE owner_id=:o AND case_id=:k AND identity_verified_at IS NULL",
                        o=self.owner,
                        k=key,
                        now=now,
                    )
                else:
                    opened = self.a.q(
                        c,
                        "SELECT occurred_at FROM S.account_recovery_events WHERE owner_id=:o AND object_id=:k AND action='open'",
                        o=self.owner,
                        k=key,
                    ).scalar_one()
                    valid = self.a.q(
                        c,
                        "SELECT EXISTS(SELECT FROM S.channel_links WHERE id=:l AND profile_id=:o AND is_active AND verified_at<=:opened)",
                        l=delivery_link,
                        o=self.owner,
                        opened=opened,
                    ).scalar_one()
                    require(valid, "evidence_unavailable", 409)
                    self.a.q(
                        c,
                        "UPDATE S.account_recovery_evidence SET delivery_link_id=:l,delivered_at=:now WHERE owner_id=:o AND case_id=:k AND delivered_at IS NULL",
                        l=delivery_link,
                        now=now,
                        o=self.owner,
                        k=key,
                    )
            self.a.audit(
                c,
                self.owner,
                actor,
                "evidence_revoked"
                if revoke
                else ("evidence_identity" if identity else "evidence_delivery"),
                key,
                operation,
                now,
            )
            self.a.record(c, actor, operation, "evidence", values, {"done": True})
