"""Local controller for one bounded native-placement measurement.

All remote writes are under this project's owned prefix. Private-NIC counters
are read-only, bracket the workflow before cleanup, and include background/AX
control traffic. No tc, address, route or public-interface mutations exist here.
"""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import hashlib
import gzip
import io
import json
import os
from pathlib import Path
import re
import shlex
import signal
import selectors
import subprocess
import sys
import tarfile
import time
import threading
import uuid

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/'scripts'))
import cluster as cl

REMOTE='/var/lib/cloudlab-colocation'
CODE=REMOTE+'/task8-code'
RESULTS=REMOTE+'/task8-results'

# The only peer is this local controller over authenticated SSH. This is not a
# listening service, and no request, stdin data, or exception text is logged.
RPC_SERVER='''import sys,json,base64,io
wire_in,wire_out=sys.stdin,sys.stdout
for line in wire_in:
 try:
  req=json.loads(line);captured=io.StringIO()
  sys.stdin=io.TextIOWrapper(io.BytesIO(base64.b64decode(req['data'])))
  sys.stdout=captured
  exec(compile(req['code'],'<owned-controller>','exec'),{'__name__':'__main__'})
  result={'ok':True,'data':base64.b64encode(captured.getvalue().encode()).decode()}
 except BaseException as exc:result={'ok':False,'error_type':type(exc).__name__}
 finally:sys.stdin,sys.stdout=wire_in,wire_out
 wire_out.write(json.dumps(result)+'\\n');wire_out.flush()
'''


