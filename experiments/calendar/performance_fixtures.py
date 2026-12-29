"""Deterministic synthetic snapshots; setup never timed as a request."""
from dataclasses import replace
from datetime import timedelta
from random import Random

from .calendar_access import AdminRights, BookingAccess, Directory, Membership, Organization, Staff
from .calendar_access_repository import ScopedMemoryRepository
from .calendar_changes import BookingStatus, CalendarState, ChangeKind, Operation
from .calendar_lifecycle import apply_operation
from .calendar_scopes import Authority, CalendarScope, ScopeKind
from .calendar_subscriptions import SubscriptionManager, SubscriptionStatus
from .calendar_feed import CalendarFeed
from .ics_generator import make_uid
from .subscription_repository import DisplayField
from .subscription_test_support import BASE_URL, CONTENT, FULL, GRANT, Clock, Entropy, NOW, NAMESPACE

SEED = 47029
FIELDS = frozenset(DisplayField)


def build(count: int, scenario: str):
    """Seed trusted immutable states upfront, not N quadratic transaction copies.

    Public publish/update paths are exercised separately in mutation tests.
    Each key has matching identity, revision and grant; the template comes
    from the actual reducer. No actual user credentials or personal data.
    """
    rng = Random(SEED)
    org_count = {"A": 1, "B": 100, "C": 1000, "I": 1}.get(scenario, 100)
    staff_count = 10 if scenario in ("E", "F", "G") else 1
    orgs = tuple(Organization(id=i, departments=frozenset({1})) for i in range(1, org_count+1))
    staff = tuple(Staff(organization_id=o.id, id=s, profile_id=1 if (o.id,s)==(1,1) or (scenario=="G" and (o.id,s)==(2,1)) else 10000+o.id*10+s,
                        department=1) for o in orgs for s in range(1, staff_count+1))
    memberships = tuple(Membership(organization_id=o.id, profile_id=1, owner=(scenario!="G" or o.id==3),
                        staff_fields=FIELDS,
                        admin=AdminRights(schedule=True, staff=frozenset({1,2}) if staff_count >= 2 else frozenset({1}),
                                          fields=FIELDS)) for o in orgs) + tuple(Membership(organization_id=o.id,profile_id=20000+o.id,owner=True) for o in orgs)
    # Different scopes for the same profile: role isolation remains explicit.
    scope = CalendarScope(kind=ScopeKind.ORGANIZATION, organizations=frozenset({1}), authority=Authority.OWNER)
    if scenario in ("D","H"):
        scope=CalendarScope()
    elif scenario=="E":
        scope=CalendarScope(kind=ScopeKind.STAFF_SELF, organizations=frozenset({1}))
    elif scenario=="F":
        scope=CalendarScope(kind=ScopeKind.STAFF_GROUP, organizations=frozenset({1}), staff=frozenset({1,2}), authority=Authority.ADMIN)
    elif scenario=="G":
        scope=CalendarScope(kind=ScopeKind.STAFF_SELECTED, organizations=frozenset({1}), staff=frozenset({1}), authority=Authority.ADMIN)
    repo=ScopedMemoryRepository(Directory(revision=1,organizations=orgs,staff=staff,memberships=memberships))
    repo.add_profile(1)
    clock=Clock()
    manager=SubscriptionManager(repo,clock=clock,base_url=BASE_URL,random_bytes=Entropy())
    issued=manager.create(1,name="Benchmark",settings=FULL,scope=scope,request_id="benchmark")
    assert issued.link is not None
    if scenario=="J":
        # Separate legitimate profile creates/rotates/revokes; fixture
        # population is bounded independently of booking count.
        for profile in range(1000,1500):
            repo.add_profile(profile)
            for i in range(3):
                sub=manager.create(profile,name="Synthetic",request_id=f"new{i}").subscription
                manager.set_status(profile,sub.id,expected_revision=sub.revision,status=SubscriptionStatus.REVOKED,request_id=f"revoke{i}")
    # Row counts are intentional. C keeps exactly 100 visible rows at all sizes.
    template=apply_operation(None,Operation(organization_id=1,booking_id=1,operation_id="create",
                    source_revision=1,occurred_at=NOW,kind=ChangeKind.CREATE,content=CONTENT),
                    now=NOW,namespace=NAMESPACE).state
    for i in range(1,count+1):
        if scenario=="A" or scenario=="I":
            oid=1
        elif scenario=="B":
            oid=1+(i-1)%org_count
        else:
            oid=1 if i<=min(100,count) else 2+(i-101)%(org_count-1)
        sid=1 if i<=100 else rng.randint(1,staff_count)
        client=1 if i<=100 and scenario!="H" else 2
        delta=timedelta(days=-365) if scenario=="I" and i>100 else timedelta(days=rng.randrange(1,20))
        starts=NOW+delta
        event=replace(template.event,organization_id=oid,booking_id=i,starts_at=starts,ends_at=starts+timedelta(hours=1))
        key=(oid,i)
        repo._states[key]=replace(template,event=event,uid=make_uid(oid,i,namespace=NAMESPACE))
        repo._access[key]=BookingAccess(organization_id=oid,booking_id=i,source_revision=1,
                                       client_profile_id=client,staff_id=sid,approved=GRANT)
    return repo,clock,manager,CalendarFeed(repo,clock=clock,namespace=NAMESPACE),issued.link.token,scope
