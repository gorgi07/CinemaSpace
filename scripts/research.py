"""Run from the host with Docker Compose. Results live beside the previous benchmark."""
import json, sys, subprocess
from pathlib import Path
from run_experiments import ROOT, compose, wait_for_ring

out=ROOT/'results'
out.mkdir(exist_ok=True)
def save(name, value):
    (out/(name+'.json')).write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf8')

def series(mode, resume=False):
    if not resume:
        subprocess.run(['docker','compose','exec','-T','-e','PYTHONPATH=/code','api',
                        'python','/scripts/measure.py',mode],cwd=ROOT,check=True)
    data=json.loads((ROOT/'scripts'/(mode+'.json')).read_text())
    assert len(data)==(24 if mode=='scale' else 40)
    save(mode,data)

def control():
    return json.loads(compose('exec','-T','-e','PYTHONPATH=/code','api',
                              'python','/scripts/probe_all.py').stdout)

if __name__=='__main__':
    report={}
    report['before']=wait_for_ring(3,0)
    series('healthy','--healthy-done' in sys.argv)
    report['before_all']=control()
    save('ring',report)
    try:
        compose('stop','scylla3',timeout=150,capture=False)
        report['down']=wait_for_ring(2,1)
        report['down_all']=control()
        save('ring',report)
        series('down')
    finally:
        compose('start','scylla3',timeout=150,capture=False)
        report['after']=wait_for_ring(3,0)
        save('ring',report)
    report['after_all']=control()
    save('ring',report)
    series('scale')
    subprocess.run([sys.executable,'scripts/tombstones.py'],cwd=ROOT,check=True)
