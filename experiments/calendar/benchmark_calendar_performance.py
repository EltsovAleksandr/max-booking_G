"""Run from repository root; JSON lines contain metrics, not credentials or ICS."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import gc
import json
import math
import os
import platform
import resource
from statistics import median
from threading import Barrier, RLock, local
from time import perf_counter
import tracemalloc
from unittest.mock import patch

from icalendar import Calendar
from .performance_fixtures import build
from . import calendar_feed

def elapsed(fn):
    start=perf_counter()
    result=fn()
    return result,(perf_counter()-start)*1000

def stats(values):
    ordered=sorted(values)
    return dict(n=len(values),minimum=round(ordered[0],4),median=round(median(values),4),
                p95=round(ordered[math.ceil(.95*len(values))-1],4) if len(values)>=20 else None,
                maximum=round(ordered[-1],4))

class Meter:
    """Independent profiling pass: outermost lock hold, all acquisitions wait."""
    def __init__(self):
        self.lock=RLock(); self.tls=local(); self.wait=[]; self.hold=[]
    def __enter__(self):
        s=perf_counter(); self.lock.acquire(); self.wait.append((perf_counter()-s)*1000)
        depth=getattr(self.tls,"depth",0)
        if not depth:self.tls.start=perf_counter()
        self.tls.depth=depth+1
        return self
    def __exit__(self,*args):
        self.tls.depth-=1
        if not self.tls.depth:self.hold.append((perf_counter()-self.tls.start)*1000)
        self.lock.release()

def profile(repo,feed,token):
    times={}
    def timed(name,fn):
        def call(*args,**kwargs):
            result,t=elapsed(lambda:fn(*args,**kwargs))
            times[name]=times.get(name,0)+t
            return result
        return call
    lock=repo._lock
    meter=Meter()
    repo._lock=meter
    try:
        # Distinct diagnostic pass, not included in request timings.
        with patch.object(repo,"feed_snapshot",timed("authorized_snapshot_ms",repo.feed_snapshot)), \
             patch.object(repo,"validate_scope",timed("scope_ms",repo.validate_scope)), \
             patch.object(repo,"record_use",timed("last_use_ms",repo.record_use)), \
             patch.object(calendar_feed,"render_feed",timed("render_ms",calendar_feed.render_feed)), \
             patch.object(calendar_feed,"sha256",timed("hash_constructor_ms",calendar_feed.sha256)):
            response=feed.get(token)
            assert response.status==200
        times["lock_hold_ms"]=sum(meter.hold);times["lock_wait_ms"]=sum(meter.wait)
        return {k:round(v,4) for k,v in times.items()}
    finally:repo._lock=lock

def run(count, scenario, repeats, memory):
    gc.collect()
    fixture,setup=elapsed(lambda:build(count,scenario))
    repo,_,_,feed,token,_=fixture
    cold,cold_ms=elapsed(lambda:feed.get(token)); assert cold.status==200
    tag=dict(cold.headers)["ETag"]
    visible=cold.body.count(b"BEGIN:VEVENT\r\n")
    expected=count if scenario=="A" else ((count+99)//100 if scenario=="B" else (0 if scenario=="H" else min(count,100)))
    assert visible==expected,(scenario,count,visible,expected)
    assert len(Calendar.from_ical(cold.body).walk("VEVENT"))==visible
    del cold
    durations=[]; conditional=[]; denied=[]
    for _ in range(repeats):
        r,t=elapsed(lambda:feed.get(token));assert r.status==200 and dict(r.headers)["ETag"]==tag
        durations.append(t)
        r304,t=elapsed(lambda:feed.get(token,if_none_match=tag));assert r304.status==304 and not r304.body
        conditional.append(t)
        r404,t=elapsed(lambda:feed.get("A"*43,if_none_match=tag));assert r404.status==404
        denied.append(t)
    phases=profile(repo,feed,token)
    peak=None
    if memory and (scenario!="A" or count<=10000):
        gc.collect();tracemalloc.start()
        resp=feed.get(token);assert resp.status==200
        _,peak=tracemalloc.get_traced_memory();tracemalloc.stop()
    print(json.dumps(dict(scenario=scenario,count=count,visible=visible,setup_ms=round(setup,3),cold_ms=round(cold_ms,3),
        response=stats(durations),conditional=stats(conditional),denied=stats(denied),size=len(r.body),
        tag=tag,peak_request_bytes=peak,process_peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        phases=phases,records=len(repo._records),audit=len(repo._management_audit),outbox=len(repo._notices)),sort_keys=True),flush=True)

def concurrent(count,workers,mode,measure_lock=False):
    repo,_,manager,feed,token,scope=build(count,"C")
    if mode=="same":
        tokens=[token]*workers
    else:
        tokens=[]
        # Per-profile quota remains authoritative; different subscriptions for
        # one profile use <=10, different organizations use distinct profiles.
        from .calendar_scopes import CalendarScope,ScopeKind,Authority
        for i in range(workers):
            if mode=="profile" and i>=9:tokens.append(tokens[i%9]);continue
            if mode=="profile":
                issued=manager.create(1,name="Synthetic",scope=scope,request_id=f"parallel{i}")
            else:
                oid=i+1
                profile=20000+oid
                repo.add_profile(profile)
                other=CalendarScope(kind=ScopeKind.ORGANIZATION,organizations=frozenset({oid}),authority=Authority.OWNER)
                issued=manager.create(profile,name="Synthetic",scope=other,request_id="parallel")
            assert issued.link is not None;tokens.append(issued.link.token)
    tags=[dict(feed.get(t).headers)["ETag"] for t in tokens]
    meter=Meter() if measure_lock else None
    if meter is not None:repo._lock=meter
    barrier=Barrier(workers+1)
    def worker(i):
        barrier.wait(timeout=60)
        response,ms=elapsed(lambda:feed.get(tokens[i],if_none_match=tags[i] if i%2 else None))
        return response.status,ms
    with ThreadPoolExecutor(workers) as pool:
        futures=[pool.submit(worker,i) for i in range(workers)]
        start=perf_counter();barrier.wait(timeout=60)
        results=[f.result(timeout=120) for f in futures]
        seconds=perf_counter()-start
    print(json.dumps(dict(concurrency=workers,mode=mode,count=count,elapsed_ms=round(seconds*1000,3),
        latency=stats([ms for _,ms in results]),throughput=round(workers/seconds,3),
        statuses={str(s):sum(v==s for v,_ in results) for s in {v for v,_ in results}},
        lock_wait=stats(meter.wait) if meter is not None else None,
        lock_hold=stats(meter.hold) if meter is not None else None)),flush=True)
    assert all(v==(304 if i%2 else 200) for i,(v,_) in enumerate(results))

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--counts",nargs="+",type=int,default=[1000,10000,50000,100000])
    parser.add_argument("--scenarios",default="ABCDEFGHIJ")
    parser.add_argument("--repeats",type=int,default=3)
    parser.add_argument("--memory",action="store_true")
    parser.add_argument("--concurrent",action="store_true")
    parser.add_argument("--locks-only",action="store_true")
    args=parser.parse_args()
    print(json.dumps(dict(python=platform.python_version(),os=platform.platform(),cpu=os.cpu_count(),pid=os.getpid(),seed=47029)),flush=True)
    if args.locks_only:
        for mode in ("same","profile","other"):
            concurrent(10000,50,mode,measure_lock=True)
        return
    for count in args.counts:
        for scenario in args.scenarios:
            run(count,scenario,args.repeats,args.memory)
    if args.concurrent:
        for n in (1,5,10,25,50,100):
            for mode in ("same","profile","other"):
                concurrent(10000,n,mode)
if __name__=="__main__":main()