class Connections:
    """Three bounded SSH processes; avoid handshakes inside counter windows."""
    def __init__(self,c):self.c=c;self.processes={};self.locks={}
    def __enter__(self):
        try:
            for node in cl.NODES:
                p=subprocess.Popen(ssh_args(self.c,node)+['sudo -n python3 -u -c '+shlex.quote(RPC_SERVER)],
                                   stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
                self.processes[node]=p;self.locks[node]=threading.Lock()
                assert self.call(node,"print('ready')").strip()==b'ready'
            return self
        except BaseException:self.__exit__(None,None,None);raise
    def call(self,node,code,data=None,timeout=45):
        p=self.processes[node]
        with self.locks[node]:
            if p.poll() is not None:raise RuntimeError('Owned SSH control connection closed')
            p.stdin.write((json.dumps({'code':code,'data':base64.b64encode(data or b'').decode()})+'\n').encode());p.stdin.flush()
            with selectors.DefaultSelector() as sel:
                sel.register(p.stdout,selectors.EVENT_READ)
                if not sel.select(timeout):raise TimeoutError('Owned SSH control response timeout')
                response=p.stdout.readline()
            if not response:raise RuntimeError('Owned SSH control response missing')
            result=json.loads(response)
            if not result['ok']:raise RuntimeError('Remote control failed on '+node+': '+result['error_type'])
            return base64.b64decode(result['data'])
    def __exit__(self,*_):
        for p in self.processes.values():
            if p.stdin:p.stdin.close()
        for p in self.processes.values():
            try:p.wait(timeout=5)
            except subprocess.TimeoutExpired:p.terminate();p.wait(timeout=5)


def ssh_args(c,node):
    i=cl.NODES.index(node)
    return ['ssh','-F',c['SSH_CONFIG'],'-i',c['SSH_KEY'],'-p',c.get(f'NODE{i}_PORT','22'),
            '-o','BatchMode=yes','-o','IdentitiesOnly=yes','-o','StrictHostKeyChecking=yes',
            '-o','UserKnownHostsFile='+c['SSH_KNOWN_HOSTS'],'-o','ControlMaster=no','-o','ControlPath=none',
            '-o','ConnectTimeout=15','-o','ServerAliveInterval=15','-o','ServerAliveCountMax=3',c[f'NODE{i}_SSH']]


def remote(c,node,code,data=None,timeout=45):
    if c.get('_rpc'):return c['_rpc'].call(node,code,data,timeout)
    p=subprocess.run(ssh_args(c,node)+['sudo -n python3 -c '+shlex.quote(code)],
                     input=data,stdin=subprocess.DEVNULL if data is None else None,
                     capture_output=True,timeout=timeout)
    if p.returncode:
        raise RuntimeError('Remote control failed rc='+str(p.returncode)+' on '+node)
    return p.stdout


def prepare(c,binary):
    raw=binary.read_bytes();digest=hashlib.sha256(raw).hexdigest()
    existing=remote(c,'node1',f"from pathlib import Path;import hashlib;p=Path('{REMOTE}/task8-helper/placement-helper');print(hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else '')").decode().strip()
    script=f'''from pathlib import Path
import sys,tempfile,os,hashlib,gzip
assert Path('{REMOTE}/owner').read_text().strip()=='colocation-cloudlab-v1'
p=Path('{REMOTE}/task8-helper');p.mkdir(mode=0o700,exist_ok=True)
data=gzip.decompress(sys.stdin.buffer.read());assert hashlib.sha256(data).hexdigest()=='{digest}'
with tempfile.NamedTemporaryFile(dir=p,delete=False) as f:f.write(data);tmp=f.name
os.chmod(tmp,0o555);os.replace(tmp,p/'placement-helper')
print(hashlib.sha256((p/'placement-helper').read_bytes()).hexdigest())
'''
    if existing!=digest:
        assert remote(c,'node1',script,gzip.compress(raw),timeout=180).decode().strip()==digest
    files=['ax_runtime.py','placement.py','relay.py','task7_data.py','task7_tools.py','task7_agent.py',
           'task7_run.py','task8_native.py','task8_plan.py','fixtures/task7-golden.json']
    buffer=io.BytesIO()
    with tarfile.open(fileobj=buffer,mode='w:gz') as tar:
        for name in files:tar.add(HERE/name,arcname=name)
    remote(c,'node0',f'''from pathlib import Path
import sys,tarfile
assert Path('{REMOTE}/owner').read_text().strip()=='colocation-cloudlab-v1'
p=Path('{CODE}');p.mkdir(mode=0o700,exist_ok=True)
Path('{REMOTE}/task8-control').mkdir(mode=0o700,exist_ok=True)
with tarfile.open(fileobj=sys.stdin.buffer,mode='r|gz') as tar:tar.extractall(p,filter='data')
''',buffer.getvalue())
    return {'helper_binary_sha256':digest,'sources':{name:hashlib.sha256((HERE/name).read_bytes()).hexdigest() for name in files}}


def counters(c):
    def read(node):
        peer='node2' if node=='node1' else 'node1'
        script=f'''from pathlib import Path
import subprocess,json,time
route=json.loads(subprocess.check_output(['ip','-j','route','get','{c['NODE'+str(cl.NODES.index(peer))+'_IP']}']))[0]
public={{x['dev'] for x in json.loads(subprocess.check_output(['ip','-j','route','show','default']))}}
dev=route['dev'];assert dev not in public
p=Path('/sys/class/net')/dev/'statistics'
cpu=list(map(int,Path('/proc/stat').read_text().splitlines()[0].split()[1:9]))
mem={{line.split(':')[0]:int(line.split()[1])*1024 for line in Path('/proc/meminfo').read_text().splitlines() if line.startswith(('MemAvailable:','MemTotal:'))}}
print(json.dumps({{'node':'{node}','interface':dev,'wall_time_ns':time.time_ns(),'monotonic_ns':time.monotonic_ns(),'cpu_ticks':cpu,'memory_bytes':mem,**{{n:int((p/n).read_text()) for n in ('tx_bytes','rx_bytes','tx_packets','rx_packets')}}}}))
'''
        return json.loads(remote(c,node,script))
    with ThreadPoolExecutor(max_workers=len(cl.NODES)-1) as pool:
        values=list(pool.map(read,cl.NODES[1:]))
    return {v['node']:v for v in values}


def counter_delta(before,after):
    out={}
    if set(before) != set(after) or not before:
        raise ValueError('Counter node membership changed')
    for node in before:
        if before[node]['interface']!=after[node]['interface']:
            raise ValueError('Counter interface changed')
        values={k:after[node][k]-before[node][k] for k in ('tx_bytes','rx_bytes','tx_packets','rx_packets')}
        if any(v<0 for v in values.values()):raise ValueError('Private NIC counter reset')
        values['elapsed_seconds']=(after[node]['monotonic_ns']-before[node]['monotonic_ns'])/1e9
        if values['elapsed_seconds']<=0:raise ValueError('Counter timing invalid')
        if 'cpu_ticks' in before[node] and 'cpu_ticks' in after[node]:
            ticks=[a-b for a,b in zip(after[node]['cpu_ticks'],before[node]['cpu_ticks'])]
            if len(ticks)!=8 or any(t<0 for t in ticks) or sum(ticks)<=0:raise ValueError('Invalid node CPU counter')
            values['node_cpu_busy_percent']=100*(sum(ticks)-ticks[3]-ticks[4])/sum(ticks)
        out[node]=values
    return out


def inspect(c,seen):
    return json.loads(remote(c,'node0',f'''from pathlib import Path
import json
root=Path('{RESULTS}');seen=set({json.dumps(list(seen))})
new=[p for p in root.glob('coloc-*') if p.name not in seen]
assert len(new)<=1,'Another controller created a run concurrently'
if not new:print('null')
else:
 p=new[0];ready=p/'MEASUREMENT_READY'
 print(json.dumps({{'run_id':p.name,'ready':ready.exists(),'done':(p/'MEASUREMENT_DONE').exists(),'metadata':json.loads(ready.read_text()) if ready.exists() else None}}))
'''))


def marker(c,run,name):
    if not re.fullmatch(r'coloc-[0-9a-f]{12}',run) or name not in ('GO','COUNTERS_COLLECTED'):
        raise ValueError('Invalid owned marker')
    remote(c,'node0',f"from pathlib import Path;p=Path('{RESULTS}/{run}');assert p.is_dir();(p/'{name}').write_text('ack\\n')")


def topology(c):
    return json.loads(remote(c,'node0',"""import subprocess,json
kc=['kubectl','--kubeconfig=/etc/kubernetes/admin.conf']
pods=json.loads(subprocess.check_output(kc+['get','pods','-n','ate-system','-o','json']))['items']
print(json.dumps({p['metadata']['name']:{'uid':p['metadata']['uid'],'node':p['spec'].get('nodeName'),'ip':p['status'].get('podIP')} for p in pods if p['metadata']['labels'].get('app') in ('atenet-egress','atenet-router')}))
"""))


def collect(c,run,out):
    if not re.fullmatch(r'coloc-[0-9a-f]{12}',run):raise ValueError('Invalid run ID')
    p=subprocess.run(ssh_args(c,'node0')+['sudo -n tar -czf - -C '+shlex.quote(RESULTS)+' '+shlex.quote(run)],
                     stdin=subprocess.DEVNULL,capture_output=True,timeout=45)
    if p.returncode:raise RuntimeError('Artifact collection failed')
    with tarfile.open(fileobj=io.BytesIO(p.stdout),mode='r:gz') as tar:tar.extractall(out,filter='data')
    return out/run


def measure(c,plan_path,variant,context_bytes,mode,out,key_file=None,label=None):
    if variant not in ('baseline','recommended') or context_bytes not in (0,32768,131072):
        raise ValueError('Unsupported experiment condition')
    if mode not in ('scripted','llm') or (mode=='llm' and context_bytes):
        raise ValueError('Synthetic context is scripted-only')
    expires=dt.datetime.fromisoformat(c['EXPIRES_AT'])
    if (expires-dt.datetime.now(dt.timezone.utc)).total_seconds()<3600:
        raise RuntimeError('Less than one hour remains on the lease')
    plan_raw=plan_path.read_bytes();plan=json.loads(plan_raw)
    for name in ('baseline','recommended'):
        roles=plan[name]['placement']
        if set(roles)!=set(('coordinator','sql','analysis','report')) or sorted(roles.values())!=['node1','node1','node2','node2']:
            raise ValueError('Plan does not preserve two slots per node')
    plan_sha=hashlib.sha256(plan_raw).hexdigest();plan_remote=CODE+'/plan-'+plan_sha[:12]+'.json'
    remote(c,'node0',f"from pathlib import Path;import sys;Path('{plan_remote}').write_bytes(sys.stdin.buffer.read())",plan_raw)
    local_id='measure-'+uuid.uuid4().hex[:12];out.mkdir(parents=True,exist_ok=True)
    log_path=out/(local_id+'.log');pidfile=REMOTE+'/task8-control/'+local_id+'.pid'
    secret_path=REMOTE+'/credentials/'+local_id+'.key'
    args=['python3','-u',CODE+'/task7_run.py','--mode',mode,'--api-base-url','https://api.wokey.ai/v1',
          '--model','deepseek-v4.1-flash','--context','kubernetes-admin@kubernetes','--exclusive-pools',
          '--layout','split','--cases','region','product','day','--placement-plan',plan_remote,'--plan-variant',variant,
          '--sql-context-bytes',str(context_bytes),'--measurement-barrier','--experiment-label',local_id,'--outdir',RESULTS]
    if mode=='llm':args+=['--key-file',secret_path]
    seen=json.loads(remote(c,'node0',f"from pathlib import Path;import json;print(json.dumps([p.name for p in Path('{RESULTS}').glob('coloc-*')]))"))
    command='timeout --signal=TERM --kill-after=120s 900s '+shlex.join(args)
    script='trap '+shlex.quote('rm -f '+shlex.quote(pidfile)+' '+shlex.quote(secret_path))+' EXIT\n'+command+' &\nchild=$!\nprintf "%s" "$child" > '+shlex.quote(pidfile)+'\nwait "$child"'
    process=None;run=None;result={'local_id':local_id,'variant':variant,'mode':mode,'sql_context_bytes':context_bytes,
                                'label':label,'plan_sha256':plan_sha,'status':'failed'}
    deadline=time.monotonic()+600
    try:
        if mode=='llm':
            if not key_file or not key_file.is_file() or key_file.stat().st_mode&0o077:
                raise ValueError('Use an owner-readable-only model key file')
            secret=key_file.read_bytes().strip()
            if not secret:raise ValueError('Empty model key')
            remote(c,'node0',f'''from pathlib import Path
import os,sys
p=Path('{REMOTE}/credentials');p.mkdir(mode=0o700,exist_ok=True);p.chmod(0o700)
fd=os.open('{secret_path}',os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
with os.fdopen(fd,'wb') as f:f.write(sys.stdin.buffer.read())
''',secret)
            del secret
        with log_path.open('w') as log:
            process=subprocess.Popen(ssh_args(c,'node0')+['sudo -n bash -c '+shlex.quote(script)],
                                     stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT)
            while time.monotonic()<deadline:
                current=inspect(c,seen)
                if current:run=current['run_id']
                if current and current['ready']:break
                if process.poll() is not None:raise RuntimeError('Remote run failed before ready barrier')
                time.sleep(1)
            else:raise TimeoutError('Ready barrier timed out')
            result['topology_before']=topology(c)
            idle_before=counters(c);time.sleep(5);before=counters(c)
            marker(c,run,'GO')
            while time.monotonic()<deadline:
                current=inspect(c,seen)
                if current and current['done']:break
                if process.poll() is not None:raise RuntimeError('Remote run failed during measurement')
                time.sleep(.5)
            else:raise TimeoutError('Measurement deadline expired')
            after=counters(c)
            marker(c,run,'COUNTERS_COLLECTED')
            result.update(idle_before=idle_before,counter_before=before,counter_after=after,
                          private_nic=counter_delta(before,after),idle_private_nic=counter_delta(idle_before,before))
            process.wait(timeout=180)
            if process.returncode:raise RuntimeError('Remote run or cleanup failed')
        result['topology_after']=topology(c)
        if result['topology_before']!=result['topology_after']:raise ValueError('Proxy topology changed')
        path=collect(c,run,out);record=json.loads((path/'task7-result.json').read_text())
        audit=json.loads((path/'session.json').read_text())
        if not record.get('valid') or not record.get('cleanup_ok') or not audit.get('native_pool_labels_restored'):
            raise ValueError('Run failed correctness/cleanup quality checks')
        if record.get('sql_context_bytes')!=context_bytes or record['placement_policy']['roles']!=plan[variant]['placement']:
            raise ValueError('Experiment condition mismatch')
        result.update(status='ok',run_id=run,private_nic_tx_bytes=sum(v['tx_bytes'] for v in result['private_nic'].values()),
                      private_nic_rx_bytes=sum(v['rx_bytes'] for v in result['private_nic'].values()),
                      case_mean_ms=sum(x['elapsed_ms'] for x in record['workflow']['cases'])/3,
                      controller_wall_ms=record['controller_wall_ms'])
        (path/'measurement.json').write_text(json.dumps(result,indent=2)+'\n')
        return result
    except BaseException as exc:
        result['error_type']=type(exc).__name__;result['run_id']=run
        if process and process.poll() is None:
            # Signal only our unique labelled controller; let its context manager clean resources.
            stop=f'''from pathlib import Path
import os,signal
p=Path('{pidfile}')
if p.exists():
 pid=int(p.read_text());cmd=Path('/proc')/str(pid)/'cmdline'
 if cmd.exists() and b'{local_id}' in cmd.read_bytes():os.kill(pid,signal.SIGTERM)
'''
            try:remote(c,'node0',stop);process.wait(timeout=180)
            except Exception:pass
        if run:
            try:collect(c,run,out)
            except Exception:pass
        (out/(local_id+'-failed.json')).write_text(json.dumps(result,indent=2)+'\n')
        raise
    finally:
        if mode=='llm':
            remote(c,'node0',f"from pathlib import Path;p=Path('{secret_path}');p.unlink(missing_ok=True);assert not p.exists()")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=('prepare','run'))
    p.add_argument('--config',type=Path,required=True)
    p.add_argument('--binary',type=Path)
    p.add_argument('--plan',type=Path)
    p.add_argument('--variant',choices=('baseline','recommended'),default='baseline')
    p.add_argument('--context-bytes',type=int,choices=(0,32768,131072),default=0)
    p.add_argument('--mode',choices=('scripted','llm'),default='scripted')
    p.add_argument('--key-file',type=Path)
    p.add_argument('--outdir',type=Path,default=HERE.parent/'results/task8-20261208')
    a=p.parse_args();c=cl.config(a.config)
    if a.action=='prepare':result=prepare(c,a.binary)
    else:
        with Connections(c) as connections:
            c['_rpc']=connections
            result=measure(c,a.plan,a.variant,a.context_bytes,a.mode,a.outdir,a.key_file)
    print(json.dumps(result,indent=2),flush=True)


if __name__=='__main__':main()
