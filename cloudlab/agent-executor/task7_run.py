"""Run four prompt/tool roles in AX and independently grade exact sales answers.

Execute on the dedicated experiment's node0. No netem or public-network changes.
Golden answers stay in the controller, never in the uploaded sandbox payload.
"""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time
from urllib.parse import urlsplit

from ax_runtime import Session, HERE, add_arguments, command, terminate_on_signal
import placement
from task7_data import CASES
from task7_tools import ROLES


def validate_placement(actual, layout):
    if len(actual) != 4 or any(not v.get('node') or not v.get('worker_ip') for v in actual.values()):
        raise ValueError('Four task placements must be independently resolved')
    expected = Counter({'node1':4}) if layout == 'local' else Counter({'node1':2,'node2':2})
    if Counter(v['node'] for v in actual.values()) != expected:
        raise ValueError('Observed physical layout differs from requested one')
    if len({v['worker_ip'] for v in actual.values()}) != 4:
        raise ValueError('Expected one independent actor per worker')


def grade(workflow, cases, golden, mode):
    results = workflow.get('cases', [])
    if workflow.get('status') != 'ok' or workflow.get('mode') != mode:
        raise ValueError('Workflow status/mode mismatch')
    if [r['case_id'] for r in results] != [c['id'] for c in cases]:
        raise ValueError('Missing, extra or out-of-order case results')
    checks = []
    for result in results:
        expected = golden[result['case_id']]
        stages = result['stages']
        if set(stages) != {'sql','analysis','report'}:
            raise ValueError('Missing role stages')
        for role in ('analysis','report'):
            observed = {k:stages[role]['result'].get(k) for k in expected}
            if observed != expected:
                raise ValueError('Golden facts mismatch for '+result['case_id']+'/'+role)
        traces = [*result['coordinator_traces'], *[t for s in stages.values() for t in s['traces']]]
        if len(traces) < 4 or any(t['model']['mode'] != mode for t in traces):
            raise ValueError('Invalid model provenance')
        if mode == 'llm' and any(not t['model'].get('api_call') or not t['model'].get('model') for t in traces):
            raise ValueError('Real-model response provenance missing')
        checks.append({'case_id':result['case_id'],'facts_match':True,
                       'model_actions':len(traces),'sql_attempts':len(stages['sql']['traces'])})
    return checks


def parse_workflow(output):
    lines = [l.removeprefix('WORKFLOW_RESULT ') for l in output.splitlines() if l.startswith('WORKFLOW_RESULT ')]
    if len(lines) != 1:
        raise ValueError('Expected one complete workflow result')
    return json.loads(lines[0])


