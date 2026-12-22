"""Descriptive block-level comparison, paired AB/BA cycles."""
import json, statistics as stats
from pathlib import Path
from math import sqrt

ROOT = Path(__file__).resolve().parents[1] / 'results'

def compare(data):
    assert len(data)==40
    out={}
    for level in ('ONE','QUORUM'):
        a=sorted((x for x in data if x['level']==level),key=lambda x:x['round'])
        assert [x['round'] for x in a]==list(range(1,21))
        assert all(not x['errors'] and x['seconds']>=30 for x in a)
        count=sum(x['attempts'] for x in a)
        miss=sum(x['misses'] for x in a)
        t=sum(x['seconds'] for x in a)
        out[level]=dict(attempts=count, misses=miss, seconds=t, rate=(count-miss)/t,
                        sd=stats.stdev(x['pairs_s'] for x in a))
        for op in ('read','write'):
            out[level][op]=sum(x[op+'_mean']*x['attempts'] for x in a)/count
            out[level][op+'_p95']=stats.mean(x[op+'_p95'] for x in a)
    assert [x['level'] for x in data]==['ONE','QUORUM','QUORUM','ONE']*10
    for field in ('pairs_s','write_mean'):
        diffs=[]
        for i in range(0,40,4):
            a,b,c,d=[x[field] for x in data[i:i+4]]
            diffs.append((a+d-b-c)/2)
        mean=stats.mean(diffs)
        half=2.262157*stats.stdev(diffs)/sqrt(10)
        out[field+'_contrast']=dict(mean=mean,lo=mean-half,hi=mean+half,cycles=diffs)
    return out

if __name__=='__main__':
    out={m:compare(json.loads((ROOT/(m+'.json')).read_text())) for m in ['healthy','down']}
    (ROOT/'comparison.json').write_text(json.dumps(out,indent=2))
    print(json.dumps(out))
