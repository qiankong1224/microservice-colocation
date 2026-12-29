"""Second-lease API-site ablation, fixed historical layouts, zero model calls.

Only the API deployment moves during the factorial study; all other persistent
infrastructure identities/positions are guarded. No historical timings enter
this protocol. Private netem and the existing per-run cleanup remain unchanged.
"""
import argparse
import datetime as dt
import hashlib
import json
from pathlib import Path
import random
import signal
import subprocess
import time

import e1_campaign as campaign
import e1_netem
from e1_supervisor import infrastructure_key
from task8_batch import guard

m=campaign.m
control=campaign.control
PROFILES={'api_cross_site':'node5','api_same_site':'node3'}
STRATEGIES=('staged','balanced_random','actor_cut','network_aware')
REPO=Path(__file__).resolve().parents[2]


def save(path,data):campaign.write(path,data)


def fixed_plan():
    source=REPO/'cloudlab/evidence/2026-12-28-e1-six-node/plan.json'
    prior=json.loads(source.read_text())
    plan={'schema_version':1,'actor_count':9,'fixture_copies':100,'capacities':prior['capacities'],
          'strategies':{s:{'placement':prior['strategies'][s]['placement']} for s in STRATEGIES},
          'layout_source':str(source.relative_to(REPO)),'layout_source_sha256':campaign.sha(source),
          'scope':'Only historical role-to-node layouts copied; no historical calibration or performance predictions'}
    for item in plan['strategies'].values():campaign.scale.validate_roles(item['placement'],plan['capacities'])
    return plan


def schedule():
    rng=random.Random(332470);rows=[]
    for block in (1,2,3):
        profiles=list(PROFILES) if block%2 else list(reversed(PROFILES))
        for profile in profiles:
            layouts=list(STRATEGIES);rng.shuffle(layouts)
            for index,strategy in enumerate(layouts):
                delays=(0,50) if (block+index)%2 else (50,0)
                for rtt in delays:rows.append({'order':len(rows)+1,'block':block,'api_profile':profile,
                    'api_node':PROFILES[profile],'strategy':strategy,'extra_rtt_ms':rtt})
    return {'seed':332470,'runs':rows,'primary_unit':'complete sixteen-condition block','model_calls':0,
            'exclusions':'No latency exclusions or selective business retries; stop on failed correctness, placement, infrastructure or cleanup'}


def idle(c):
    # Load definitions only; legacy module's standalone writer never executes.
    source=Path(__file__).with_name('final_state_snapshot.py')
    prefix=source.read_text().split('CONFIG, BASELINE = _load_inputs()')[0]
    namespace={'__file__':str(source.resolve()),'__name__':'guard_definitions'}
    exec(compile(prefix,str(source),'exec'),namespace)
    pools={('ax-workers' if n=='node1' else 'cloudlab-'+n):1 for n in m.cl.NODES[1:]}
    return json.loads(m.remote(c,'node0',namespace['_final_state_script'](pools)))