def run(args):
    args.actor_count = 4
    args.real = args.mode == 'llm'
    context_bytes=getattr(args,'sql_context_bytes',0)
    barrier=getattr(args,'measurement_barrier',False)
    if context_bytes and args.mode!='scripted':
        raise ValueError('Synthetic payload stress must not be sent to the real model')
    key = ''
    if args.real:
        if not args.key_file.is_file() or args.key_file.stat().st_mode & 0o077:
            raise ValueError('Create a credential file readable only by its owner; never paste it in argv')
        key = args.key_file.read_text().strip()
        if not key:
            raise ValueError('Empty model credential; no scripted fallback')
    if len(args.cases) != len(set(args.cases)):
        raise ValueError('Duplicate requested cases')
    cases = [next(c for c in CASES if c['id'] == name) for name in args.cases]
    golden_path = HERE / 'fixtures/task7-golden.json'
    golden = json.loads(golden_path.read_text())
    planned = None
    if getattr(args,'placement_plan',None):
        policy = json.loads(args.placement_plan.read_text())
        planned = policy[args.plan_variant]['placement']
        if set(planned) != set(ROLES) or Counter(planned.values()) != Counter({'node1':2,'node2':2}) or args.layout != 'split':
            raise ValueError('Native plans require all four roles and two actor slots per physical worker node')
    with Session(args) as session:
        placement.KC = session.kubectl
        processes, handles = [], []
        coordinator_process = None
        record = {'schema_version':1,'run_id':session.id,'experiment_label':getattr(args,'experiment_label',None),'mode':args.mode,'layout':args.layout,
                  'model_requested':args.model if args.real else None, 'api_base_url':args.api_base_url if args.real else None, 'valid':False,'status':'failed',
                  'case_ids':args.cases,'measurement_scope':'four-role AX workflow, synthetic SQLite data',
                  'netem_applied':False,'sql_context_bytes':context_bytes,'measurement_barrier':barrier,'golden_sha256':hashlib.sha256(golden_path.read_bytes()).hexdigest()}
        try:
            relay_url = session.relay(real=args.real, api_host=urlsplit(args.api_base_url).hostname)
            if planned is not None:
                from task8_native import NativeTemplates
                session.native_manager = NativeTemplates(session)
                session.native_manager.start()
            tasks = {role:session.task(role,gateway=True,template=session.id+'-'+planned[role] if planned else None) for role in ROLES}
            request = {'run_id':session.id,'experiment_label':getattr(args,'experiment_label',None),'mode':args.mode,'model':args.model,
                       'relay':relay_url,'tasks':tasks,'cases':cases,'api_base_url':args.api_base_url,'sql_context_bytes':context_bytes}
            for task in tasks.values():
                for filename in ('task7_data.py','task7_tools.py','task7_agent.py'):
                    session.upload(task,filename,(HERE/filename).read_text())
                session.upload(task,'task7_request.json',json.dumps(request,ensure_ascii=False))
                if args.real:
                    session.upload(task,'dk',key,private=True)
            actual = placement.task_nodes(list(tasks.values()))
            validate_placement(actual,args.layout)
            if planned and any(actual[tasks[role]]['node'] != planned[role] for role in ROLES):
                raise ValueError('Native selector placement differs from requested role assignment')
            record['placement'] = actual
            record['placement_policy'] = {'variant':args.plan_variant,'roles':planned} if planned else None
            def argv(role):
                return session.axcli + ['ssh',tasks[role],'--','python3','/tmp/task7_agent.py','--role',role]
            ready_start = time.monotonic()
            for role in ROLES[1:]:
                log = (session.out/(role+'.log')).open('w')
                handles.append(log)
                process = subprocess.Popen(argv(role),stdout=log,stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL, env={**os.environ,'KUBECONFIG':'/etc/kubernetes/admin.conf'})
                processes.append((role,process))
            for _ in range(90):
                if any(p.poll() is not None for _,p in processes):
                    raise RuntimeError('Peer exited before workflow start')
                if all('"event": "ready"' in (session.out/(role+'.log')).read_text() for role,_ in processes):
                    break
                time.sleep(.5)
            else:
                raise TimeoutError('Peer readiness deadline exceeded')
            record['peer_setup_ms'] = round((time.monotonic()-ready_start)*1000,3)
            if barrier:
                (session.out/'MEASUREMENT_READY').write_text(json.dumps({'run_id':session.id,'controller_pid':os.getpid(),'experiment_label':getattr(args,'experiment_label',None),'roles':planned,'sql_context_bytes':context_bytes}))
                for _ in range(240):
                    if (session.out/'GO').exists():break
                    time.sleep(.5)
                else:raise TimeoutError('Measurement start barrier expired')
            start = time.monotonic()
            with (session.out/'coordinator.log').open('w') as coordinator_log:
                coordinator_process = subprocess.Popen(argv('coordinator'),stdout=coordinator_log,stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,env={**os.environ,'KUBECONFIG':'/etc/kubernetes/admin.conf'})
                coordinator_process.wait(timeout=600)
            output = (session.out/'coordinator.log').read_text()
            if coordinator_process.returncode:
                raise RuntimeError('Coordinator failed; see captured coordinator.log')
            record['controller_wall_ms'] = round((time.monotonic()-start)*1000,3)
            (session.out/'coordinator.log').write_text(output)
            for _,process in processes:
                process.wait(timeout=30)
                if process.returncode:
                    raise RuntimeError('Peer AX SSH process failed')
            if barrier:
                (session.out/'MEASUREMENT_DONE').write_text(str(time.monotonic()))
                for _ in range(240):
                    if (session.out/'COUNTERS_COLLECTED').exists():break
                    time.sleep(.5)
                else:raise TimeoutError('Measurement end barrier expired')
            workflow = parse_workflow(output)
            if workflow.get('run_id') != session.id:
                raise ValueError('Workflow run identity mismatch')
            record['checks'] = grade(workflow,cases,golden,args.mode)
            after = placement.task_nodes(list(tasks.values()))
            if after != actual:
                raise ValueError('Physical placement changed during workflow')
            record.update(workflow=workflow,placement_after=after,status='ok',valid=True)
            # All six message directions per case, including replies, are recorded by actual senders.
            messages = list(workflow['messages'])
            for role,_ in processes:
                for line in (session.out/(role+'.log')).read_text().splitlines():
                    if line.startswith('{'):
                        event = json.loads(line)
                        if event.get('event') == 'message_sent':
                            messages.append({k:event[k] for k in ('source','destination','request_id','kind','message_bytes')})
            if len(messages) != len(cases)*6:
                raise ValueError('Message accounting incomplete')
            record['messages'] = messages
            for result in workflow['cases']:
                (session.out/(result['case_id']+'-report.md')).write_text(result['stages']['report']['result']['markdown'])
        except BaseException as exc:
            record.update(valid=False,status='failed',error=type(exc).__name__)
            raise
        finally:
            cleanup_processes = [p for _,p in processes] + ([coordinator_process] if coordinator_process else [])
            for process in cleanup_processes:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill(); process.wait()
            for handle in handles:
                handle.close()
            (session.out/'task7-result.json').write_text(json.dumps(record,indent=2,ensure_ascii=False)+'\n')
    record['cleanup_ok'] = True
    (session.out/'task7-result.json').write_text(json.dumps(record,indent=2,ensure_ascii=False)+'\n')
    print(json.dumps({'run_id':session.id,'experiment_label':getattr(args,'experiment_label',None),'mode':args.mode,'status':record['status'],
                      'cases_passed':len(record['checks']),'outdir':str(session.out)},ensure_ascii=False))
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_arguments(parser)
    parser.add_argument('--experiment-label',help='opaque local measurement identifier; never a credential')
    parser.add_argument('--sql-context-bytes',type=int,choices=(0,32768,131072),default=0)
    parser.add_argument('--measurement-barrier',action='store_true',help='coordinate private-NIC counters; pauses require local measurement controller')
    parser.add_argument('--placement-plan',type=Path)
    parser.add_argument('--plan-variant',choices=('baseline','recommended'),default='recommended')
    parser.add_argument('--mode',required=True,choices=('llm','scripted'))
    parser.add_argument('--model',default='deepseek-v4.1-flash')
    parser.add_argument('--api-base-url',default='https://api.wokey.ai/v1')
    parser.add_argument('--key-file',type=Path,default=Path('/tmp/task7-api-key'))
    parser.add_argument('--cases',nargs='+',choices=[c['id'] for c in CASES],default=[c['id'] for c in CASES])
    args = parser.parse_args()
    with terminate_on_signal():
        run(args)


if __name__ == '__main__':
    main()
