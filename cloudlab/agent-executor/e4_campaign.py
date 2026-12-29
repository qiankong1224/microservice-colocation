"""Local guarded E4 pilot: 16 fixed cells, private netem and independent checks."""
import argparse
import datetime as dt
import hashlib
import io
import json
from pathlib import Path
import tarfile
import time

import e1_campaign as probes
import e1_netem
import task8_measure as m
import task8_scale_control as control
from e4_data import QUERIES,reference
from e4_run import SCHEMES
import e4_schedule

HERE=Path(__file__).resolve().parent
FILES=['ax_runtime.py','bounded_runtime.py','task8_native.py','placement.py','relay.py','e2_run.py','e2_tool.py','e4_schedule.py',
       'e4_runtime.py','e4_database.py','e4_data.py','task7_data.py','e4_tool.py','e4_run.py','e4_tls_probe.py']


def save(path,data):path.write_text(json.dumps(data,indent=2)+'\n')


def cells():
    return [{'cell':scheme.lower()+'-'+str(rtt)+'-'+load.replace('_','-'),'scheme':scheme,'rtt':rtt,'load':load,
             'group_first':load=='aggregate','group_last':load=='row_analysis'}
            for scheme in SCHEMES for rtt in (0,50) for load in QUERIES]


def prepare(c,root,artifact,kind='pilot',repeat_plan=None,validated_pilot=None):
    if kind not in ('pilot','tls-diagnostic','repeat'):raise ValueError('Explicit E4 scope required')
    if (kind=='repeat')!=(repeat_plan is not None):raise ValueError('Repeat scope requires explicit frozen plan')
    schedule=json.loads(repeat_plan.read_text()) if repeat_plan else None
    planned=e4_schedule.cells(schedule) if kind!='tls-diagnostic' else []
    smoke=None
    if kind=='repeat':
        if validated_pilot is None:raise ValueError('Current-lease sixteen-cell physical validation required')
        old=json.loads((validated_pilot/'prepared.json').read_text());checks=json.loads((validated_pilot/'analysis/checks.json').read_text())
        ended=json.loads((validated_pilot/'supervisor.json').read_text())
        if old['kind']!='pilot' or old['lease_expires_at']!=c['EXPIRES_AT'] or checks['status']!='verified' or checks['cells']!=16 or checks['n_per_cell']!=1 or ended['status']!='completed':raise ValueError('Incomplete or different-lease pilot cannot authorize repeats')
        if old['sources']!={n:hashlib.sha256((HERE/n).read_bytes()).hexdigest() for n in FILES}:raise ValueError('Runtime changed after physical pilot; new validation required')
        smoke={'root':str(validated_pilot.resolve()),'prepared_sha256':hashlib.sha256((validated_pilot/'prepared.json').read_bytes()).hexdigest(),
               'checks_sha256':hashlib.sha256((validated_pilot/'analysis/checks.json').read_bytes()).hexdigest(),
               'scope':'New lease, implemented plan executor, same-runtime sixteen-cell validation; historical plan bytes unchanged'}
    if dt.datetime.fromisoformat(c['EXPIRES_AT'])-dt.datetime.now(dt.timezone.utc)<dt.timedelta(hours=3):raise ValueError('New E4 pilot requires three hours including cleanup')
    root=root.absolute();root.mkdir(parents=True,mode=0o700,exist_ok=False)
    original=json.loads(artifact.read_text());remote=m.REMOTE+'/e4-'+hashlib.sha256(str(root).encode()).hexdigest()[:12]
    data=io.BytesIO()
    with tarfile.open(fileobj=data,mode='w:gz') as t:
        for name in FILES:t.add(HERE/name,arcname=name)
        if repeat_plan:t.add(repeat_plan,arcname='repeat-plan.json')
    m.remote(c,'node0',f'''from pathlib import Path
import sys,tarfile,os,hashlib
assert Path('{m.REMOTE}/owner').read_text().strip()=='colocation-cloudlab-v1'
p=Path({remote!r});p.mkdir(mode=0o700,exist_ok=False);(p/'code').mkdir(mode=0o700)
src=Path({(original['remote']+'/dependencies.tar.gz')!r});assert hashlib.sha256(src.read_bytes()).hexdigest()=={original['dependency_bundle_sha256']!r}
os.link(src,p/'dependencies.tar.gz')
with tarfile.open(fileobj=sys.stdin.buffer,mode='r|gz') as t:t.extractall(p/'code',filter='data')
''',data.getvalue(),timeout=60)
    record={'root':str(root),'remote':remote,'sources':{n:hashlib.sha256((HERE/n).read_bytes()).hexdigest() for n in FILES},
        'dependency_bundle_sha256':original['dependency_bundle_sha256'],'lease_expires_at':c['EXPIRES_AT'],
        'kind':kind,'planned_cells':planned,'repeat_plan_sha256':hashlib.sha256(repeat_plan.read_bytes()).hexdigest() if repeat_plan else None,
        'current_lease_physical_validation':smoke,
        'scope':'Three complete repeated blocks; no paid models' if kind=='repeat' else 'One repetition per cell, descriptive pilot; no paid models' if kind=='pilot' else 'Connection-only classified TLS probe, not performance data',
        'frozen_at':dt.datetime.now(dt.timezone.utc).isoformat()}
    save(root/'prepared.json',record);return record


