"""Local bounded controller for the separate nine-actor CloudLab experiment."""
import argparse
import datetime as dt
import hashlib
import io
import json
from pathlib import Path
import shlex
import subprocess
import tarfile
import tempfile
import threading
import time
import uuid
import os

import task8_measure as m
from task8_batch import guard
import task8_scale as scale

CODE=m.REMOTE+'/task8-scale-code'
RESULTS=m.REMOTE+'/task8-scale-results'


class Connections(m.Connections):
    """Bounded, diagnostic retries for side-effect-free SSH readiness only."""
    def __init__(self,c):
        super().__init__(c)
        self.diagnostics=Path(tempfile.mkdtemp(prefix='colocation-nine-ssh-'))
        self.handshake_retries=[]

    def __enter__(self):
        try:
            for node in m.cl.NODES:
                for attempt in range(3):
                    path=self.diagnostics/(node+'-'+uuid.uuid4().hex[:8]+'.stderr')
                    fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
                    with os.fdopen(fd,'wb') as log:
                        process=subprocess.Popen(m.ssh_args(self.c,node)+['sudo -n python3 -u -c '+shlex.quote(m.RPC_SERVER)],
                            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=log)
                    self.processes[node]=process;self.locks[node]=threading.Lock()
                    try:
                        if self.call(node,"print('ready')").strip()!=b'ready':raise RuntimeError('Bad readiness reply')
                        break
                    except (RuntimeError,OSError,TimeoutError,ValueError) as exc:
                        self.handshake_retries.append({'node':node,'attempt':attempt+1,'error_type':type(exc).__name__,'diagnostic':str(path)})
                        self._close(process)
                        if attempt==2:raise RuntimeError('SSH readiness failed on '+node+'; private diagnostic '+str(path)) from exc
                        time.sleep(.5)
            return self
        except BaseException:self.__exit__(None,None,None);raise

    @staticmethod
    def _close(process):
        try:process.stdin.close()
        except OSError:pass
        try:process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:process.wait(timeout=5)
            except subprocess.TimeoutExpired:process.kill();process.wait()
        if process.stdout:process.stdout.close()

    def __exit__(self,*_):
        for process in self.processes.values():self._close(process)


def refresh_controls(c):
    """Reauthenticate idle measurement channels after slow actor provisioning.

    These are local RPC SSH processes, distinct from the foreground workflow
    connection. No measured workflow has started, and no remote mutation is
    retried. Reuse the same context object so its eventual exit closes them.
    """
    pool=c.get('_rpc')
    if pool is None:return
    for process in pool.processes.values():
        Connections._close(process)
    pool.processes.clear();pool.locks.clear();pool.__enter__()


def stop_controller_script(pidfile,label,run):
    # Signal the Python controller only. Killing GNU timeout's process group
    # also kills its AX forward and prevents the controller from cleaning up.
    return f'''from pathlib import Path
import os,signal,json
label={label.encode()!r};expected={str(CODE+'/task8_scale_run.py').encode()!r};candidates=set()
ready=Path('{RESULTS}')/str({run!r})/'MEASUREMENT_READY'
if ready.exists():
 pid=json.loads(ready.read_text()).get('controller_pid')
 if pid:candidates.add(int(pid))
p=Path({pidfile!r})
if p.exists():
 wrapper=int(p.read_text());children=Path('/proc')/str(wrapper)/'task'/str(wrapper)/'children'
 if children.exists():candidates.update(map(int,children.read_text().split()))
verified=[]
for pid in candidates:
 cmd=Path('/proc')/str(pid)/'cmdline'
 if cmd.exists():
  args=cmd.read_bytes().split(bytes([0]))
  if expected in args and label in args:verified.append(pid)
assert len(verified)<=1,'Ambiguous controller identity'
marker=(Path('{RESULTS}')/str({run!r})/'STOP_REQUESTED') if {run!r} else Path({(pidfile+'.stop')!r})
for pid in verified:
 try:
  with marker.open('x') as f:f.write(str(pid))
 except FileExistsError:continue
 try:os.kill(pid,signal.SIGTERM)
 except ProcessLookupError:pass
'''


