"""One protected profile, synthetic server assertions, no login or reset operation.

The aggregate, its clock, its reviewer list and Proof are internal test inputs.
Never construct any of them from request fields. No persistence across restarts.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from threading import Lock
from uuid import UUID, uuid4


class Refused(Exception):
    """Internal reason for tests. Never return it to an unauthenticated caller."""


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise Refused(reason)


def profile(value: int) -> bool:
    return type(value) is int and value > 0


def utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("aware datetime required")
    return value.astimezone(UTC)


@dataclass(frozen=True)
class Policy:
    """Trial defaults only. No zero-delay mode."""

    invitation: timedelta = timedelta(days=7)
    maturity: timedelta = timedelta(days=7)
    waiting: timedelta = timedelta(hours=72)
    lifetime: timedelta = timedelta(days=14)
    freshness: timedelta = timedelta(minutes=5)

    def __post_init__(self) -> None:
        for period in (
            self.invitation,
            self.maturity,
            self.waiting,
            self.lifetime,
            self.freshness,
        ):
            if type(period) is not timedelta or period <= timedelta(0):
                raise ValueError("positive intervals required")
        if self.lifetime <= self.waiting:
            raise ValueError("no time for review")


@dataclass(frozen=True)
class Proof:
    """Fixture for a recent, independent MFA check by a trusted server adapter."""

    actor: int
    checked_at: datetime


@dataclass(frozen=True)
class Review:
    """Synthetic, case-bound result from external checks, never user-supplied."""

    owner: int
    reviewer: int
    case_id: UUID
    identity_verified: bool
    prior_channel_notified: bool


@dataclass(frozen=True)
class Contact:
    invitation_id: UUID
    person: int
    expires_at: datetime
    accepted: bool = False


@dataclass(frozen=True)
class Case:
    key: UUID
    opened_by: int
    voters: frozenset[int]
    expires_at: datetime
    approvals: frozenset[int] = frozenset()
    checked_by: int | None = None
    review_from: datetime | None = None
    referred_at: datetime | None = None
    stopped: bool = False

    @property
    def required(self) -> int:
        return min(2, len(self.voters))

    def active(self, now: datetime) -> bool:
        return not self.stopped and now < self.expires_at

    def pending_review(self, now: datetime) -> bool:
        return self.active(now) and self.referred_at is not None


@dataclass(frozen=True)
class State:
    contacts: tuple[Contact, ...] = ()
    usable_from: datetime | None = None
    case: Case | None = None

    @property
    def voters(self) -> frozenset[int]:
        return frozenset(c.person for c in self.contacts if c.accepted)

    def current(self, key: UUID, now: datetime) -> Case:
        if self.case is None or self.case.key != key or not self.case.active(now):
            raise Refused("inactive")
        return self.case

    def change_roster(self, contacts: tuple[Contact, ...]) -> "State":
        # A previous vote or referral must never survive a change of trusted people.
        case = replace(self.case, stopped=True) if self.case else None
        return State(contacts, None, case)


@dataclass(frozen=True)
class Event:
    number: int
    at: datetime
    actor: int
    action: str
    object_id: UUID
    stopped_case: UUID | None


@dataclass(frozen=True)
class Notice:
    """Routing intent only. The protected profile uses all prior verified channels."""

    event_number: int
    recipient: int
    kind: str


@dataclass(frozen=True)
class Snapshot:
    state: State = State()
    audit: tuple[Event, ...] = ()
    outbox: tuple[Notice, ...] = ()


@dataclass(frozen=True)
class Change:
    state: State
    action: str
    key: UUID
    notify: frozenset[int] = frozenset()


class Recovery:
    """Single-process simulator. Mutations never return credentials or other profiles."""

    def __init__(
        self,
        owner: int,
        reviewers: frozenset[int],
        *,
        clock: Callable[[], datetime],
        review_for: Callable[[UUID], Review | None],
        policy: Policy = Policy(),
    ):
        if not profile(owner) or any(not profile(p) or p == owner for p in reviewers):
            raise ValueError("invalid principal")
        self._owner = owner
        self._reviewers = frozenset(reviewers)
        self._clock = clock
        self._policy = policy
        self._review_for = review_for
        self._snapshot = Snapshot()
        self._lock = Lock()
        self._last: datetime | None = None

    def inspect_for_test(self) -> Snapshot:
        """Internal immutable diagnostics. Never expose this as a user response."""
        with self._lock:
            return self._snapshot

    def _apply(
        self, proof: Proof, decide: Callable[[State, int, datetime], Change]
    ) -> UUID:
        with self._lock:
            now = utc(self._clock())
            require(self._last is None or now >= self._last, "clock rollback")
            self._last = now
            require(type(proof) is Proof and profile(proof.actor), "actor")
            require(
                timedelta(0) <= now - utc(proof.checked_at) < self._policy.freshness,
                "step up",
            )
            before = self._snapshot
            change = decide(before.state, proof.actor, now)
            old, new = before.state.case, change.state.case
            stopped = (
                old.key if old and old.active(now) and new and new.stopped else None
            )
            event = Event(
                len(before.audit) + 1,
                now,
                proof.actor,
                change.action,
                change.key,
                stopped,
            )
            notices = [
                Notice(event.number, person, change.action)
                for person in sorted(change.notify | {self._owner})
            ]
            if stopped and old:
                notices += [
                    Notice(event.number, person, "case_closed")
                    for person in sorted(old.voters)
                ]
            self._snapshot = Snapshot(
                change.state, before.audit + (event,), before.outbox + tuple(notices)
            )
            return change.key

    def invite(self, proof: Proof, person: int) -> UUID:
        def command(state: State, actor: int, now: datetime) -> Change:
            require(actor == self._owner, "owner only")
            require(
                profile(person) and person != actor and person not in self._reviewers,
                "ineligible",
            )
            contacts = tuple(
                c for c in state.contacts if c.accepted or now < c.expires_at
            )
            require(all(c.person != person for c in contacts), "duplicate")
            require(len(contacts) < 3, "full")
            contact = Contact(uuid4(), person, now + self._policy.invitation)
            return Change(
                replace(state, contacts=contacts + (contact,)),
                "invite",
                contact.invitation_id,
                frozenset({person}),
            )

        return self._apply(proof, command)

    @staticmethod
    def _find(state: State, key: UUID, now: datetime) -> Contact:
        for contact in state.contacts:
            if contact.invitation_id == key and (
                contact.accepted or now < contact.expires_at
            ):
                return contact
        raise Refused("inactive")

    def accept(self, proof: Proof, invitation: UUID) -> None:
        def command(state: State, actor: int, now: datetime) -> Change:
            contact = self._find(state, invitation, now)
            require(
                actor == contact.person and not contact.accepted, "invited person only"
            )
            contacts = tuple(
                replace(c, accepted=True) if c == contact else c for c in state.contacts
            )
            return Change(
                state.change_roster(contacts), "accept", invitation, frozenset({actor})
            )

        self._apply(proof, command)

    def remove(self, proof: Proof, invitation: UUID) -> None:
        """Decline, withdraw consent or remove. Only a fresh owner action may re-arm."""

        def command(state: State, actor: int, now: datetime) -> Change:
            contact = self._find(state, invitation, now)
            require(actor in {contact.person, self._owner}, "unrelated")
            contacts = tuple(c for c in state.contacts if c != contact)
            updated = (
                state.change_roster(contacts)
                if contact.accepted
                else replace(state, contacts=contacts)
            )
            return Change(updated, "remove", invitation, frozenset({contact.person}))

        self._apply(proof, command)

    def arm(self, proof: Proof, expected: frozenset[UUID]) -> None:
        def command(state: State, actor: int, now: datetime) -> Change:
            require(actor == self._owner and state.usable_from is None, "not allowed")
            accepted = frozenset(c.invitation_id for c in state.contacts if c.accepted)
            require(bool(accepted) and accepted == expected, "roster changed")
            return Change(
                replace(state, usable_from=now + self._policy.maturity),
                "arm",
                uuid4(),
                state.voters,
            )

        self._apply(proof, command)

    def open_case(self, proof: Proof) -> UUID:
        """An intake reviewer starts a case without using the lost owner device."""

        def command(state: State, actor: int, now: datetime) -> Change:
            require(actor in self._reviewers, "intake only")
            require(state.case is None or not state.case.active(now), "busy")
            require(
                bool(state.voters)
                and state.usable_from is not None
                and now >= state.usable_from,
                "unavailable",
            )
            case = Case(uuid4(), actor, state.voters, now + self._policy.lifetime)
            return Change(replace(state, case=case), "open", case.key, case.voters)

        return self._apply(proof, command)

    def approve(self, proof: Proof, key: UUID) -> None:
        def command(state: State, actor: int, now: datetime) -> Change:
            case = state.current(key, now)
            require(
                actor in case.voters and actor not in case.approvals, "ineligible vote"
            )
            require(case.review_from is None, "voting closed")
            return Change(
                replace(state, case=replace(case, approvals=case.approvals | {actor})),
                "approve",
                key,
            )

        self._apply(proof, command)

    def _check_review(self, reviewer: int, key: UUID) -> None:
        # A local fixture lookup, with no I/O while holding the aggregate lock.
        evidence = self._review_for(key)
        require(
            type(evidence) is Review
            and profile(evidence.owner)
            and evidence.owner == self._owner
            and profile(evidence.reviewer)
            and evidence.reviewer == reviewer
            and evidence.case_id == key
            and evidence.identity_verified is True
            and evidence.prior_channel_notified is True,
            "missing review",
        )

    def attest(self, proof: Proof, key: UUID) -> None:
        """Simulate a separate identity and notification review. No verification adapter yet."""

        def command(state: State, actor: int, now: datetime) -> Change:
            case = state.current(key, now)
            require(
                actor in self._reviewers and actor != case.opened_by,
                "independent review",
            )
            require(
                len(case.approvals) >= case.required and case.checked_by is None,
                "not ready",
            )
            self._check_review(actor, key)
            start = now + self._policy.waiting
            require(start < case.expires_at, "too late")
            checked = replace(case, checked_by=actor, review_from=start)
            return Change(replace(state, case=checked), "waiting", key)

        self._apply(proof, command)

    def stop(self, proof: Proof, key: UUID) -> None:
        """One objection suffices, even after quorum or referral."""

        def command(state: State, actor: int, now: datetime) -> Change:
            case = state.current(key, now)
            require(
                actor == self._owner
                or actor in case.voters
                or actor in self._reviewers,
                "unrelated",
            )
            return Change(replace(state, case=replace(case, stopped=True)), "stop", key)

        self._apply(proof, command)

    def refer(self, proof: Proof, key: UUID) -> None:
        """Record one revocable referral for further review. This is the end of the demo."""

        def command(state: State, actor: int, now: datetime) -> Change:
            case = state.current(key, now)
            require(actor == case.opened_by and actor in self._reviewers, "intake only")
            require(
                case.review_from is not None
                and now >= case.review_from
                and case.referred_at is None,
                "not ready",
            )
            if (
                case.checked_by is None
                or case.checked_by not in self._reviewers
                or case.checked_by == actor
            ):
                raise Refused("independent review")
            self._check_review(case.checked_by, key)
            require(
                case.voters == state.voters
                and len(case.approvals & state.voters) >= case.required,
                "quorum",
            )
            return Change(
                replace(state, case=replace(case, referred_at=now)), "refer", key
            )

        self._apply(proof, command)
