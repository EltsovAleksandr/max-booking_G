"""Supplemental separate instrumentation; no timing claims for instrumented run."""
import argparse
import gc
import json
import resource
import tracemalloc
from dataclasses import replace
from datetime import timedelta
from unittest.mock import patch

from .benchmark_calendar_performance import elapsed, stats
from .calendar_access import AccessPolicy
from .calendar_changes import ChangeKind, Operation
from .performance_fixtures import build
from .subscription_test_support import CONTENT, NAMESPACE, NOW


def run(n, scenario, repeats):
    repo,clock,manager,feed,token,scope=build(n,scenario)
    gc.collect()
    rss_before=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    tracemalloc.start()
    r=feed.get(token)
    retained,cold_peak=tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert r.status==200
    count=0
    original=AccessPolicy.booking_grant
    def counted(self,*args,**kwargs):
        nonlocal count
        count+=1
        return original(self,*args,**kwargs)
    with patch.object(AccessPolicy,"booking_grant",counted):
        r=feed.get(token)
    assert r.status==200
    uses=[]
    record_use=repo.record_use
    def measured_use(*args,**kwargs):
        result,ms=elapsed(lambda:record_use(*args,**kwargs))
        uses.append(ms)
        return result
    with patch.object(repo,"record_use",measured_use):
        for i in range(repeats):
            clock.now=NOW+timedelta(seconds=i+1)
            assert feed.get(token).status==200
    # Return clock to original only after activity measurement. Management
    # timestamps are still the original NOW, last_used_at stays monotonic.
    clock.now=NOW
    mutation={key:[] for key in ("empty_write_tx","publish_update","configure")}
    sub=manager.list(1)[0]
    for i in range(repeats):
        def empty():
            with repo.transaction():pass
        _,ms=elapsed(empty);mutation["empty_write_tx"].append(ms)
        old=repo._access[(1,1)]
        content=replace(CONTENT,service=f"Synthetic update {i}")
        op=Operation(organization_id=1,booking_id=1,operation_id=f"benchmark-update-{i}",
            source_revision=old.source_revision+1,occurred_at=NOW,kind=ChangeKind.UPDATE,content=content)
        _,ms=elapsed(lambda:repo.publish_booking(op,replace(old,source_revision=op.source_revision),
            now=NOW,namespace=NAMESPACE));mutation["publish_update"].append(ms)
        sub,ms=elapsed(lambda:manager.configure(1,sub.id,expected_revision=sub.revision,name=f"Name {i}"))
        mutation["configure"].append(ms)
    print(json.dumps(dict(scenario=scenario,count=n,grant_checks_both_snapshots=count,
        cold_alloc_retained=retained,cold_alloc_peak=cold_peak,actual_activity_write=stats(uses),
        process_peak_rss_before_kib=rss_before,process_peak_rss_after_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        mutations={k:stats(v) for k,v in mutation.items()})),flush=True)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--counts",nargs="+",type=int,default=[1000,10000,50000,100000])
    parser.add_argument("--scenario",default="C")
    parser.add_argument("--repeats",type=int,default=5)
    args=parser.parse_args()
    for n in args.counts:run(n,args.scenario,args.repeats)

if __name__=="__main__":main()