def launch(c,prepared,driver='e4_run.py'):
    if driver not in ('e4_run.py','e4_tls_probe.py'):raise ValueError('Owned E4 driver required')
    remote=prepared['remote']
    repeat_args=['--repeat-plan',remote+'/code/repeat-plan.json'] if prepared.get('kind')=='repeat' else []
    record=json.loads(m.remote(c,'node0',f'''from pathlib import Path
import subprocess,os,json,hashlib
p=Path({remote!r});assert not (p/'controller.json').exists()
for name,digest in {prepared['sources']!r}.items():assert hashlib.sha256((p/'code'/name).read_bytes()).hexdigest()==digest
if {prepared.get('repeat_plan_sha256')!r}:assert hashlib.sha256((p/'code/repeat-plan.json').read_bytes()).hexdigest()=={prepared.get('repeat_plan_sha256')!r}
context=subprocess.check_output(['kubectl','--kubeconfig=/etc/kubernetes/admin.conf','config','current-context'],text=True).strip()
args=['python3','-u',str(p/'code'/{driver!r}),'--context',context,'--outdir',str(p/'results'),'--exclusive-pools',
 '--bundle',str(p/'dependencies.tar.gz'),'--bundle-sha256',{prepared['dependency_bundle_sha256']!r},'--expires-at',{c['EXPIRES_AT']!r}]+{repeat_args!r}
with (p/'controller.log').open('xb') as log:
 process=subprocess.Popen(args,stdin=subprocess.DEVNULL,stdout=log,stderr=log,start_new_session=True,
  env={{**os.environ,'KUBECONFIG':'/etc/kubernetes/admin.conf'}})
record={{'pid':process.pid,'command':args}}
(p/'controller.json').write_text(json.dumps(record,indent=2)+'\\n');print(json.dumps(record))
'''))
    save(Path(prepared['root'])/'controller.json',record);return record


def read(c,remote,name):
    return json.loads(m.remote(c,'node0',f'''from pathlib import Path
import json
p=Path({(remote+'/results')!r});target=p/{name!r}
status=json.loads((p/'results.json').read_text())['status'] if (p/'results.json').exists() else 'not-started'
print(json.dumps({{'status':status,'value':json.loads(target.read_text()) if target.exists() else None}}))
'''))


def wait(c,remote,name,timeout):
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        result=read(c,remote,name)
        if result['status']=='failed':raise RuntimeError('Remote E4 controller failed; inspect classified owned evidence')
        if result['value'] is not None:return result['value']
        time.sleep(2)
    raise TimeoutError('E4 controller stage timed out: '+name)


def mark(c,remote,name):
    m.remote(c,'node0',f"from pathlib import Path;p=Path({(remote+'/results')!r})/{name!r};p.write_text('ack\\n')")


def stop(c,prepared):
    remote=prepared['remote']
    m.remote(c,'node0',f'''from pathlib import Path
import json,os,signal
p=Path({remote!r});pid=json.loads((p/'controller.json').read_text())['pid'];cmd=Path('/proc')/str(pid)/'cmdline'
if cmd.exists():
 raw=cmd.read_bytes()
 if raw:
  args=raw.split(bytes([0]));assert str(p/'code/e4_run.py').encode() in args
  os.kill(pid,signal.SIGTERM)
''')


