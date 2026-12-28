"""Independent E2 arithmetic, declared-state and lifecycle accounting checks."""
import argparse
from collections import Counter,defaultdict
import csv
import json
import math
from pathlib import Path
import statistics

from sandbox_compatibility import CHECKS,compatibility_report,compare_costs
from ax_runtime import IMAGE

METHODS=('Fresh-cached','Warm-session','Suspend-resume','Clean-reuse','Snapshot-restore')
PACKAGES={'numpy':'2.3.5','pandas':'2.3.3','psycopg':'3.2.13','psycopg-binary':'3.2.13'}


def verify_work(row):
    expected={str(b):sum((i*37)%10000 for i in range(b,2000,4)) for b in range(4)}
    work=row['work']
    if row.get('correct') is not True or work['row_count']!=2000 or work['totals']!=expected or work['mean_revenue']!=sum(expected.values())/2000 or work['read_only_enforced'] is not True:
        raise ValueError('Independent arithmetic/read-only check failed')
    if row['description']['uid']!=1000 or row['description']['gid']!=1000:raise ValueError('Wrong process identity')
    if row['environment']=='Data' and any(row['description']['packages'].get(k)!=v for k,v in PACKAGES.items()):raise ValueError('Data dependency version drift')
    if row['placement']['node']!='node2' or not row['placement']['worker_pod_uid']:raise ValueError('Unresolved physical placement')
    if row.get('paid_model_calls')!=0:raise ValueError('No model calls permitted')
    if row['method'] in ('Fresh-cached','Clean-reuse','Snapshot-restore') and row['verification']['all_declared_checks_clean'] is not True:raise ValueError('Unexpected residue')
    if row['method']=='Clean-reuse':
        if set(row['before_transition']['previous_marker_visible'])!=set(CHECKS) or not all(row['before_transition']['previous_marker_visible'].values()):raise ValueError('Dirty fixture incomplete')
        if row['cleanup_check']['all_declared_checks_clean'] is not True:raise ValueError('Cleanup fixture failed')
    for key in ('request_ready_and_work_ms','lifecycle_operational_ms','create_ms','resume_ms','verify_ms','delete_ms'):
        if type(row[key]) not in (int,float) or not math.isfinite(row[key]) or row[key]<0:raise ValueError('Invalid measured duration')
    charged=row['request_ready_and_work_ms']+sum(row.get(k,0) for k in ('shutdown_process_ms','final_suspend_ms','delete_ms'))
    if abs(charged-row['lifecycle_operational_ms'])>1e-6:raise ValueError('Lifecycle accounting mismatch')