def pin_component(c,namespace,name,node):
    allowed={('ate-system','ate-api-server'):{'node3','node5'},('ate-system','atenet-egress'):{'node2'},
             ('ate-system','atenet-router'):{'node4'},('ax-system','ax-server'):{'node3'}}
    if node not in allowed.get((namespace,name),set()):raise ValueError('Only preregistered owned component positions')
    idle(c)
    metadata=json.loads(m.cl.kube(c,['get','namespace',namespace,'-o','json']))
    if metadata['metadata'].get('labels',{}).get('cloudlab-owner')!='colocation':raise ValueError('Unowned component namespace')
    before=json.loads(m.cl.kube(c,['get','deploy',name,'-n',namespace,'-o','json']))
    if before['spec']['replicas']!=1:raise ValueError('One component replica required for controlled ablation')
    selector={'cloudlab-node':node};original=before['spec']['template']['spec'].get('nodeSelector')
    if original!=selector:
        patch=[{'op':'test','path':'/metadata/uid','value':before['metadata']['uid']},
               {'op':'add','path':'/spec/template/spec/nodeSelector','value':selector}]
        m.cl.kube(c,['patch','deploy',name,'-n',namespace,'--type=json','-p',json.dumps(patch)])
    m.cl.kube(c,['rollout','status','deploy/'+name,'-n',namespace,'--timeout=240s'])
    labels=','.join(k+'='+v for k,v in before['spec']['selector']['matchLabels'].items())
    for _ in range(45):
        pods=json.loads(m.cl.kube(c,['get','pods','-n',namespace,'-l',labels,'-o','json']))['items']
        ready=[p for p in pods if not p['metadata'].get('deletionTimestamp') and p['status'].get('phase')=='Running'
               and p['status'].get('containerStatuses') and all(x.get('ready') for x in p['status']['containerStatuses'])]
        # rollout status can return while an old Pod is still terminating.
        # Do not freeze a baseline containing a transient extra proxy/API UID.
        if len(pods)==len(ready)==1 and ready[0]['spec']['nodeName']==node:break
        time.sleep(1)
    else:raise ValueError('Component physical placement/old-pod retirement not verified')
    return {'namespace':namespace,'deployment':name,'deployment_uid':before['metadata']['uid'],'selector_before':original,'selector_after':selector,
            'pod':ready[0]['metadata']['name'],'pod_uid':ready[0]['metadata']['uid'],'node':node,'quiescent_before_move':True}


def api_move(c,node):
    if node not in PROFILES.values():raise ValueError('Only the two preregistered API positions')
    return pin_component(c,'ate-system','ate-api-server',node)


def other_infrastructure(rows):
    return {key:value for key,value in infrastructure_key(rows).items() if not key[1].startswith('ate-api-server-')}


def sources():
    names=('ax_runtime.py','placement.py','relay.py','task7_data.py','task7_tools.py','task7_agent.py',
           'task8_plan.py','task8_native.py','task8_scale.py','task8_scale_reference.py','task8_scale_agent.py','task8_scale_run.py',
           'task8_measure.py','task8_batch.py','task8_scale_control.py','e1_campaign.py','e1_netem.py','e1_supervisor.py',
           'e1_control_ablation.py','final_state_snapshot.py')
    return {str((m.HERE/n).relative_to(REPO)):campaign.sha(m.HERE/n) for n in names}


def verify_frozen(root):
    frozen=json.loads((root/'freeze.json').read_text())
    if frozen['sources']!=sources():raise ValueError('Source changed after preparation; preserve partial batch and use a new run')
    for name,digest in frozen['inputs'].items():
        if campaign.sha(root/name)!=digest:raise ValueError('Frozen input changed')
    if campaign.sha(Path('/tmp/colocation-placement-helper'))!=frozen['helper_binary_sha256']:raise ValueError('Frozen native helper changed')
    return frozen


def prepare(c,root):
    root.mkdir(parents=True,exist_ok=False)
    baseline=json.loads(Path(c['NETWORK_BASELINE']).read_text());save(root/'initial-guard.json',guard(c,baseline))
    m.remote(c,'node0',f"from pathlib import Path;p=Path('{m.REMOTE}/credentials');p.mkdir(mode=0o700,exist_ok=True);p.chmod(0o700)")
    m.prepare(c,Path('/tmp/colocation-placement-helper'));save(root/'runtime-prepared.json',control.prepare(c))
    pins=[]
    for namespace,name,node in [('ate-system','atenet-egress','node2'),('ate-system','atenet-router','node4'),('ax-system','ax-server','node3')]:
        pins.append(pin_component(c,namespace,name,node))
    save(root/'initial-component-pins.json',pins)
    save(root/'api-initial-baseline.json',api_move(c,'node5'))
    save(root/'infrastructure-baseline.json',campaign.infrastructure(c))
    ns,ips=campaign.probes(c,root,create=True);save(root/'probes.json',{'namespace':ns,'ips':ips})
    save(root/'targets.json',e1_netem.inspect(c));save(root/'native-rtt.json',campaign.ping_matrix(c,ns,ips))
    save(root/'plan.json',fixed_plan());save(root/'schedule.json',schedule())
    inputs={p:campaign.sha(root/p) for p in ('plan.json','schedule.json','targets.json','native-rtt.json','infrastructure-baseline.json','probes.json','runtime-prepared.json')}
    save(root/'freeze.json',{'sources':sources(),'inputs':inputs,'source_git':subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
         'created_at':dt.datetime.now(dt.timezone.utc).isoformat(),'lease_expires_at':c['EXPIRES_AT'],'formal_planned':48,'api_calls':0,
         'helper_binary_sha256':campaign.sha(Path('/tmp/colocation-placement-helper'))})


