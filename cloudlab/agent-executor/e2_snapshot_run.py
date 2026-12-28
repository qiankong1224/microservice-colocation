"""Optional E2: independently validate trusted Workspace cloning, then measure."""
import argparse
import datetime as dt
import hashlib
import json
from pathlib import Path
import time

from ax_runtime import terminate_on_signal
from bounded_runtime import BoundedSession
from e2_run import Connection,grade,location,save,task_metadata,timed
from e2_workspace import artifact_service,create_workspace,probe_clone


def main():
    p=argparse.ArgumentParser();p.add_argument('--context',required=True);p.add_argument('--outdir',type=Path,required=True)
    p.add_argument('--exclusive-pools',action='store_true');p.add_argument('--bundle',type=Path,required=True)
    p.add_argument('--bundle-sha256',required=True);p.add_argument('--expires-at',required=True)
    p.add_argument('--repetitions',type=int,choices=(1,5),default=5);p.add_argument('--environments',nargs='+',choices=('Light','Data'),default=['Light','Data'])
    a=p.parse_args();a.layout='split'
    if dt.datetime.fromisoformat(a.expires_at)-dt.datetime.now(dt.timezone.utc)<dt.timedelta(hours=1):raise ValueError('Cleanup hour reserved')
    a.outdir.mkdir(parents=True,exist_ok=False);output=a.outdir/'results.json'
    result={'status':'starting','method':'Snapshot-restore','paid_model_calls':0,'samples':[],'setup':[],
            'started_at':dt.datetime.now(dt.timezone.utc).isoformat(),'repetitions':a.repetitions,'environments':a.environments,
            'scope':'New Task from a trusted prewarmed Workspace tag; no arbitrary dirty Task clone or memory rewind'}
    save(output,result)
    try:
        with terminate_on_signal(),BoundedSession(a,{f'node{i}':int(i==2) for i in range(1,6)},max_tasks=1,purpose='E2') as session:
            result['session_id']=session.id;save(output,result)
            url,artifact_ms=timed(artifact_service,session,a.bundle,a.bundle_sha256)
            result['artifact_service_ms']=artifact_ms
            for environment in a.environments:
                workspace,setup=create_workspace(session,environment,url,a.bundle_sha256)
                result['setup'].append({'environment':environment,**setup});save(output,result)
                proof=probe_clone(session,workspace,environment,url,Connection)
                result['setup'][-1]['capability_validation']=proof;save(output,result)
                print(json.dumps({'event':'trusted_clone_verified','environment':environment}),flush=True)
                for repeat in range(1,a.repetitions+1):
                    if dt.datetime.fromisoformat(a.expires_at)-dt.datetime.now(dt.timezone.utc)<dt.timedelta(hours=1):raise ValueError('Cleanup hour reserved')
                    start=time.monotonic();task,create_ms=session.create_task(environment.lower()+'-snapshot-'+str(repeat),workspace=workspace)
                    conn=None
                    try:
                        _,resume_ms=timed(session.resume_owned,task);conn=Connection(session,task,environment)
                        check,verify_ms=conn.call('check')
                        if not check['all_declared_checks_clean']:raise ValueError('Trusted clone is contaminated')
                        work,roundtrip_ms=conn.call('work');grade(work)
                        ready_and_work_ms=(time.monotonic()-start)*1000
                        description=conn.description;process_start_ms=conn.start_ms
                        _,process_shutdown_ms=timed(conn.close);conn=None
                        _,suspend_ms=timed(session.ax,'suspend','task',task)
                        _,delete_ms=timed(session.ax,'delete','task',task);session.tasks.remove(task)
                        row={'environment':environment,'method':'Snapshot-restore','repeat':repeat,'task':task,
                            'create_ms':create_ms,'resume_ms':resume_ms,'process_start_ms':process_start_ms,'verify_ms':verify_ms,
                            'work':work,'work_roundtrip_ms':roundtrip_ms,'verification':check,'correct':True,
                            'request_ready_and_work_ms':ready_and_work_ms,'shutdown_process_ms':process_shutdown_ms,
                            'final_suspend_ms':suspend_ms,'delete_ms':delete_ms,'paid_model_calls':0,
                            'lifecycle_operational_ms':ready_and_work_ms+process_shutdown_ms+suspend_ms+delete_ms,
                            'description':description,'finished_at':dt.datetime.now(dt.timezone.utc).isoformat()}
                        # Resolve placement before deletion would be clearer; latest log
                        # event still binds this owned name to the stable worker Pod.
                        row['placement']=location(session,task)
                        result['samples'].append(row);save(output,result)
                        print(json.dumps({'event':'sample','environment':environment,'repeat':repeat,'correct':True}),flush=True)
                    finally:
                        if conn is not None:conn.close()
                        if task in session.tasks:session.release(task)
            result['status']='completed'
        result['finished_at']=dt.datetime.now(dt.timezone.utc).isoformat();save(output,result)
    except BaseException as exc:
        result.update(status='failed',error_type=type(exc).__name__,finished_at=dt.datetime.now(dt.timezone.utc).isoformat());save(output,result);raise
    print(json.dumps({'event':'completed','samples':len(result['samples'])}),flush=True)


if __name__=='__main__':main()