def analyze(root,snapshot=None,output=None):
    data=json.loads((root/'raw/results/results.json').read_text())
    if data['status']!='completed' or data['paid_model_calls']!=0:raise ValueError('Completed no-model batch required')
    rows=data['samples'];reps=data['repetitions']
    wanted={(e,m) for e in data['environments'] for m in METHODS[:4]}
    if Counter((r['environment'],r['method']) for r in rows)!=Counter({k:reps for k in wanted}):raise ValueError('Incomplete or mixed E2 matrix')
    worker_uids={r['placement']['worker_pod_uid'] for r in rows}
    if len(worker_uids)!=1:raise ValueError('Standard benchmark worker restarted')
    shared={}
    for setup in data['setup']:
        shared[(setup['environment'],setup['method'])]=sum(setup.get(k,0) for k in ('create_ms','resume_ms','initialize_ms','process_start_ms','warmup_work_roundtrip_ms'))
    for teardown in data['shared_teardown']:
        key=(teardown['environment'],teardown['method']);shared[key]+=teardown['teardown_ms']
    sources=[root]
    if snapshot:
        snap=json.loads((snapshot/'raw/results/results.json').read_text())
        if snap['status']!='completed' or snap['paid_model_calls']!=0:raise ValueError('Snapshot batch incomplete')
        if Counter((r['environment'],r['method']) for r in snap['samples'])!=Counter({(e,'Snapshot-restore'):snap['repetitions'] for e in snap['environments']}):raise ValueError('Snapshot matrix incomplete')
        for setup in snap['setup']:
            if setup['capability_validation']['clean_clone_verified'] is not True:raise ValueError('Unverified snapshot clone')
            key=(setup['environment'],'Snapshot-restore');shared[key]=setup['prewarm_ms']
        # Artifact service is one-time shared setup, split across environments.
        for key in [k for k in shared if k[1]=='Snapshot-restore']:shared[key]+=snap['artifact_service_ms']/len(snap['environments'])
        rows=rows+snap['samples'];sources.append(snapshot)
    flattened=[];groups=defaultdict(list)
    for row in rows:
        verify_work(row);key=(row['environment'],row['method']);groups[key].append(row)
    for key,group in groups.items():
        if {r['repeat'] for r in group}!=set(range(1,len(group)+1)):raise ValueError('Duplicate/missing repeat')
        for row in group:
            flattened.append({'environment':key[0],'method':key[1],'repeat':row['repeat'],
                'create_ms':row['create_ms'],'resume_ms':row['resume_ms'],'initialize_ms':row.get('initialize_ms',0),
                'dependency_provision_ms':row.get('dependency_provision_ms',0),'process_start_ms':row.get('process_start_ms',0),
                'process_restart_ms':row.get('process_restart_ms',0),'import_ms':row['work']['import_ms'],
                'tool_ms':row['work']['tool_ms'],'work_roundtrip_ms':row['work_roundtrip_ms'],
                'suspend_ms':row.get('suspend_ms',0),'cleanup_ms':row.get('cleanup_ms',0),'verify_ms':row['verify_ms'],
                'rebind_ms':row.get('rebind_ms',0),'delete_ms':row['delete_ms'],
                'request_ready_and_work_ms':row['request_ready_and_work_ms'],'lifecycle_operational_ms':row['lifecycle_operational_ms'],
                'shared_setup_teardown_per_request_ms':shared.get(key,0)/len(group),
                'lifecycle_with_shared_allocation_ms':row['lifecycle_operational_ms']+shared.get(key,0)/len(group),
                'workspace_logical_bytes':row.get('workspace_logical_bytes'),'peak_rss_bytes':row['work']['peak_rss_bytes'],
                'node':'node2','worker_pod_uid':row['placement']['worker_pod_uid'],'correct':True,'paid_model_calls':0})
    summary=[]
    for key in groups:
        selected=[r for r in flattened if (r['environment'],r['method'])==key]
        summary.append({'environment':key[0],'method':key[1],'n':len(selected),**{
            name:statistics.mean(r[name] for r in selected) for name in ('request_ready_and_work_ms','lifecycle_operational_ms','shared_setup_teardown_per_request_ms','lifecycle_with_shared_allocation_ms','import_ms','tool_ms','peak_rss_bytes')}})
    out=output or root/'analysis';out.mkdir(exist_ok=False)
    for filename,values in [('samples.csv',flattened),('summary.csv',summary)]:
        with (out/filename).open('w',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=list(values[0]));writer.writeheader();writer.writerows(values)
    report={'status':'verified','samples':len(flattened),'sources':[str(x) for x in sources],'paid_model_calls':0,
        'checks':{'independent_integer_arithmetic':True,'read_only_sqlite_enforced':True,'same_node2':True,'unprivileged_uid_1000':True,'standard_worker_pod_stable':True,'all_clean_reuse_checks':True},
        'suspend_retention_counts':dict(Counter(k for r in rows if r['method']=='Suspend-resume' for k,v in r['verification']['previous_marker_visible'].items() if v)),
        'limitations':['Fixed-order descriptive microbenchmark; no randomized cross-method causal inference.',
            'Fresh-cached means Python base image cached; Data wheels cached on node0, explicitly transferred and installed for each fresh Task.',
            'Warm/clean/suspend shared setup and teardown allocated across measured requests; diagnostic marker construction excluded.',
            'Snapshot prewarm and artifact service separately charged and amortized; snapshot object byte size unavailable, workspace du is logical files only.',
            'Clean-reuse resets ten declared marker categories then restarts Python in the same Task/security domain. No new AX identity or network-policy rebinding claimed.',
            'Root can modify dependencies and restored files become UID1000-owned. Untrusted-code reuse eligibility remains denied; no immutable layer guarantee.']}
    matrix=[];costs=[]
    for environment in data['environments']:
        observed=next(r for r in rows if r['environment']==environment and r['method']=='Clean-reuse')
        req={'image_digest':IMAGE,'python_version':observed['description']['python_version'],
            'packages':{k:v for k,v in observed['description']['packages'].items() if k in PACKAGES},
            'resources':{'cpu_millicores':500,'memory_bytes':512*1024**2,'gpu_count':0},
            'tenant_id':'controlled-e2','security_domain':'fixed-tools-only','filesystem_policy':'owned-task-workspace',
            'database_policy':'sqlite-mode-ro-query-only','network_policy':'no-task-gateway',
            'arbitrary_code':False,'reuse_mode':'clean_reuse','logical_task_id':observed['task'],'agent_id':'next-logical-request'}
        caps={k:req[k] for k in ('image_digest','python_version','packages','resources','tenant_id','security_domain','filesystem_policy','database_policy','network_policy')}
        caps.update(base_image_verified=True,dependency_layer_user_writable=None)
        state={'dependency_integrity_verified':None,'arbitrary_code_executed':False,'safety_domain_verified':True,
            'tenant_id':req['tenant_id'],'security_domain':req['security_domain'],'status':'ready','logical_task_id':req['logical_task_id'],
            'last_agent_id':'previous-logical-request','cleanup_results':{k:not v for k,v in observed['verification']['previous_marker_visible'].items()},
            'credentials_rebound_to':None,'filesystem_policy_rebound':False,'database_policy_rebound':False,'network_policy_rebound':False}
        actual=compatibility_report(req,caps,state)
        matrix.append({'environment':environment,'case':'Measured controlled-clean mechanics; immutable dependency layer / AX identity rebind unverified',
                       'data_source':'measured_descriptors_with_explicit_unknowns',**actual})
        cross={**req,'security_domain':'different-domain'}
        matrix.append({'environment':environment,'case':'Counterfactual cross-security-domain request','data_source':'counterfactual_request',**compatibility_report(cross,caps,state)})
        clean=groups[(environment,'Clean-reuse')];fresh=groups[(environment,'Fresh-cached')]
        mean=lambda records,key:statistics.mean(r.get(key,0) for r in records)
        costs.append({'environment':environment,**compare_costs(
            {'cleanup':mean(clean,'cleanup_ms'),'verify':mean(clean,'verify_ms'),'rebind':mean(clean,'rebind_ms'),'adapt':mean(clean,'process_restart_ms'),'queue':0},
            {'create':mean(fresh,'create_ms')+mean(fresh,'resume_ms'),'initialize':mean(fresh,'initialize_ms')+mean(fresh,'process_start_ms')+mean(fresh,'verify_ms'),'queue':0},
            compatible_result=actual['compatible'],data_source='measured'),
            'scope':'Observed synchronous costs; any queue wait already included in calls. Zero additional queue term is accounting, not a measured absence of scheduler waiting. Safety gate takes precedence over potential speed.'})
    (out/'compatibility.json').write_text(json.dumps({'matrix':matrix,'costs':costs,
        'scope':'No automatic untrusted-code reuse approved; controlled benchmark success is not a safety proof.'},indent=2)+'\n')
    (out/'checks.json').write_text(json.dumps(report,indent=2)+'\n');return out,report


def main():
    p=argparse.ArgumentParser();p.add_argument('root',type=Path);p.add_argument('--snapshot',type=Path);p.add_argument('--output',type=Path);a=p.parse_args()
    out,report=analyze(a.root,a.snapshot,a.output);print(json.dumps({'out':str(out),**report}))


if __name__=='__main__':main()
