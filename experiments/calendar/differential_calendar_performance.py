"""Cross-version runner. Execute from each checkout with same seed; diff stdout.
Only hashes of synthetic responses and metadata leave process, never tokens/ICS.
"""
import argparse
from dataclasses import asdict, replace
from datetime import timedelta
from hashlib import sha256
import json
from random import Random

from .calendar_access import AdminRights, OrganizationStatus
from .calendar_changes import ChangeKind
from .calendar_scopes import Authority, CalendarScope, ScopeKind
from .calendar_subscriptions import Detail, SubscriptionStatus
from .subscription_repository import DisplayField
from .subscription_test_support import FULL, NOW, GRANT
from .test_calendar_management import ManagementTests

SEED=47029

def digest(value):
    return sha256(json.dumps(value,default=str,sort_keys=True,ensure_ascii=False).encode()).hexdigest()

def scenario(rng: Random, number: int):
    f=ManagementTests()
    f.setUp()
    f.member_update(3,admin=AdminRights(schedule=True,staff=frozenset({1,2}),
        fields=frozenset(x for x in DisplayField if rng.randrange(2))))
    f.directory_update(staff=tuple(replace(s,color="#ABCDEF",display_name="Synthetic") for s in f.d.staff))
    for oid in range(1,5):
        for bid in range(1,1+rng.randrange(1,5)):
            sid=1 if oid==1 else rng.randrange(1,3)
            fields=frozenset(x for x in DisplayField if rng.randrange(2))
            f.publish(oid,bid,staff=sid,client=rng.randrange(1,3),approved=replace(GRANT,fields=fields))
    f.put_blocks(f.block(),f.block(personal=True,id=2))
    if rng.randrange(2): f.consent(True)
    scopes=[CalendarScope(),f.scope(ScopeKind.STAFF_SELF,2),
        f.scope(ScopeKind.STAFF_GROUP,3,staff=frozenset({1,2}),authority=Authority.ADMIN),
        f.scope(ScopeKind.ORGANIZATION,4),CalendarScope(kind=ScopeKind.PERSONAL_BUSY)]
    selected=scopes[number%len(scopes)]
    settings=replace(FULL,timezone=rng.choice(("UTC","Europe/Moscow","America/New_York","Asia/Vladivostok")),
        detail=rng.choice(list(Detail)),past_days=rng.randrange(0,6),future_days=rng.randrange(0,6),
        show_staff=bool(rng.randrange(2)),show_organization=bool(rng.randrange(2)),
        show_reminders=bool(rng.randrange(2)),color=rng.choice((None,"#123456")))
    sub=f.issue(selected,settings=settings)
    other=f.issue(CalendarScope(),profile=2)
    responses=[]
    def capture(issued,tag=None):
        response=f.read(issued,tag)
        responses.append((response.status,response.headers,sha256(response.body).hexdigest(),
                          response.body.count(b"BEGIN:VEVENT\r\n")))
        return dict(response.headers).get("ETag")
    tag=capture(sub);capture(sub,tag);capture(other)
    # Mutations use actual public API, not benchmark seed data.
    key=(3,1)
    old=f.repo._access[key]
    f.clock.now=NOW+timedelta(days=rng.randrange(0,5),minutes=1)
    f.publish(3,1,staff=old.staff_id,client=old.client_profile_id,revision=2,kind=ChangeKind.UPDATE)
    if rng.randrange(2):
        f.publish(3,1,staff=old.staff_id,client=old.client_profile_id,revision=3,kind=ChangeKind.CANCEL_OWNER)
    capture(sub,tag)
    # Partial permissions, archive/restore, revocation and changed settings.
    if number%3==0:
        f.member_update(3,admin=AdminRights(schedule=True,staff=frozenset({1}),fields=frozenset()))
    elif number%3==1:
        f.org_status(4,OrganizationStatus.ARCHIVED)
    else:
        f.manager.configure(1,sub.subscription.id,expected_revision=f.owned(sub).revision,
            settings=replace(settings,show_reminders=False),request_id="configure")
    capture(sub,tag);capture(other)
    if f.owned(sub).status is SubscriptionStatus.ACTIVE:
        new=f.rotate(sub,request="rotation")
        capture(sub,tag);capture(new)
    f.manager.revoke_all(1,request_id="bulk")
    capture(sub,tag);capture(other)
    # asdict is safe here: these are synthetic subscription/audit/notice DTOs,
    # not token store records. Emit only a digest.
    return digest([responses,[asdict(s) for p in (1,2) for s in f.manager.list(p)],
        [asdict(x) for x in f.repo.management_audit_entries()],
        [asdict(x) for x in f.repo.pending_notifications()]])

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--cases",type=int,default=1000)
    args=parser.parse_args()
    rng=Random(SEED)
    for i in range(args.cases):
        print(i,scenario(rng,i),flush=True)

if __name__=="__main__":main()
