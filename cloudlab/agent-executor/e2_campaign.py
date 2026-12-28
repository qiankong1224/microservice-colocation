"""Deploy a unique, owned E2 controller and pinned offline wheels to node0."""
import argparse
import datetime as dt
import hashlib
import io
import json
from pathlib import Path
import shlex
import tarfile

import task8_measure as m

HERE=Path(__file__).resolve().parent
FILES=['ax_runtime.py','bounded_runtime.py','placement.py','e2_tool.py','e2_run.py','sandbox_compatibility.py','e2_workspace.py','e2_snapshot_run.py','e2_multimodal.py','e2_crossmodal_run.py']


def prepare(c,root,wheels,reuse=None):
    if dt.datetime.fromisoformat(c['EXPIRES_AT'])-dt.datetime.now(dt.timezone.utc)<dt.timedelta(hours=2):raise ValueError('Insufficient lease for a new E2 campaign')
    root=root.absolute()
    if root.exists():raise ValueError('Unique output required')
    root.mkdir(parents=True,mode=0o700)
    bundle=io.BytesIO()
    paths=sorted(wheels.glob('*.whl'))
    if len(paths)!=9:raise ValueError('Exactly nine pinned Data dependency wheels required')
    manifest={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
    if reuse is not None:
        old=json.loads(reuse.read_text())
        if old['wheels']!=manifest:raise ValueError('Cached artifact wheel hashes differ')
        digest=old['dependency_bundle_sha256'];raw=None
    else:
        with tarfile.open(fileobj=bundle,mode='w:gz') as t:
            for p in paths:t.add(p,arcname='wheels/'+p.name)
        raw=bundle.getvalue();digest=hashlib.sha256(raw).hexdigest()
    remote=m.REMOTE+'/e2-'+hashlib.sha256(str(root).encode()).hexdigest()[:12]
    code=io.BytesIO()
    with tarfile.open(fileobj=code,mode='w:gz') as t:
        for name in FILES:t.add(HERE/name,arcname=name)
    m.remote(c,'node0',f'''from pathlib import Path
import sys,tarfile
assert Path('{m.REMOTE}/owner').read_text().strip()=='colocation-cloudlab-v1'
p=Path({remote!r});p.mkdir(mode=0o700,exist_ok=False)
(p/'code').mkdir(mode=0o700)
with tarfile.open(fileobj=sys.stdin.buffer,mode='r|gz') as t:t.extractall(p/'code',filter='data')
''',code.getvalue(),timeout=120)
    if reuse is not None:
        m.remote(c,'node0',f'''from pathlib import Path
import hashlib,os
src=Path({(old['remote']+'/dependencies.tar.gz')!r});assert hashlib.sha256(src.read_bytes()).hexdigest()=={digest!r}
os.link(src,Path({remote!r})/'dependencies.tar.gz')
''',timeout=30)
    else:m.remote(c,'node0',f'''from pathlib import Path
import sys,hashlib
p=Path({remote!r})/'dependencies.tar.gz';raw=sys.stdin.buffer.read()
assert hashlib.sha256(raw).hexdigest()=={digest!r}
p.write_bytes(raw);p.chmod(0o600)
print('verified')
''',raw,timeout=180)
    prepared={'root':str(root),'remote':remote,'dependency_bundle_sha256':digest,'wheels':manifest,
        'source_sha256':{n:hashlib.sha256((HERE/n).read_bytes()).hexdigest() for n in FILES},
        'lease_expires_at':c['EXPIRES_AT'],'status':'prepared','paid_model_calls':0}
    (root/'prepared.json').write_text(json.dumps(prepared,indent=2)+'\n');return prepared


def launch(c,prepared,repetitions,environments,driver='e2_run.py'):
    if driver not in ('e2_run.py','e2_snapshot_run.py'):raise ValueError('Unknown E2 driver')
    remote=prepared['remote']
    plan={'driver':driver,'repetitions':repetitions,'environments':environments,'method_order':['Fresh-cached','Warm-session','Suspend-resume','Clean-reuse'] if driver=='e2_run.py' else ['Snapshot-restore'],
        'physical_node':'node2','maximum_concurrent_tasks':1,'base_image_cache':'one unmeasured Task first',
        'Data_dependency_cache':'Wheels cached on node0; fresh Task explicitly provisions dependencies, timed separately',
        'inference':'descriptive fixed-order microbenchmark; no significance claims','planned_at':dt.datetime.now(dt.timezone.utc).isoformat()}
    (Path(prepared['root'])/'plan.json').write_text(json.dumps(plan,indent=2)+'\n')
    return json.loads(m.remote(c,'node0',f'''from pathlib import Path
import subprocess,os,json
p=Path({remote!r});assert not (p/'controller.json').exists()
context=subprocess.check_output(['kubectl','--kubeconfig=/etc/kubernetes/admin.conf','config','current-context'],text=True).strip()
args=['python3','-u',str(p/'code'/{driver!r}),'--context',context,'--outdir',str(p/'results'),'--exclusive-pools',
 '--bundle',str(p/'dependencies.tar.gz'),'--bundle-sha256',{prepared['dependency_bundle_sha256']!r},
 '--expires-at',{c['EXPIRES_AT']!r},'--repetitions',{str(repetitions)!r},'--environments',*{environments!r}]
with (p/'controller.log').open('xb') as log:
 process=subprocess.Popen(args,stdin=subprocess.DEVNULL,stdout=log,stderr=log,start_new_session=True,
  env={{**os.environ,'KUBECONFIG':'/etc/kubernetes/admin.conf'}})
record={{'pid':process.pid,'command':args,'scope':'One physical worker, controlled tools, no network mutation'}}
(p/'controller.json').write_text(json.dumps(record,indent=2)+'\\n');print(json.dumps(record))
''',timeout=30))


def main():
    p=argparse.ArgumentParser();p.add_argument('--config',type=Path,required=True);p.add_argument('--outdir',type=Path,required=True)
    p.add_argument('--wheels',type=Path,required=True);p.add_argument('--repetitions',type=int,choices=(1,5),default=5)
    p.add_argument('--environments',nargs='+',choices=('Light','Data'),default=['Light','Data']);p.add_argument('--reuse-prepared',type=Path)
    p.add_argument('--driver',choices=('e2_run.py','e2_snapshot_run.py'),default='e2_run.py');a=p.parse_args()
    c=m.cl.config(a.config);prepared=prepare(c,a.outdir,a.wheels,a.reuse_prepared)
    launched=launch(c,prepared,a.repetitions,a.environments,a.driver)
    (a.outdir/'controller.json').write_text(json.dumps(launched,indent=2)+'\n')
    print(json.dumps({'status':'started','outdir':str(a.outdir),'controller_pid':launched['pid']}))


if __name__=='__main__':main()
