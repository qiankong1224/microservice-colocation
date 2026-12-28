"""New six-node E1 campaign; explicit lease, new directories, zero model calls.

Stages prepare/profile/freeze/validate/run are separate reviewable commands.
No old campaign is resumed and no historical profile enters the formal plan.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import hashlib
import json
from pathlib import Path
import re
import shlex
import statistics
import subprocess
import time

import task8_scale_control as control
import task8_measure as m
from task8_batch import guard
import e1_plan as planner
import e1_netem
import task8_scale as scale

PING_PATTERN = r'=\s*([0-9.]+)/([0-9.]+)/([0-9.]+)'


def write(path,value):
    path.write_text(json.dumps(value,indent=2,ensure_ascii=False)+'\n')


def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()


def configure(config,root):
    c=m.cl.config(config)
    if len(m.cl.NODES)!=6:raise ValueError('Six-node configuration required')
    if dt.datetime.fromisoformat(c['EXPIRES_AT'])-dt.datetime.now(dt.timezone.utc)<dt.timedelta(hours=1):
        raise ValueError('Less than one hour of verified lease remains')
    root=root.resolve()
    if not re.fullmatch(r'e1-[a-z0-9-]+',root.name):raise ValueError('Use a unique e1-... output directory')
    c['E1_ROOT']=str(root)
    suffix=hashlib.sha256(str(root).encode()).hexdigest()[:12]
    control.CODE=m.REMOTE+'/e1-'+suffix+'-code'
    control.RESULTS=m.REMOTE+'/e1-'+suffix+'-results'
    m.CODE=control.CODE;m.RESULTS=control.RESULTS
    return c


def infrastructure(c,run=None):
    return json.loads(m.remote(c,'node0',f'''import json,subprocess
kc=['kubectl','--kubeconfig=/etc/kubernetes/admin.conf']
namespaces={{'ax-system','ate-system','ate-workers'}}|({{ {run!r} }} if {run!r} else set())
pods=json.loads(subprocess.check_output(kc+['get','pods','-A','-o','json']))['items']
out=[]
for p in pods:
 if p['metadata']['namespace'] not in namespaces:continue
 out.append({{'namespace':p['metadata']['namespace'],'name':p['metadata']['name'],'uid':p['metadata']['uid'],
 'node':p['spec'].get('nodeName'),'ip':p['status'].get('podIP'),'phase':p['status'].get('phase'),
 'containers':[{{'name':x['name'],'image':x['image'],'resources':x.get('resources',{{}})}} for x in p['spec']['containers']],
 'image_ids':[x.get('imageID') for x in p['status'].get('containerStatuses',[])]}})
print(json.dumps(out))
'''))


def probes(c,root,create=False):
    ns='e1-probes-'+hashlib.sha256(str(root).encode()).hexdigest()[:10]
    if create:
        docs=[{'apiVersion':'v1','kind':'Namespace','metadata':{'name':ns,'labels':{'cloudlab-owner':'colocation','cloudlab-e1':root.name}}}]
        for node in e1_netem.SITES:
            docs.append({'apiVersion':'v1','kind':'Pod','metadata':{'name':node,'namespace':ns},'spec':{
                'nodeSelector':{'cloudlab-node':node},'restartPolicy':'Never','activeDeadlineSeconds':50400,
                'containers':[{'name':'probe','image':'busybox:1.37.0','command':['sh','-c','sleep 50400'],
                    'resources':{'requests':{'cpu':'50m','memory':'16Mi'},'limits':{'cpu':'1','memory':'64Mi'}}}]}})
        for doc in docs:m.cl.kube(c,['create','-f','-'],json.dumps(doc))
        m.cl.kube(c,['wait','-n',ns,'pod','--all','--for=condition=Ready','--timeout=180s'])
    data=json.loads(m.cl.kube(c,['get','pods','-n',ns,'-o','json']))['items']
    if {p['spec'].get('nodeName') for p in data}!=set(e1_netem.SITES) or len(data)!=5:
        raise ValueError('Five stable physical probe Pods required')
    return ns,{p['spec']['nodeName']:p['status']['podIP'] for p in data}


def ping_matrix(c,namespace,pod_ips):
    private={n:c['NODE'+str(m.cl.NODES.index(n))+'_IP'] for n in e1_netem.SITES}
    def read(node):
        return json.loads(m.remote(c,node,f'''import json,subprocess,re
out={{}}
for peer,ip in {private!r}.items():
 if peer=={node!r}:continue
 subprocess.run(['ping','-n','-c','1','-W','2',ip],capture_output=True,text=True,check=True)
 p=subprocess.run(['ping','-n','-c','5','-i','0.2','-W','2',ip],capture_output=True,text=True,check=True)
 match=re.search({PING_PATTERN!r},p.stdout)
 assert match,'No RTT measurements'
 out[peer]=float(match.group(2))
print(json.dumps(out))
'''))
    with ThreadPoolExecutor(max_workers=5) as ex:host=dict(zip(e1_netem.SITES,ex.map(read,e1_netem.SITES)))
    pod=json.loads(m.remote(c,'node0',f'''import json,subprocess,re
from concurrent.futures import ThreadPoolExecutor
ips={pod_ips!r};ns={namespace!r}
def read(a):
 out={{}}
 for b in ips:
  if a==b:continue
  prefix=['kubectl','--kubeconfig=/etc/kubernetes/admin.conf','exec','-n',ns,a,'--','ping','-n']
  subprocess.run(prefix+['-c','1','-W','2',ips[b]],capture_output=True,text=True,check=True)
  p=subprocess.run(prefix+['-c','5','-i','0.2','-W','2',ips[b]],capture_output=True,text=True,check=True)
  match=re.search({PING_PATTERN!r},p.stdout);assert match
  out[b]=float(match.group(2))
 return a,out
with ThreadPoolExecutor(max_workers=5) as ex:
 print(json.dumps(dict(ex.map(read,ips))))
''',timeout=90))
    return {'host_rtt_ms':host,'pod_rtt_ms':pod}


def check_rtt(baseline,current,extra):
    rows=[]
    for kind in ('host_rtt_ms','pod_rtt_ms'):
        if set(baseline[kind])!=set(current[kind]):raise ValueError('Probe membership changed')
        for a,targets in baseline[kind].items():
            for b,old in targets.items():
                expected=extra if e1_netem.SITES[a]!=e1_netem.SITES[b] else 0
                observed=current[kind][a][b]-old
                if abs(observed-expected)>3:raise ValueError(f'RTT calibration failed: {kind} {a}->{b} delta={observed:.3f} expected={expected}')
                rows.append({'kind':kind,'source':a,'destination':b,'baseline_ms':old,'measured_ms':current[kind][a][b],'increase_ms':observed,'expected_increase_ms':expected})
    return rows


def application_probe(c,current):
    """Bounded GETs through each actual AX sandbox egress path, outside counters."""
    run=current['run_id'];roles=current['metadata']['roles']
    selected={}
    for role,node in roles.items():selected.setdefault(node,role)
    result=json.loads(m.remote(c,'node0',f'''import json,subprocess
from concurrent.futures import ThreadPoolExecutor
run={run!r};selected={selected!r}
from pathlib import Path
session=json.loads((Path({control.RESULTS!r})/run/'session.json').read_text())
probe="""import json,time,urllib.request
r=json.load(open('/tmp/scale_request.json'));samples=[]
for _ in range(7):
 start=time.monotonic()
 with urllib.request.urlopen(r['relay']+'/stats',timeout=10) as response:assert response.status==200;response.read()
 samples.append((time.monotonic()-start)*1000)
