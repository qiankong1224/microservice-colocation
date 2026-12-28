"""Controller-side nine-actor workflow. Golden/reference stays on node0."""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time

from ax_runtime import Session,add_arguments,terminate_on_signal
import placement
from task8_native import NativeTemplates
import task8_scale as s
from task8_scale_reference import golden


def event_lines(path,event):
    return [json.loads(line) for line in path.read_text().splitlines() if line.startswith('{') and json.loads(line).get('event')==event]


def grade(workflow,logs,copies,mode):
    expected=golden(copies)
    if workflow['actor_count']!=9 or workflow['mode']!=mode or set(workflow['reports'])!=set(s.BRANCHES):raise ValueError('Invalid workload identity')
    for branch,want in expected.items():
        row_artifact=json.loads((logs/('sql_'+branch+'-rows.json')).read_text())
        rows=row_artifact['rows'];audit=workflow['audit'][branch];report=workflow['reports'][branch]
        facts={k:v for k,v in want.items() if k!='row_count'}
        if len(rows)!=want['row_count'] or s.row_digest(rows)!=row_artifact['row_sha256'] or s.row_digest(rows)!=audit['row_sha256']:
            raise ValueError('Independent SQL row count/hash mismatch')
        # Independently re-sum the saved rows; no trust in a model success flag.
        totals={}
        for row in rows:totals[row['group_key']]=totals.get(row['group_key'],0)+row['revenue_cents']
        if totals!=facts['metrics_cents'] or report['analysis']!=facts or audit['facts']!=facts:raise ValueError('Golden arithmetic mismatch')
        if any(report['report'].get(k)!=v for k,v in facts.items()):raise ValueError('Report facts mismatch')
        (logs/(branch+'-report.md')).write_text(report['report']['markdown'])
    groups=[('coordinator',workflow['coordinator_traces']),('validator',workflow['validator_traces'])]
    for report in workflow['reports'].values():
        groups += [(kind,report[kind+'_traces']) for kind in ('sql','analysis','report')]
    for kind,group in groups:
        if not group or group[-1].get('tool_success') is not True:raise ValueError('Missing successful final tool action')
        if len(group)>(2 if kind=='sql' else 1):raise ValueError('Tool retry budget exceeded')
    traces=[t for _,group in groups for t in group]
    if any(t['model']['mode']!=mode or bool(t['model']['api_call'])!=(mode=='llm') for t in traces):raise ValueError('Mode provenance mismatch')
    if mode=='llm' and any(not isinstance(t['model'].get('model'),str) or not t['model']['model'] for t in traces):raise ValueError('Missing returned model identifier')
    calls=sum(bool(t['model']['api_call']) for t in traces)
    if calls>14:raise ValueError('Functional-run API budget exceeded')
    return {'questions_passed':len(expected),'api_calls':calls,'model_actions':len(traces),
            'models_returned':sorted({t['model']['model'] for t in traces if t['model']['api_call']})}