def run(c,root,validation=False):
    verify_frozen(root);baseline=json.loads(Path(c['NETWORK_BASELINE']).read_text())
    probes=json.loads((root/'probes.json').read_text());native=json.loads((root/'native-rtt.json').read_text())
    expected=other_infrastructure(json.loads((root/'infrastructure-baseline.json').read_text()))
    if len(expected)<8:raise ValueError('Incomplete non-API infrastructure baseline')
    journal=root/('validation-journal.jsonl' if validation else 'formal-journal.jsonl')
    with journal.open('x'):pass
    if not validation:
        if not (root/'VALIDATED').exists() or (root/'VALIDATED').read_text().strip()!=campaign.sha(root/'freeze.json'):raise ValueError('Physical validation required for this exact freeze')
        rows=json.loads((root/'schedule.json').read_text())['runs']
    else:
        rows=[{'block':None,'api_profile':p,'api_node':node,'strategy':s,'extra_rtt_ms':0} for p,node in PROFILES.items() for s in STRATEGIES]
        for i,(p,node) in enumerate(PROFILES.items()):rows.insert((i+1)*5-1,{'block':None,'api_profile':p,'api_node':node,'strategy':'network_aware','extra_rtt_ms':50})
    def emit(event):
        with journal.open('a') as file:file.write(json.dumps({'utc':dt.datetime.now(dt.timezone.utc).isoformat(),**event})+'\n')
    active=None;finished=0
    try:
        if validation:
            class CancelBeforeGO(RuntimeError):pass
            def cancel(_):raise CancelBeforeGO('Owned pre-GO cleanup check')
            try:control.execute(c,root/'cancellation',strategy='staged',plan_path=root/'plan.json',trace_v4=True,ready_hook=cancel,extra_rtt_ms=0)
            except CancelBeforeGO:pass
            else:raise ValueError('Pre-GO cancellation failed to stop')
            idle(c);save(root/'cancellation-clean.json',guard(c,baseline))
        for index,row in enumerate(rows):
            if (dt.datetime.fromisoformat(c['EXPIRES_AT'])-dt.datetime.now(dt.timezone.utc)).total_seconds()<3600:
                emit({'event':'lease_budget_stop','next':row});break
            verify_frozen(root);guard(c,baseline)
            if row['api_profile']!=active:
                record=api_move(c,row['api_node']);active=row['api_profile']
                save(root/(('smoke' if validation else 'formal')+f'-api-switch-{index}.json'),record)
            before=campaign.infrastructure(c)
            if other_infrastructure(before)!=expected:raise ValueError('Non-API infrastructure moved')
            shape=e1_netem.Shaping(c,e1_netem.inspect(c),row['extra_rtt_ms'],root/'netem'/(('smoke-' if validation else 'formal-')+str(index)))
            def ready(current):
                shape.apply();cal=campaign.ping_matrix(c,probes['namespace'],probes['ips'])
                save(shape.output/'calibration.json',campaign.check_rtt(native,cal,row['extra_rtt_ms']))
                save(shape.output/'application.json',campaign.application_probe(c,current))
                save(shape.output/'connections.json',campaign.capture_connections(c))
                if validation:save(shape.output/'pod-path.json',campaign.pod_path_evidence(c,current['run_id']))
                return {'netem_token':shape.token,'calibration_sha256':campaign.sha(shape.output/'calibration.json'),'application_probe':True,'api_profile':active}
            emit({'event':'run_started',**row})
            try:
                result=control.execute(c,root/('validation' if validation else 'formal'),strategy=row['strategy'],plan_path=root/'plan.json',
                    trace_v4=True,ready_hook=ready,extra_rtt_ms=row['extra_rtt_ms'])
                after=campaign.infrastructure(c)
                save(root/('infra-'+result['run_id']+'.json'),{'before':before,'after':after})
                if infrastructure_key(before)!=infrastructure_key(after):raise ValueError('Persistent infrastructure moved during workflow')
                emit({'event':'run_completed',**row,'result':result});finished+=1
                print(json.dumps({'event':'run_completed','validation':validation,'completed':finished,'total':len(rows),**row}),flush=True)
            except BaseException as exc:
                emit({'event':'run_failed',**row,'error_type':type(exc).__name__});raise
            finally:
                if shape.touched:shape.close()
                guard(c,baseline)
        else:
            (root/('VALIDATED' if validation else 'COMPLETED')).write_text(campaign.sha(root/'freeze.json')+'\n')
        emit({'event':'batch_finished','completed':finished})
    finally:
        # Never move control services while unknown/failed AX work remains.
        save(root/(('smoke' if validation else 'formal')+'-api-restored.json'),api_move(c,'node5'))
        save(root/(('smoke' if validation else 'formal')+'-final-guard.json'),guard(c,baseline))


