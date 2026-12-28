"""Node0 E2 microbenchmark: trusted tools, one physical worker, no model API.

Fresh includes cached-image Task creation and explicit dependency provisioning.
Warm amortizes setup; suspend/resume preserves one logical Task; clean-reuse
only resets declared marker paths and starts a fresh Python process. No claim
of arbitrary-code sanitization, OS memory rewind or cross-tenant reuse.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import selectors
import signal
import subprocess
import time

from ax_runtime import terminate_on_signal
from bounded_runtime import BoundedSession
from placement import task_nodes


def save(path,data):
    temporary=path.with_suffix(path.suffix+'.tmp');temporary.write_text(json.dumps(data,indent=2)+'\n');temporary.replace(path)


class Connection:
    def __init__(self,session,task,environment):
        self.buffer=b'';self.started=time.monotonic()
        import tempfile
        self.error_log=tempfile.TemporaryFile()
        wrapper="import os,runpy,sys;os.setgroups([]);os.setgid(1000);os.setuid(1000);sys.argv=['/workspace/e2_tool.py',*sys.argv[1:]];runpy.run_path('/workspace/e2_tool.py',run_name='__main__')"
        self.p=subprocess.Popen(session.axcli+['ssh',task,'--','python3','-u','-c',wrapper,'--environment',environment],
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=self.error_log,
            env={**os.environ,'KUBECONFIG':'/etc/kubernetes/admin.conf'})
        try:
            line=self.line(90)
            if not line.startswith('E2_READY '):raise RuntimeError('Tool readiness protocol mismatch')
            self.description=json.loads(line[len('E2_READY '):]);self.start_ms=(time.monotonic()-self.started)*1000
            if self.description['uid']!=1000 or self.description['gid']!=1000:raise ValueError('Tool must run unprivileged')
        except BaseException:
            self.error_log.seek(0)
            # This subprocess only runs our fixed synthetic tool, never credentials.
            diagnostic=self.error_log.read(32768).decode(errors='replace')
            (session.out/(task+'-tool-start-error.txt')).write_text(diagnostic)
            self.abort();raise

    def line(self,timeout):
        deadline=time.monotonic()+timeout
        while b'\n' not in self.buffer:
            with selectors.DefaultSelector() as select:
                select.register(self.p.stdout,selectors.EVENT_READ)
                if not select.select(max(0,deadline-time.monotonic())):raise TimeoutError('Controlled tool response timeout')
                data=os.read(self.p.stdout.fileno(),65536)
                if not data:raise RuntimeError('Controlled tool connection closed')
                self.buffer+=data
            if len(self.buffer)>1024*1024:raise RuntimeError('Controlled tool response exceeds limit')
        line,self.buffer=self.buffer.split(b'\n',1);return line.decode()

    def call(self,op,**kwargs):
        started=time.monotonic();self.p.stdin.write((json.dumps({'op':op,**kwargs})+'\n').encode());self.p.stdin.flush()
        reply=json.loads(self.line(90))
        if reply.get('ok') is not True:raise RuntimeError('Controlled tool failed: '+str(reply.get('error_type')))
        return reply['result'],(time.monotonic()-started)*1000

    def close(self):
        if self.p.poll() is None:
            try:self.p.stdin.write(b'{"op":"exit"}\n');self.p.stdin.flush();self.p.wait(timeout=15)
            except (BrokenPipeError,subprocess.TimeoutExpired):self.abort()
        for f in (self.p.stdin,self.p.stdout):
            if f and not f.closed:f.close()
        if not self.error_log.closed:self.error_log.close()

    def abort(self):
        if self.p.poll() is None:
            self.p.terminate()
            try:self.p.wait(timeout=5)
            except subprocess.TimeoutExpired:self.p.kill();self.p.wait()
        for f in (self.p.stdin,self.p.stdout):
            if f and not f.closed:f.close()
        if not self.error_log.closed:self.error_log.close()


def timed(function,*args,**kwargs):
    start=time.monotonic();result=function(*args,**kwargs);return result,(time.monotonic()-start)*1000


def grade(result):
    expected={str(b):sum((i*37)%10000 for i in range(b,2000,4)) for b in range(4)}
    if result['row_count']!=2000 or result['totals']!=expected or result['mean_revenue']!=sum(expected.values())/2000 or result.get('read_only_enforced') is not True:
        raise ValueError('Independent fixed-tool arithmetic failed')
    return True


def prepare(session,task,environment,bundle,digest):
    started=time.monotonic()
    session.upload_text(task,'e2_tool.py',Path(__file__).with_name('e2_tool.py').read_text(),durable=True)
    dependency_ms=0
    if environment=='Data':
        before=time.monotonic();session.upload_bytes(task,bundle.read_bytes())
        script="""from pathlib import Path