def run(args):
    lifecycle_started=time.monotonic()
    args.actor_count=9;args.real=args.mode=='llm'
    if args.layout!='split':raise ValueError('Nine-actor comparison fixes node1=5, node2=4')
    if args.plan:
        plan=json.loads(args.plan.read_text())
        if plan['fixture_copies']!=args.fixture_copies or plan['actor_count']!=9:raise ValueError('Plan workload mismatch')
        roles=plan['strategies'][args.strategy]['placement']
    else:
        if args.strategy!='staged':raise ValueError('Profile/freeze a plan before optimization')
        roles={r:('node1' if r in ('coordinator','validator') or r.startswith('sql_') else 'node2') for r in s.ROLES}
    capacities = getattr(args, 'node_slots', None) or {'node1':5,'node2':4}
    s.validate_roles(roles, capacities)
    if getattr(args, 'node_slots', None) and args.real:
        raise ValueError('Six-node E1 is scripted only; model calls are prohibited')
    key=''
    if args.real:
        if not args.key_file or not args.key_file.is_file() or args.key_file.stat().st_mode&0o077:raise ValueError('Owner-only credential file required')
        key=args.key_file.read_text().strip()
        if not key:raise ValueError('Empty model key')
    with Session(args) as session:
        placement.KC=session.kubectl
        record={'schema_version':1,'run_id':session.id,'actor_count':9,'fixture_copies':args.fixture_copies,
            'mode':args.mode,'strategy':args.strategy,'roles':roles,'status':'failed','valid':False,
            'experiment_label':args.experiment_label,'extra_context_bytes':0,'netem':False,
            'scope':'three parallel SQL/analysis branches, report fan-in and independent row auditor; separate from four-role Task8',
            'api_base_url':args.api_base_url if args.real else None,'model_requested':args.model if args.real else None}
        if getattr(args,'node_slots',None):
            record.update(capacities=capacities,extra_rtt_ms=args.extra_rtt_ms,netem=args.extra_rtt_ms>0,
                          network_protocol='Site-specific private NIC prio/netem; matched queue hierarchy in both 0/50ms arms; startup unshaped')
        processes=[];handles=[];coordinator=None
        try:
            relay=session.relay(real=args.real,api_host='api.wokey.ai')
            session.native_manager=NativeTemplates(session);session.native_manager.start()
            tasks={role:session.task(role.replace('_','-'),gateway=True,template=session.id+'-'+roles[role]) for role in s.ROLES}
            request={'run_id':session.id,'tasks':tasks,'relay':relay,'mode':args.mode,'model':args.model,
                     'api_base_url':args.api_base_url,'fixture_copies':args.fixture_copies}
            if getattr(args,'trace_v4',False):request['trace_v4']=True
            for task in tasks.values():
                for filename in ('task7_data.py','task7_tools.py','task7_agent.py','task8_scale.py','task8_scale_agent.py'):
                    session.upload(task,filename,(Path(__file__).parent/filename).read_text())
                session.upload(task,'scale_request.json',json.dumps(request))
                if key:session.upload(task,'dk',key,private=True)
            actual=placement.task_nodes(list(tasks.values()))
            if Counter(v['node'] for v in actual.values())!=Counter(capacities) or len({v['worker_ip'] for v in actual.values()})!=9:
                raise ValueError('Nine distinct workers and 5+4 physical layout required')
            if any(actual[tasks[r]]['node']!=roles[r] for r in roles):raise ValueError('Native role placement mismatch')
            record['placement_before']=actual
            def argv(role):return session.axcli+['ssh',tasks[role],'--','python3','/tmp/task8_scale_agent.py','--role',role]
            env={**os.environ,'KUBECONFIG':'/etc/kubernetes/admin.conf'}
            for role in s.ROLES[1:]:
                log=(session.out/(role+'.log')).open('w');handles.append(log)
                process=subprocess.Popen(argv(role),stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,env=env)
                processes.append((role,process))
            for _ in range(120):
                if any(p.poll() is not None for _,p in processes):raise RuntimeError('Peer failed before readiness')
                if all('"event": "ready"' in (session.out/(r+'.log')).read_text() for r,_ in processes):break
                time.sleep(.5)
            else:raise TimeoutError('Peer readiness timeout')
            if getattr(args,'lifecycle_timing',False):record['startup_to_peer_ready_ms']=(time.monotonic()-lifecycle_started)*1000
            barrier_started=time.monotonic()
            if args.measurement_barrier:
                ready=session.out/'MEASUREMENT_READY'
                temporary=session.out/'ready.pending'
                temporary.write_text(json.dumps({'run_id':session.id,'roles':roles,'actor_count':9,'controller_pid':os.getpid()}))
                os.replace(temporary,ready)
                for _ in range(240):
                    if (session.out/'GO').exists():break
                    time.sleep(.5)
                else:raise TimeoutError('Start barrier timeout')
            if getattr(args,'lifecycle_timing',False):record['pre_workflow_barrier_ms']=(time.monotonic()-barrier_started)*1000
            start=time.monotonic()
            with (session.out/'coordinator.log').open('w') as log:
                coordinator=subprocess.Popen(argv('coordinator'),stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,env=env)
                coordinator.wait(timeout=300)
            if coordinator.returncode:raise RuntimeError('Coordinator failed')
            record['controller_wall_ms']=round((time.monotonic()-start)*1000,3)
            for _,p in processes:
                p.wait(timeout=30)
                if p.returncode:raise RuntimeError('Peer failed')
            if args.measurement_barrier:
                (session.out/'MEASUREMENT_DONE').write_text(str(time.monotonic()))
                for _ in range(240):
                    if (session.out/'COUNTERS_COLLECTED').exists():break
                    time.sleep(.5)
                else:raise TimeoutError('Counter collection barrier timeout')
            for branch in s.BRANCHES:
                name='sql_'+branch
                raw=session.ax('ssh',tasks[name],'--','cat','/tmp/'+name+'-rows.json')
                (session.out/(name+'-rows.json')).write_text(raw)
            lines=[line.removeprefix('SCALE_WORKFLOW_RESULT ') for line in (session.out/'coordinator.log').read_text().splitlines() if line.startswith('SCALE_WORKFLOW_RESULT ')]
            if len(lines)!=1:raise ValueError('Missing workflow result')
            workflow=json.loads(lines[0]);checks=grade(workflow,session.out,args.fixture_copies,args.mode)
            if getattr(args,'lifecycle_timing',False):
                record['question_release_ms']={branch:workflow['elapsed_ms'] for branch in s.BRANCHES}
                record['question_release_semantics']='All three answers released together after the mandatory independent Quality barrier'
            after=placement.task_nodes(list(tasks.values()))
            if after!=actual:raise ValueError('Physical placement drift')
            messages=[]
            for role in s.ROLES:
                messages.extend({k:v[k] for k in ('source','destination','request_id','kind','message_bytes')} for v in event_lines(session.out/(role+'.log'),'message_sent'))
            if len(messages)!=14:raise ValueError('Expected exactly fourteen data-flow messages')
            record.update(status='ok',valid=True,workflow=workflow,checks=checks,placement_after=after,messages=messages)
        except BaseException as exc:
            record['error_type']=type(exc).__name__;raise
        finally:
            for process in [p for _,p in processes]+([coordinator] if coordinator else []):
                if process.poll() is None:
                    process.terminate()
                    try:process.wait(timeout=5)
                    except subprocess.TimeoutExpired:process.kill();process.wait()
            for handle in handles:handle.close()
            (session.out/'scale-result.json').write_text(json.dumps(record,indent=2,ensure_ascii=False)+'\n')
    record['cleanup_ok']=True
    if getattr(args,'lifecycle_timing',False):record['lifecycle_total_ms']=(time.monotonic()-lifecycle_started)*1000
    (session.out/'scale-result.json').write_text(json.dumps(record,indent=2,ensure_ascii=False)+'\n')
    print(json.dumps({'run_id':record['run_id'],'status':record['status'],'checks':checks}),flush=True)
    return record


def main():
    p=argparse.ArgumentParser(description=__doc__);add_arguments(p)
    p.add_argument('--mode',choices=('scripted','llm'),default='scripted');p.add_argument('--fixture-copies',type=int,choices=(1,10,100),default=100)
    p.add_argument('--strategy',choices=('staged','balanced_random','actor_cut','transport_aware','network_aware'),default='staged')
    p.add_argument('--plan',type=Path);p.add_argument('--key-file',type=Path)
    p.add_argument('--model',default='deepseek-v4.1-flash');p.add_argument('--api-base-url',default='https://api.wokey.ai/v1')
    p.add_argument('--measurement-barrier',action='store_true');p.add_argument('--experiment-label')
    p.add_argument('--trace-v4',action='store_true')
    p.add_argument('--node-slots',type=json.loads,help='Explicit six-node E1 worker capacities as JSON')
    p.add_argument('--lifecycle-timing',action='store_true')
    p.add_argument('--extra-rtt-ms',type=int,choices=(0,50),default=0)
    args=p.parse_args()
    with terminate_on_signal():run(args)

if __name__=='__main__':main()