def prepare(c,binary=Path('/tmp/colocation-placement-helper')):
    files=['ax_runtime.py','placement.py','relay.py','task7_data.py','task7_tools.py','task7_agent.py',
           'task8_plan.py','task8_native.py','task8_scale.py','task8_scale_reference.py','task8_scale_agent.py','task8_scale_run.py']
    buffer=io.BytesIO()
    with tarfile.open(fileobj=buffer,mode='w:gz') as tar:
        for name in files:tar.add(m.HERE/name,arcname=name)
    code=f'''from pathlib import Path
import tarfile,sys,json,hashlib
assert Path('{m.REMOTE}/owner').read_text().strip()=='colocation-cloudlab-v1'
p=Path('{CODE}');p.mkdir(mode=0o700,exist_ok=True)
Path('{m.REMOTE}/task8-control').mkdir(mode=0o700,exist_ok=True)
with tarfile.open(fileobj=sys.stdin.buffer,mode='r|gz') as tar:tar.extractall(p,filter='data')
print(json.dumps({{name:hashlib.sha256((p/name).read_bytes()).hexdigest() for name in {files!r}}}))
'''
    actual=json.loads(m.remote(c,'node0',code,buffer.getvalue()))
    wanted={name:hashlib.sha256((m.HERE/name).read_bytes()).hexdigest() for name in files}
    if actual!=wanted:raise ValueError('Remote source mismatch')
    helper_sha=m.remote(c,'node1',f"from pathlib import Path;import hashlib;print(hashlib.sha256(Path('{m.REMOTE}/task8-helper/placement-helper').read_bytes()).hexdigest())").decode().strip()
    if not binary.is_file() or helper_sha!=hashlib.sha256(binary.read_bytes()).hexdigest():raise ValueError('Native helper differs from the locally checked build')
    return {'sources':wanted,'helper_binary_sha256':helper_sha,'sandbox_omits_reference':True}