import hashlib,tarfile,subprocess,sys
p=Path('/workspace/e2-dependencies.tar.gz')
assert hashlib.sha256(p.read_bytes()).hexdigest()==sys.argv[1]
target=Path('/workspace/e2-base');target.mkdir(exist_ok=True)
with tarfile.open(p) as t:t.extractall(target,filter='data')
files=sorted(str(x) for x in (target/'wheels').glob('*.whl'))
assert len(files)==9
subprocess.run([sys.executable,'-m','pip','install','--no-index','--no-deps','--no-cache-dir','--target',str(target/'deps'),*files],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True,timeout=120)
for wheel in (target/'wheels').glob('*'):wheel.unlink()
p.unlink()
print('E2_DEPENDENCIES_READY')
"""
        result=session.ax('ssh',task,'--','python3','-c',script,digest,timeout=180)
        if result.strip()!='E2_DEPENDENCIES_READY':raise RuntimeError('Dependency provisioning protocol mismatch')
        dependency_ms=(time.monotonic()-before)*1000
    return {'initialize_ms':(time.monotonic()-started)*1000,'dependency_provision_ms':dependency_ms}


def location(session,task):
    result=task_nodes([task])[task]
    if result['node']!='node2':raise ValueError('E2 physical placement differs from the frozen node2 worker')
    obj=json.loads(session.kc('-n','ate-workers','get','pod',result['worker_pod'],'-o','json'))
    result.update(worker_pod_uid=obj['metadata']['uid'],worker_images=[x.get('imageID') for x in obj['status'].get('containerStatuses',[])])
    return result


def task_metadata(session,task):
    # Task YAML contains only this experiment's synthetic configuration, no key.
    raw=session.ax('get','task',task)
    return {'task_yaml':raw,'task_yaml_sha256':hashlib.sha256(raw.encode()).hexdigest()}


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--context',required=True);parser.add_argument('--outdir',type=Path,required=True)
    parser.add_argument('--exclusive-pools',action='store_true');parser.add_argument('--bundle',type=Path,required=True)
    parser.add_argument('--bundle-sha256',required=True);parser.add_argument('--expires-at',required=True)
    parser.add_argument('--repetitions',type=int,choices=(1,5),default=5);parser.add_argument('--environments',nargs='+',choices=('Light','Data'),default=['Light','Data'])
    a=parser.parse_args();a.layout='split'
    if dt.datetime.fromisoformat(a.expires_at)-dt.datetime.now(dt.timezone.utc)<dt.timedelta(hours=1):raise ValueError('Reserved cleanup hour reached')
    if hashlib.sha256(a.bundle.read_bytes()).hexdigest()!=a.bundle_sha256:raise ValueError('Untrusted dependency bundle')
    a.outdir.mkdir(parents=True,exist_ok=False)
    result={'status':'starting','scope':'Controlled synthetic tools, no paid models; all variants same physical node2',
        'started_at':dt.datetime.now(dt.timezone.utc).isoformat(),'repetitions':a.repetitions,'environments':a.environments,
        'dependency_bundle_sha256':a.bundle_sha256,'samples':[],'setup':[],'paid_model_calls':0,
        'plan':{'methods':['Fresh-cached','Warm-session','Suspend-resume','Clean-reuse'],
            'order':'environment Light then Data; fixed method order; no inferential significance claims',
            'clean_scope':'10 controlled marker categories, process restart; same Task/tenant/network policy',
            'snapshot_size':'API does not expose snapshot object bytes; record logical workspace disk use separately',
            'dependency_immutability':'Root tool can write /workspace; not an immutable security boundary. Automatic reuse gate must fail closed for untrusted code.'}}
    output=a.outdir/'results.json';save(output,result)
    def record(sample):
        sample['finished_at']=dt.datetime.now(dt.timezone.utc).isoformat();result['samples'].append(sample);save(output,result)
        print(json.dumps({'event':'sample','environment':sample['environment'],'method':sample['method'],'repeat':sample['repeat'],'correct':sample['correct']}),flush=True)
    slots={f'node{i}':int(i==2) for i in range(1,6)}
    with terminate_on_signal():
        try:
            with BoundedSession(a,slots,max_tasks=1,purpose='E2') as session:
                result['session_id']=session.id;save(output,result)
                # Explicit unmeasured warmup establishes image-cached condition.
                task,_=session.create_task('cache-warmup');session.resume_owned(task)
                session.upload_text(task,'e2_tool.py',Path(__file__).with_name('e2_tool.py').read_text(),durable=True)
                connection=Connection(session,task,'Light')
                try:
                    grade(connection.call('work')[0]);result['warmup_placement']=location(session,task)
                    connection.call('dirty',nonce='fresh-destruction-probe')
                    result['pre_destroy_marker_check']=connection.call('check')[0]
                    if not all(result['pre_destroy_marker_check']['previous_marker_visible'].values()):raise ValueError('Destruction fixture incomplete')
                    session.ax('suspend','task',task)
                finally:connection.abort()
                session.ax('delete','task',task);session.tasks.remove(task);save(output,result)
                for environment in a.environments:
                    for method in result['plan']['methods']:
                        task=None;connection=None;setup={};first=True
                        try:
                            if method!='Fresh-cached':
                                task,create_ms=session.create_task(environment.lower()+'-'+method.lower())
                                _,resume_ms=timed(session.resume_owned,task)
                                setup={'create_ms':create_ms,'resume_ms':resume_ms,**prepare(session,task,environment,a.bundle,a.bundle_sha256)}
                                connection=Connection(session,task,environment)
                                setup.update(process_start_ms=connection.start_ms,description=connection.description,placement=location(session,task),**task_metadata(session,task))
                                if method=='Warm-session':
                                    warm_work,setup['warmup_work_roundtrip_ms']=connection.call('work');grade(warm_work)
                                    connection.call('dirty',nonce='same-authorized-session')
                                    setup['same_session_state_visible']=connection.call('check')[0]
                                    if not all(setup['same_session_state_visible']['previous_marker_visible'].values()):raise ValueError('Warm-session state probe failed')
                                    connection.call('cleanup')
                                result['setup'].append({'environment':environment,'method':method,**setup});save(output,result)
                            for repeat in range(1,a.repetitions+1):
                                if dt.datetime.fromisoformat(a.expires_at)-dt.datetime.now(dt.timezone.utc)<dt.timedelta(hours=1):raise ValueError('Reserved cleanup hour reached')
                                sample={'environment':environment,'method':method,'repeat':repeat,'create_ms':0,'resume_ms':0,
                                    'initialize_ms':0,'suspend_ms':0,'cleanup_ms':0,'verify_ms':0,'rebind_ms':0,'delete_ms':0,
                                    'paid_model_calls':0,'setup_amortized':method!='Fresh-cached'}
                                if method in ('Clean-reuse','Suspend-resume'):
                                    dirty,_=connection.call('dirty',nonce=environment+'-'+str(repeat))
                                    findings,_=connection.call('check')
                                    if not all(findings['previous_marker_visible'].values()):raise ValueError('Incomplete pre-clean fixture')
                                    sample['marker_creation']=dirty;sample['before_transition']=findings
                                start=time.monotonic()
                                if method=='Fresh-cached':
                                    task,sample['create_ms']=session.create_task(environment.lower()+'-fresh-'+str(repeat))
                                    _,sample['resume_ms']=timed(session.resume_owned,task)
                                    sample.update(prepare(session,task,environment,a.bundle,a.bundle_sha256))
                                    connection=Connection(session,task,environment);sample['process_start_ms']=connection.start_ms
                                elif method=='Suspend-resume':
                                    _,sample['suspend_ms']=timed(session.ax,'suspend','task',task)
                                    connection.abort();connection=None
                                    _,sample['resume_ms']=timed(session.resume_owned,task)
                                    connection=Connection(session,task,environment);sample['process_start_ms']=connection.start_ms
                                elif method=='Clean-reuse':
                                    clean,sample['cleanup_ms']=connection.call('cleanup');sample['cleanup_check']=clean
                                    if not clean['all_declared_checks_clean']:raise ValueError('Controlled cleanup failed')
                                    _,restart_close_ms=timed(connection.close);connection=Connection(session,task,environment)
                                    sample['process_restart_ms']=restart_close_ms+connection.start_ms
                                    rebound,sample['rebind_ms']=connection.call('rebind',nonce='logical-request-'+str(repeat))
                                    sample['mock_rebind']=rebound
                                sample['verification'],sample['verify_ms']=connection.call('check')
                                if method in ('Fresh-cached','Clean-reuse') and not sample['verification']['all_declared_checks_clean']:
                                    raise ValueError('Unexpected controlled residue')
                                sample['description']=connection.description
                                sample['work'],sample['work_roundtrip_ms']=connection.call('work');sample['correct']=grade(sample['work'])
                                sample['request_ready_and_work_ms']=(time.monotonic()-start)*1000
                                sample['task']=task
                                sample['placement']=location(session,task)
                                if method=='Fresh-cached':sample.update(task_metadata(session,task))
                                disk=session.ax('ssh',task,'--','du','-sb','/workspace').strip().split()[0]
                                sample['workspace_logical_bytes']=int(disk)
                                if method=='Fresh-cached':
                                    _,close_ms=timed(connection.close);connection=None
                                    _,sample['final_suspend_ms']=timed(session.ax,'suspend','task',task)
                                    _,sample['delete_ms']=timed(session.ax,'delete','task',task);session.tasks.remove(task);task=None
                                    sample['shutdown_process_ms']=close_ms
                                elif method=='Suspend-resume':
                                    # Continuation is measured as-is, then markers cleared outside its request window.
                                    cleanup,_=connection.call('cleanup');sample['post_request_cleanup']=cleanup
                                sample['controller_observed_wall_ms']=(time.monotonic()-start)*1000
                                sample['lifecycle_operational_ms']=sample['request_ready_and_work_ms']+sum(sample.get(k,0) for k in ('shutdown_process_ms','final_suspend_ms','delete_ms'))
                                record(sample)
                        finally:
                            if connection is not None:connection.close()
                            if task is not None:
                                _,teardown_ms=timed(session.release,task)
                                result.setdefault('shared_teardown',[]).append({'environment':environment,'method':method,'teardown_ms':teardown_ms});save(output,result)
                result['status']='completed'
            result['finished_at']=dt.datetime.now(dt.timezone.utc).isoformat();save(output,result)
        except BaseException as exc:
            result.update(status='failed',error_type=type(exc).__name__,finished_at=dt.datetime.now(dt.timezone.utc).isoformat());save(output,result)
            print(json.dumps({'event':'failed','error_type':type(exc).__name__}),flush=True);raise
    print(json.dumps({'event':'completed','samples':len(result['samples']),'output':str(output)}),flush=True)


if __name__=='__main__':main()
