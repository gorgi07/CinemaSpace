"""Run in the API container. One client per worker, one outstanding operation per client."""
import json, os, sys, random, math
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from datetime import datetime, UTC, timedelta
from time import perf_counter
from uuid import uuid4
from collections import Counter
from cassandra import ConsistencyLevel as CL
from app.events import BusinessEvent, ScyllaEventStore
from scylla_bench import measure

store = ScyllaEventStore(os.environ['SCYLLA_CONTACT_POINTS'].split(','), keyspace='cinema_lab_experiment')
ms = timedelta(milliseconds=1)

def run(n, seconds, level, r):
    key = uuid4().hex
    base = datetime.now(UTC).replace(microsecond=0)
    consistency = getattr(CL, level)
    def start():
        nonlocal begin
        begin = perf_counter()
    begin = 0
    barrier = Barrier(n, action=start)
    def worker(i):
        writes, reads, errors, misses = [], [], Counter(), 0
        barrier.wait()
        while perf_counter() < begin + seconds:
            t = base + i * ms
            e = BusinessEvent("notification.send", key, str(i % 32), occurred_at=t)
            w, _ = measure(lambda: store.record(e, consistency=consistency))
            q, page = measure(lambda: store.query("result", key, t, t+ms, limit=1, consistency=CL.QUORUM))
            if not w.error and not q.error and not any(x.id == e.id for x in page.items):
                misses += 1
            for kind, timing, dest in [('w',w,writes), ('r',q,reads)]:
                if timing.error:
                    errors[kind+timing.error] += 1
                else:
                    dest.append(timing.seconds*1000)
            i += n
        return writes, reads, errors, misses, i//n, perf_counter()
    with ThreadPoolExecutor(max_workers=n) as pool:
        rows = list(pool.map(worker, range(n)))
    elapsed = max(x[-1] for x in rows)-begin
    errors = sum((x[2] for x in rows),Counter())
    misses = sum(x[3] for x in rows)
    attempts = sum(x[4] for x in rows)
    if errors:
        raise RuntimeError(errors)
    out = dict(workers=n, round=r, level=level, seconds=elapsed, attempts=attempts,
               errors=dict(errors), misses=misses, pairs_s=(attempts-misses)/elapsed,
               key=key, base=base.isoformat())
    for j,k in enumerate(['write','read']):
        a = sorted(v for x in rows for v in x[j])
        out[k+'_mean'] = sum(a)/len(a)
        out[k+'_p95'] = a[math.ceil(.95*len(a))-1]
    return out

def series(mode):
    store.connect()
    for cl in ['ONE','QUORUM']:
        run(1,5,cl,0)
    if mode=='scale':
        rng=random.Random(2205)
        for r in range(1,4):
            sizes=[1,2,4,8,16,32,64,128]
            rng.shuffle(sizes)
            for n in sizes:
                run(n,2,'ONE',0)
                yield run(n,10,'ONE',r)
    else:
        for r in range(1,21):
            for cl in (['ONE','QUORUM'] if r%2 else ['QUORUM','ONE']):
                yield run(1,30,cl,r)

if __name__=='__main__':
    mode = sys.argv[1]
    assert mode in ('healthy','down','scale')
    data=[]
    try:
        for row in series(mode):
            data.append(row)
            path='/scripts/'+mode+'.json'
            with open(path,'w') as f:
                json.dump(data,f,indent=2)
            print(mode, row['round'], row['level'], row['workers'], round(row['pairs_s'],2),flush=True)
    finally:
        store.close()