def execute(c,out,copies=100,strategy='staged',plan_path=None,mode='scripted',key_file=None,*,trace_v4=False,ready_hook=None,extra_rtt_ms=None):
    m.RESULTS=RESULTS
    six = len(m.cl.NODES) == 6
    strategies = ('staged','balanced_random','actor_cut','transport_aware') + (('network_aware',) if six else ())
    if mode not in ('scripted','llm') or strategy not in strategies:raise ValueError('Invalid condition')
    if six and mode != 'scripted':raise ValueError('Six-node E1 prohibits model calls')
    if six and extra_rtt_ms not in (0,50):raise ValueError('Six-node E1 requires an explicit frozen RTT condition')
    if (dt.datetime.fromisoformat(c['EXPIRES_AT'])-dt.datetime.now(dt.timezone.utc)).total_seconds()<3600:raise ValueError('Lease margin below one hour')
    label='scale-'+uuid.uuid4().hex[:12];out.mkdir(parents=True,exist_ok=True)
    pidfile=m.REMOTE+'/task8-control/'+label+'.pid';secret=m.REMOTE+'/credentials/'+label+'.key'
    args=['python3','-u',CODE+'/task8_scale_run.py','--context','kubernetes-admin@kubernetes','--layout','split',
        '--exclusive-pools','--outdir',RESULTS,'--mode',mode,'--fixture-copies',str(copies),'--strategy',strategy,
        '--measurement-barrier','--experiment-label',label]
    if six:args+=['--lifecycle-timing','--extra-rtt-ms',str(extra_rtt_ms)]
    if trace_v4:
        if mode!='scripted':raise ValueError('V4 measurements are scripted only')
        args.append('--trace-v4')
    if plan_path:
        raw=plan_path.read_bytes();plan=json.loads(raw)
        if plan['actor_count']!=9 or plan['fixture_copies']!=copies:raise ValueError('Plan/data mismatch')
        capacities = plan.get('capacities') if six else None
        scale.validate_roles(plan['strategies'][strategy]['placement'], capacities)
        if six:args+=['--node-slots',json.dumps(capacities,separators=(',',':'))]
        sha=hashlib.sha256(raw).hexdigest();remote_path=CODE+'/plan-'+sha[:12]+'.json'
        m.remote(c,'node0',f"from pathlib import Path;import sys;Path('{remote_path}').write_bytes(sys.stdin.buffer.read())",raw)
        args+=['--plan',remote_path]
    else:
        if strategy!='staged':raise ValueError('Freeze a measured plan before using an optimizer')
        sha=None
    if mode=='llm':args+=['--key-file',secret]
    seen=json.loads(m.remote(c,'node0',f"from pathlib import Path;import json;print(json.dumps([p.name for p in Path('{RESULTS}').glob('coloc-*')]))"))
    script='trap '+shlex.quote('rm -f '+shlex.quote(pidfile)+' '+shlex.quote(secret))+' EXIT\n'
    script+='timeout --signal=TERM --kill-after=120s 1200s '+shlex.join(args)+' &\nchild=$!\nprintf "%s" "$child" > '+shlex.quote(pidfile)+'\nwait "$child"'
    result={'label':label,'actor_count':9,'strategy':strategy,'fixture_copies':copies,'mode':mode,'plan_sha256':sha,'status':'failed',
            'measurement_started':False,'connection_protocol':'fresh SSH RPC channels at READY, before idle/counter windows'}
    if six:result['extra_rtt_ms']=extra_rtt_ms
    run=None;process=None;deadline=time.monotonic()+900
    try:
        if mode=='llm':
            if not key_file or not key_file.is_file() or key_file.stat().st_mode&0o077:raise ValueError('Owner-only model key required')
            raw=key_file.read_bytes().strip()
            if not raw:raise ValueError('Empty credential')
            m.remote(c,'node0',f"from pathlib import Path;import os,sys;p=Path('{m.REMOTE}/credentials');p.mkdir(mode=0o700,exist_ok=True);p.chmod(0o700);fd=os.open('{secret}',os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600);f=os.fdopen(fd,'wb');f.write(sys.stdin.buffer.read());f.close()",raw)
            del raw
        with (out/(label+'.log')).open('w') as log:
            process=subprocess.Popen(m.ssh_args(c,'node0')+['sudo -n bash -c '+shlex.quote(script)],stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT)
            while time.monotonic()<deadline:
                current=m.inspect(c,seen)
                if current:run=current['run_id']
                if current and current['ready']:break
                if process.poll() is not None:raise RuntimeError('Nine-actor run failed before READY')
                time.sleep(1)
            else:raise TimeoutError('Readiness deadline')
            refresh_controls(c)
            if ready_hook:result['ready_hook_evidence']=ready_hook(current)
            result['topology_before']=m.topology(c)
            idle=m.counters(c);time.sleep(5);before=m.counters(c)
            result['measurement_started']=True
            m.marker(c,run,'GO')
            while time.monotonic()<deadline:
                current=m.inspect(c,seen)
                if current and current['done']:break
                if process.poll() is not None:raise RuntimeError('Nine-actor workflow failed')
                time.sleep(.5)
            else:raise TimeoutError('Workflow deadline')
            after=m.counters(c);m.marker(c,run,'COUNTERS_COLLECTED')
            process.wait(timeout=240)
            if process.returncode:raise RuntimeError('Nine-actor run/cleanup failed')
        path=m.collect(c,run,out);record=json.loads((path/'scale-result.json').read_text());session=json.loads((path/'session.json').read_text())
        topology=m.topology(c)
        if not record.get('valid') or not record.get('cleanup_ok') or session.get('cleanup_errors') or not session.get('native_pool_labels_restored'):raise ValueError('Quality/cleanup gate failed')
        if result['topology_before']!=topology:raise ValueError('Proxy topology changed')
        if trace_v4:
            post=m.counters(c);time.sleep(5);post_end=m.counters(c)
            result.update(post_idle_before=post,post_idle_after=post_end,post_idle_private_nic=m.counter_delta(post,post_end))
        counters=m.counter_delta(before,after)
        result.update(status='ok',run_id=run,idle_before=idle,counter_before=before,counter_after=after,
            private_nic=counters,idle_private_nic=m.counter_delta(idle,before),topology_after=topology,
            private_nic_tx_bytes=sum(v['tx_bytes'] for v in counters.values()),private_nic_rx_bytes=sum(v['rx_bytes'] for v in counters.values()),
            workflow_ms=record['workflow']['elapsed_ms'],controller_wall_ms=record['controller_wall_ms'],checks=record['checks'])
        (path/'scale-measurement.json').write_text(json.dumps(result,indent=2)+'\n')
        return result
    except BaseException as exc:
        result.update(run_id=run,error_type=type(exc).__name__)
        if process and process.poll() is None:
            stop=stop_controller_script(pidfile,label,run)
            try:
                try:m.remote(c,'node0',stop)
                except (RuntimeError,OSError,TimeoutError):
                    fresh={k:v for k,v in c.items() if k!='_rpc'}
                    m.remote(fresh,'node0',stop)
                process.wait(timeout=240)
            except Exception:pass
        if run:
            try:m.collect(c,run,out)
            except Exception:pass
        (out/(label+'-failed.json')).write_text(json.dumps(result,indent=2)+'\n')
        raise
    finally:
        if mode=='llm':
            unlink=f"from pathlib import Path;p=Path('{secret}');p.unlink(missing_ok=True);assert not p.exists()"
            try:m.remote(c,'node0',unlink)
            except (RuntimeError,OSError,TimeoutError):m.remote({k:v for k,v in c.items() if k!='_rpc'},'node0',unlink)


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('action',choices=('prepare','run'))
    p.add_argument('--config',type=Path,required=True);p.add_argument('--outdir',type=Path,required=True)
    p.add_argument('--copies',type=int,choices=(1,10,100),default=100);p.add_argument('--strategy',choices=('staged','balanced_random','actor_cut','transport_aware'),default='staged')
    p.add_argument('--plan',type=Path);p.add_argument('--mode',choices=('scripted','llm'),default='scripted');p.add_argument('--key-file',type=Path)
    a=p.parse_args();c=m.cl.config(a.config)
    with Connections(c) as connections:
        c['_rpc']=connections
        result=prepare(c) if a.action=='prepare' else execute(c,a.outdir,a.copies,a.strategy,a.plan,a.mode,a.key_file)
    print(json.dumps(result,indent=2),flush=True)

if __name__=='__main__':main()