def run(c,root,prepared):
    shape=None;namespace=None;launched=False;status={'status':'starting','completed_cells':[],'paid_model_calls':0}
    save(root/'supervisor.json',status)
    with control.Connections(c) as rpc:
        c['_rpc']=rpc
        try:
            m.cl.network_guard(c)
            targets=e1_netem.inspect(c);save(root/'private-targets.json',targets)
            namespace,ips=probes.probes(c,root,create=True)
            baseline=probes.ping_matrix(c,namespace,ips);save(root/'rtt-baseline.json',baseline)
            launch(c,prepared);launched=True
            for cell in prepared.get('planned_cells') or cells():
                ready=wait(c,prepared['remote'],'READY-'+cell['cell']+'.json',1200)
                if any(ready[k]!=cell[k] for k in ('cell','scheme','load','group_first','group_last')) or ready['extra_rtt_ms']!=cell['rtt']:raise ValueError('Frozen cell identity differs')
                if cell['group_first']:
                    if shape is not None:raise ValueError('Previous private netem not restored')
                    targets=e1_netem.inspect(c)
                    network_group=cell.get('network_group',cell['scheme'].lower()+'-'+str(cell['rtt']))
                    shape=e1_netem.Shaping(c,targets,cell['rtt'],root/('netem-'+network_group))
                    shape.apply()
                    current=probes.ping_matrix(c,namespace,ips)
                    checks=probes.check_rtt(baseline,current,cell['rtt'])
                    save(shape.output/'calibration.json',{'observed':current,'checks':checks})
                background_before=m.counters(c);time.sleep(.5);background_after=m.counters(c)
                before=m.counters(c);mark(c,prepared['remote'],'GO-'+cell['cell'])
                done=wait(c,prepared['remote'],'DONE-'+cell['cell']+'.json',120)
                after=m.counters(c)
                if done['correct'] is not True or done['observed']['result']!=reference(cell['load']) or done['paid_model_calls']!=0:raise ValueError('Independent E4 answer check failed')
                save(root/(cell['cell']+'-measurement.json'),{'cell':cell,'result':done,
                    'before':before,'after':after,'delta':m.counter_delta(before,after),
                    'background_before':background_before,'background_after':background_after,
                    'background_delta':m.counter_delta(background_before,background_after),
                    'counter_scope':'All five physical private NICs; includes background/control. No subtraction or SQL-only attribution.'})
                mark(c,prepared['remote'],'COUNTERS-'+cell['cell'])
                status['completed_cells'].append(cell['cell']);save(root/'supervisor.json',status)
                print(json.dumps({'event':'cell','cell':cell['cell'],'correct':True}),flush=True)
                if cell['group_last']:
                    shape.close();shape=None
                    mark(c,prepared['remote'],'NETWORK-RESTORED-'+cell.get('network_group',cell['scheme'].lower()+'-'+str(cell['rtt'])))
            result=wait(c,prepared['remote'],'results.json',240)
            # Results exist from startup; explicitly wait for cleanup completion.
            deadline=time.monotonic()+360
            while result['status']!='completed' and time.monotonic()<deadline:
                if result['status']=='failed':raise RuntimeError('E4 final cleanup failed')
                time.sleep(2);result=read(c,prepared['remote'],'results.json')['value']
            if result['status']!='completed' or result.get('database_private_files_removed') is not True:raise RuntimeError('E4 cleanup did not complete')
            status['status']='completed';save(root/'supervisor.json',status)
        except BaseException as exc:
            status.update(status='failed',error_type=type(exc).__name__);save(root/'supervisor.json',status)
            if launched:stop(c,prepared)
            raise
        finally:
            if shape is not None:shape.close()
            if namespace:
                # Exact deterministic probe namespace created above; never a broad delete.
                m.cl.kube(c,['delete','namespace',namespace,'--wait=true','--timeout=60s'])
            m.cl.network_guard(c)
            c.pop('_rpc',None)


def main():
    p=argparse.ArgumentParser();p.add_argument('--config',type=Path,required=True);p.add_argument('--outdir',type=Path,required=True)
    p.add_argument('--artifact-prepared',type=Path,required=True);p.add_argument('--repeat-plan',type=Path);p.add_argument('--validated-pilot',type=Path);a=p.parse_args();c=m.cl.config(a.config)
    prepared=prepare(c,a.outdir,a.artifact_prepared,kind='repeat' if a.repeat_plan else 'pilot',repeat_plan=a.repeat_plan,validated_pilot=a.validated_pilot);run(c,a.outdir,prepared)


if __name__=='__main__':main()