print(json.dumps({{'warmup_http_ms':samples[:2],'http_round_trip_ms':samples[2:]}}))
"""
ax=['{m.REMOTE}/agent-executor/bin/ax','--context','kubernetes-admin@kubernetes','--namespace','ax-system','--atespace','default','--server',session['local_ax_server']]
def one(pair):
 node,role=pair;task=run+'-'+role.replace('_','-')
 p=subprocess.run(ax+['ssh',task,'--','python3','-c',probe],capture_output=True,text=True,check=True,timeout=45,env={{**__import__('os').environ,'KUBECONFIG':'/etc/kubernetes/admin.conf'}})
 return node,{{'role':role,'task':task,**json.loads(p.stdout)}}
with ThreadPoolExecutor(max_workers=5) as ex:print(json.dumps(dict(ex.map(one,selected.items()))))
''',timeout=90))
    return result


def capture_connections(c):
    def one(node):
        return m.remote(c,node,"import subprocess;print(subprocess.check_output(['ss','-nt'],text=True))").decode()
    with ThreadPoolExecutor(max_workers=5) as ex:return dict(zip(e1_netem.SITES,ex.map(one,e1_netem.SITES)))


def pod_path_evidence(c,run):
    # Worker images are distroless: inspect their Linux network namespaces from
    # the host, never install tools into or change a worker container.
    def read(node):
        return json.loads(m.remote(c,node,'''import json,subprocess
from pathlib import Path
cli=['ctr','-n','k8s.io']
ids=set(subprocess.check_output(cli+['containers','list','-q','labels."io.kubernetes.pod.namespace"==ate-workers'],text=True).split())
out=[];seen=set()
for line in subprocess.check_output(cli+['tasks','list'],text=True).splitlines()[1:]:
 fields=line.split()
 if len(fields)<3 or fields[0] not in ids or fields[2]!='RUNNING':continue
 info=json.loads(subprocess.check_output(cli+['containers','info',fields[0]]));labels=info.get('Labels',{})
 name=labels.get('io.kubernetes.pod.name')
 if labels.get('io.kubernetes.pod.namespace')!='ate-workers' or not name or name in seen:continue
 seen.add(name);pid=int(fields[1]);row={'pod':name,'sandbox_pid':pid}
 for table in ('tcp','tcp6'):
  q=Path('/proc')/str(pid)/'net'/table
  row[table]={'rc':0,'data':q.read_text()}
 out.append(row)
print(json.dumps(out))
'''))
    with ThreadPoolExecutor(max_workers=5) as ex:
        tables=[{**row,'node':node} for node,rows in zip(e1_netem.SITES,ex.map(read,e1_netem.SITES)) for row in rows]
    services=json.loads(m.remote(c,'node0',f'''import json,subprocess
kc=['kubectl','--kubeconfig=/etc/kubernetes/admin.conf']
services=json.loads(subprocess.check_output(kc+['get','svc','-A','-o','json']))['items']
print(json.dumps([{{'name':s['metadata']['name'],'namespace':s['metadata']['namespace'],'cluster_ip':s['spec'].get('clusterIP'),'ports':s['spec'].get('ports')}} for s in services if s['metadata']['namespace'] in ('ate-system','ax-system',{run!r})]))
'''))
    return {'worker_sockets':tables,'services':services}


def freeze(c,root):
    row=json.loads((root/'profile-result.json').read_text())
    record=json.loads((root/'profile'/row['run_id']/'scale-result.json').read_text())
    profile={'fixture_copies':100,'source_run_id':row['run_id'],'graph':[{'source':x['source'],'destination':x['destination'],'messages':1,'envelope_bytes':x['message_bytes']} for x in record['messages']]}
    workflow=record['workflow'];compute={'coordinator':sum(t['tool_ms'] for t in workflow['coordinator_traces']),
        'validator':sum(t['tool_ms'] for t in workflow['validator_traces']),
        'report':sum(t['tool_ms'] for v in workflow['reports'].values() for t in v['report_traces'])}
    for b,v in workflow['reports'].items():
        for kind in ('sql','analysis'):compute[kind+'_'+b]=sum(t['tool_ms'] for t in v[kind+'_traces'])
    topology=json.loads((root/'topology.json').read_text())
    if not topology['path_verified']:raise ValueError('Do not freeze an unverified application path')
    diagnostic=json.loads((root/'network-diagnostic-result.json').read_text())
    cleanup=json.loads((root/'network-calibration/cleanup.json').read_text())
    calibration=json.loads((root/'network-calibration/calibration.json').read_text())
    if diagnostic['status']!='ok' or diagnostic['checks']['api_calls'] or cleanup['errors'] or len(calibration)!=40:
        raise ValueError('Complete 50ms workflow/path calibration and recovery first')
    plan,candidates=planner.build(profile,topology,compute)
    plan['source_git']=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
    folder=root/'frozen';folder.mkdir(exist_ok=False)
    write(folder/'plan.json',plan);write(folder/'preregistration.json',planner.schedule())
    import csv
    with (folder/'candidates.csv').open('x',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=['candidate','extra_rtt_ms',*scale.ROLES,*candidates[0]['0ms']]);writer.writeheader()
        for i,v in enumerate(candidates):
            for rtt in (0,50):writer.writerow({'candidate':i,'extra_rtt_ms':rtt,**v['placement'],**v[str(rtt)+'ms']})
    names=('ax_runtime.py','placement.py','relay.py','task7_data.py','task7_tools.py','task7_agent.py',
           'task8_plan.py','task8_native.py','task8_scale.py','task8_scale_reference.py','task8_scale_agent.py',
           'task8_scale_run.py','task8_measure.py','task8_batch.py','task8_scale_control.py','task8_scale_repeat.py',
           'task8_scale_analyze.py','e1_plan.py','e1_netem.py','e1_campaign.py','e1_analyze.py',
           'final_state_snapshot.py','deploy.py','bootstrap.go','versions.json',
           'placement-helper/main.go','placement-helper/main_test.go','placement-helper/go.mod','placement-helper/go.sum')
    write(folder/'source-hashes.json',{str(p.relative_to(m.HERE.parent.parent)):sha(p) for p in [*[m.HERE/n for n in names],m.HERE.parent/'scripts/cluster.py']})
    write(folder/'input-hashes.json',{n:sha(root/n) for n in ('profile-result.json','topology.json','targets.json','native-rtt.json','network-diagnostic-result.json','network-calibration/calibration.json','network-calibration/cleanup.json')})
    write(folder/'freeze-manifest.json',{p.name:sha(p) for p in folder.iterdir() if p.is_file()})
    return plan


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('prepare','profile','path','calibrate','freeze','validate','run'))
    parser.add_argument('--config',type=Path,required=True);parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args();c=configure(args.config,args.output);root=Path(c['E1_ROOT'])
    baseline=json.loads(Path(c['NETWORK_BASELINE']).read_text())
    if args.action=='prepare':root.mkdir(parents=True,exist_ok=False)
    elif not root.is_dir():raise ValueError('Prepare a new output directory first')
    with control.Connections(c) as rpc:
        c['_rpc']=rpc
        if args.action=='prepare':
            write(root/'initial-guard.json',guard(c,baseline));write(root/'infrastructure-before.json',infrastructure(c))
            m.remote(c,'node0',f"from pathlib import Path;p=Path('{m.REMOTE}/credentials');p.mkdir(mode=0o700,exist_ok=True);p.chmod(0o700)")
            m.prepare(c,Path('/tmp/colocation-placement-helper'));write(root/'prepared.json',control.prepare(c))
            namespace,ips=probes(c,root,create=True);write(root/'probes.json',{'namespace':namespace,'ips':ips})
            write(root/'targets.json',e1_netem.inspect(c));write(root/'native-rtt.json',ping_matrix(c,namespace,ips))
            write(root/'profile-plan.json',{'actor_count':9,'fixture_copies':100,'capacities':planner.CAPACITIES,'strategies':{'staged':{'placement':planner.staged_placement()}}})
        elif args.action=='profile':
            def ready(current):
                write(root/'infrastructure-profile.json',infrastructure(c,current['run_id']))
                write(root/'connections-profile.json',capture_connections(c))
                probes_result=application_probe(c,current);write(root/'application-native.json',probes_result)
                return {'application_probe':True}
            value=control.execute(c,root/'profile',strategy='staged',plan_path=root/'profile-plan.json',trace_v4=True,ready_hook=ready,extra_rtt_ms=0)
            write(root/'profile-result.json',value)
            print('PROFILE_COMPLETE; review connections, infrastructure and application probes before writing verified topology.json',flush=True)
        elif args.action=='path':
            def ready(current):
                write(root/'pod-path-verified.json',pod_path_evidence(c,current['run_id']))
                write(root/'path-infrastructure.json',infrastructure(c,current['run_id']))
                return {'socket_tables_captured':True}
            value=control.execute(c,root/'path-diagnostic',strategy='staged',plan_path=root/'profile-plan.json',trace_v4=True,ready_hook=ready,extra_rtt_ms=0)
            write(root/'path-diagnostic-result.json',value)
            write(root/'post-path-guard.json',guard(c,baseline))
        elif args.action=='calibrate':calibrate(c,root,baseline)
        elif args.action=='freeze':freeze(c,root)
        else:
            # Physical validation/run controller is deliberately gated on fresh
            # local calibration artefacts and all selected layout smoke checks.
            run_campaign(c,root,baseline,validate_only=args.action=='validate')
    print(json.dumps({'action':args.action,'output':str(root),'completed':True}),flush=True)


def calibrate(c,root,baseline):
    targets=json.loads((root/'targets.json').read_text());probe=json.loads((root/'probes.json').read_text())
    native=json.loads((root/'native-rtt.json').read_text())
    shaping=e1_netem.Shaping(c,targets,50,root/'network-calibration')
    def ready(current):
        native_app=application_probe(c,current);write(root/'application-calibration-before.json',native_app)
        write(root/'pod-path-before.json',pod_path_evidence(c,current['run_id']))
        shaping.apply();measured=ping_matrix(c,probe['namespace'],probe['ips'])
        write(shaping.output/'calibration.json',check_rtt(native,measured,50))
        application=application_probe(c,current);checks=[]
        for node,row in application.items():
            increase=statistics.median(row['http_round_trip_ms'])-statistics.median(native_app[node]['http_round_trip_ms'])
            # HTTP can involve several protocol exchanges, so never equate its
            # elapsed time with one RTT. This gate checks exposure, not a fit.
            checks.append({'node':node,'site':e1_netem.SITES[node],'http_median_increase_ms':increase})
        write(shaping.output/'application.json',application);write(shaping.output/'application-checks.json',checks)
        write(shaping.output/'pod-path.json',pod_path_evidence(c,current['run_id']))
        write(shaping.output/'connections.json',capture_connections(c))
        return {'calibrated_extra_rtt_ms':50,'application_checks':checks}
    try:
        result=control.execute(c,root/'network-diagnostic',strategy='staged',plan_path=root/'profile-plan.json',trace_v4=True,ready_hook=ready,extra_rtt_ms=50)
        write(root/'network-diagnostic-result.json',result)
    finally:
        if shaping.touched:shaping.close()
        write(root/'post-calibration-guard.json',guard(c,baseline))


def run_campaign(c,root,baseline,validate_only=False):
    plan_path=root/'frozen/plan.json';schedule=json.loads((root/'frozen/preregistration.json').read_text())
    for name,digest in json.loads((root/'frozen/freeze-manifest.json').read_text()).items():
        if sha(root/'frozen'/name)!=digest:raise ValueError('Frozen artefact changed: '+name)
    for name,digest in json.loads((root/'frozen/source-hashes.json').read_text()).items():
        if sha(m.HERE.parent.parent/name)!=digest:raise ValueError('Source changed after freeze: '+name)
    targets=json.loads((root/'targets.json').read_text());probe=json.loads((root/'probes.json').read_text())
    native=json.loads((root/'native-rtt.json').read_text())
    journal=root/('validation-journal.jsonl' if validate_only else 'formal-journal.jsonl')
    if journal.exists():raise ValueError('Never silently resume a previous batch')
    if validate_only:
        class ExpectedCancellation(RuntimeError):pass
        def cancel_ready(current):raise ExpectedCancellation('Controlled pre-GO cleanup check')
        try:
            control.execute(c,root/'cancellation',strategy='staged',plan_path=plan_path,
                            trace_v4=True,ready_hook=cancel_ready,extra_rtt_ms=0)
        except ExpectedCancellation:pass
        else:raise ValueError('Controlled cancellation did not stop before GO')
        runs=list((root/'cancellation').glob('coloc-*'))
        if len(runs)!=1:raise ValueError('Missing owned cancellation evidence')
        audit=json.loads((runs[0]/'session.json').read_text())
        if audit.get('cleanup_errors') or not audit.get('native_pool_labels_restored') or (runs[0]/'GO').exists():
            raise ValueError('Pre-GO cancellation did not clean safely')
        write(root/'cancellation-clean.json',{'run_id':audit['run_id'],'guard':guard(c,baseline),'pre_go':True,'cleanup_errors':[]})
    conditions=[{'block':None,'strategy':s,'extra_rtt_ms':0} for s in planner.STRATEGIES]+[{'block':None,'strategy':'network_aware','extra_rtt_ms':50}] if validate_only else schedule['runs']
    if not validate_only and not (root/'VALIDATED').exists():raise ValueError('Complete all layout and network smoke checks first')
    if not validate_only and (root/'VALIDATED').read_text().strip()!=sha(plan_path):raise ValueError('Plan changed after physical validation')
    def emit(event):
        with journal.open('a') as f:f.write(json.dumps({'utc':dt.datetime.now(dt.timezone.utc).isoformat(),**event})+'\n')
    for index,condition in enumerate(conditions):
        if (dt.datetime.fromisoformat(c['EXPIRES_AT'])-dt.datetime.now(dt.timezone.utc)).total_seconds()<3600:
            emit({'event':'lease_budget_stop','next':condition});break
        guard(c,baseline)
        folder=root/('validation' if validate_only else 'formal')
        shaping=e1_netem.Shaping(c,targets,condition['extra_rtt_ms'],root/'netem'/(('validation-' if validate_only else 'formal-')+str(index)))
        def ready(current):
            shaping.apply()
            measured=ping_matrix(c,probe['namespace'],probe['ips'])
            calibration=check_rtt(native,measured,condition['extra_rtt_ms'])
            write(shaping.output/'calibration.json',calibration)
            app=application_probe(c,current);write(shaping.output/'application.json',app)
            write(shaping.output/'connections.json',capture_connections(c))
            return {'netem_token':shaping.token,'calibration_sha256':sha(shaping.output/'calibration.json'),'application_probe':True}
        emit({'event':'run_started',**condition})
        try:
            value=control.execute(c,folder,strategy=condition['strategy'],plan_path=plan_path,trace_v4=True,ready_hook=ready,extra_rtt_ms=condition['extra_rtt_ms'])
            emit({'event':'run_completed',**condition,'result':value})
        except BaseException as exc:
            emit({'event':'run_failed',**condition,'error_type':type(exc).__name__});raise
        finally:
            if shaping.touched:shaping.close()
            guard(c,baseline)
    else:
        (root/('VALIDATED' if validate_only else 'COMPLETED')).write_text(sha(plan_path)+'\n')
    emit({'event':'batch_finished'})


if __name__=='__main__':main()