def cleanup(c,root):
    frozen=json.loads((root/'freeze.json').read_text())
    if frozen['lease_expires_at']!=c['EXPIRES_AT']:raise ValueError('Cleanup lease differs from the recorded experiment')
    baseline=json.loads(Path(c['NETWORK_BASELINE']).read_text());guard(c,baseline)
    api=api_move(c,'node5');probe=json.loads((root/'probes.json').read_text());name=probe['namespace']
    expected='e1-probes-'+hashlib.sha256(str(root).encode()).hexdigest()[:10]
    if name!=expected:raise ValueError('Probe namespace identity differs')
    text=m.cl.kube(c,['get','namespace',name,'--ignore-not-found','-o','json'])
    if text.strip():
        obj=json.loads(text);labels=obj['metadata'].get('labels',{})
        if labels.get('cloudlab-owner')!='colocation' or labels.get('cloudlab-e1')!=root.name:raise ValueError('Probe namespace ownership differs')
        pods=json.loads(m.cl.kube(c,['get','pods','-n',name,'-o','json']))['items']
        if any(p['metadata']['name'] not in e1_netem.SITES or p['spec'].get('nodeName')!=p['metadata']['name'] for p in pods):raise ValueError('Unexpected resource in owned probe namespace')
        m.cl.kube(c,['delete','namespace',name,'--wait=true','--timeout=90s'])
    save(root/'probe-cleanup.json',{'namespace':name,'removed':True,'api_restored':api,'guard':guard(c,baseline),'idle':idle(c)})


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('action',choices=('prepare','validate','run','cleanup'));p.add_argument('--config',type=Path,required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    signal.signal(signal.SIGTERM,lambda *_:(_ for _ in ()).throw(SystemExit('SIGTERM: preserve cleanup')))
    if a.action=='cleanup':
        c=m.cl.config(a.config);root=a.output.resolve()
        if dt.datetime.fromisoformat(c['EXPIRES_AT'])<=dt.datetime.now(dt.timezone.utc):raise ValueError('Lease expired; never contact reassigned nodes')
        if not root.is_relative_to(REPO/'cloudlab/results'):raise ValueError('Owned local experiment directory required')
    else:c=campaign.configure(a.config,a.output);root=Path(c['E1_ROOT'])
    with control.Connections(c) as rpc:
        c['_rpc']=rpc
        if a.action=='prepare':prepare(c,root)
        elif a.action=='cleanup':cleanup(c,root)
        else:run(c,root,validation=a.action=='validate')
