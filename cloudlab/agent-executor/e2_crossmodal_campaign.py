"""Prepare the single pinned Pillow wheel and launch one CPU mock acceptance."""
import argparse
import datetime as dt
import hashlib
import io
import json
from pathlib import Path
import tarfile
import time

import e2_campaign
import task8_measure as m


def main():
    p=argparse.ArgumentParser();p.add_argument('--config',type=Path,required=True);p.add_argument('--outdir',type=Path,required=True)
    p.add_argument('--wheel',type=Path,required=True);p.add_argument('--wait-for',type=Path);a=p.parse_args();c=m.cl.config(a.config)
    if a.wait_for:
        prior=json.loads((a.wait_for/'prepared.json').read_text());deadline=time.monotonic()+1800
        while time.monotonic()<deadline:
            status=json.loads(m.remote(c,'node0',f"from pathlib import Path;import json;p=Path({prior['remote']!r})/'results/results.json';print(json.dumps(json.loads(p.read_text())['status']))"))
            if status=='completed':break
            if status=='failed':raise RuntimeError('Previous E2 capability test failed; recover before advancing')
            time.sleep(10)
        else:raise TimeoutError('Prior E2 batch still running')
    if dt.datetime.fromisoformat(c['EXPIRES_AT'])-dt.datetime.now(dt.timezone.utc)<dt.timedelta(hours=2):raise ValueError('Cleanup reserve')
    if not a.wheel.name.startswith('pillow-12.0.0-cp312-cp312-') or not a.wheel.is_file():raise ValueError('Pinned Python3.12 Pillow wheel required')
    root=a.outdir.absolute();root.mkdir(parents=True,mode=0o700,exist_ok=False)
    bundle=io.BytesIO()
    with tarfile.open(fileobj=bundle,mode='w:gz') as t:t.add(a.wheel,arcname='wheels/'+a.wheel.name)
    raw=bundle.getvalue();digest=hashlib.sha256(raw).hexdigest();remote=m.REMOTE+'/e2-cross-'+hashlib.sha256(str(root).encode()).hexdigest()[:12]
    code=io.BytesIO()
    with tarfile.open(fileobj=code,mode='w:gz') as t:
        for name in e2_campaign.FILES:t.add(e2_campaign.HERE/name,arcname=name)
    m.remote(c,'node0',f'''from pathlib import Path
import sys,tarfile
assert Path('{m.REMOTE}/owner').read_text().strip()=='colocation-cloudlab-v1'
p=Path({remote!r});p.mkdir(mode=0o700);(p/'code').mkdir(mode=0o700)
with tarfile.open(fileobj=sys.stdin.buffer,mode='r|gz') as t:t.extractall(p/'code',filter='data')
''',code.getvalue())
    m.remote(c,'node0',f'''from pathlib import Path
import sys,hashlib
data=sys.stdin.buffer.read();assert hashlib.sha256(data).hexdigest()=={digest!r}
p=Path({remote!r})/'pillow.tar.gz';p.write_bytes(data);p.chmod(0o600)
''',raw,timeout=180)
    prepared={'root':str(root),'remote':remote,'source_sha256':{n:hashlib.sha256((e2_campaign.HERE/n).read_bytes()).hexdigest() for n in e2_campaign.FILES},
        'pillow_wheel':{a.wheel.name:hashlib.sha256(a.wheel.read_bytes()).hexdigest()},'dependency_bundle_sha256':digest,
        'scope':'One CPU-only synthetic text/vision HTTP plumbing test; no actual model inference','paid_model_calls':0}
    (root/'prepared.json').write_text(json.dumps(prepared,indent=2)+'\n')
    launched=json.loads(m.remote(c,'node0',f'''from pathlib import Path
import subprocess,os,json
p=Path({remote!r});assert not (p/'controller.json').exists()
context=subprocess.check_output(['kubectl','--kubeconfig=/etc/kubernetes/admin.conf','config','current-context'],text=True).strip()
args=['python3','-u',str(p/'code/e2_crossmodal_run.py'),'--context',context,'--outdir',str(p/'results'),'--exclusive-pools',
 '--bundle',str(p/'pillow.tar.gz'),'--bundle-sha256',{digest!r},'--expires-at',{c['EXPIRES_AT']!r}]
with (p/'controller.log').open('xb') as log:process=subprocess.Popen(args,stdin=subprocess.DEVNULL,stdout=log,stderr=log,start_new_session=True,env={{**os.environ,'KUBECONFIG':'/etc/kubernetes/admin.conf'}})
r={{'pid':process.pid,'command':args}};(p/'controller.json').write_text(json.dumps(r,indent=2)+'\\n');print(json.dumps(r))
'''))
    (root/'controller.json').write_text(json.dumps(launched,indent=2)+'\n')
    print(json.dumps({'status':'started','pid':launched['pid'],'root':str(root)}),flush=True)


if __name__=='__main__':main()
