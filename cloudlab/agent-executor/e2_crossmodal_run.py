"""One owned CPU sandbox, fixed Pillow wheel, local text/vision mock only."""
import argparse
import datetime as dt
import hashlib
import json
from pathlib import Path
import time

from ax_runtime import terminate_on_signal
from bounded_runtime import BoundedSession
from e2_run import Connection,location,save,timed


def main():
    p=argparse.ArgumentParser();p.add_argument('--context',required=True);p.add_argument('--outdir',type=Path,required=True)
    p.add_argument('--exclusive-pools',action='store_true');p.add_argument('--bundle',type=Path,required=True)
    p.add_argument('--bundle-sha256',required=True);p.add_argument('--expires-at',required=True);a=p.parse_args();a.layout='split'
    if dt.datetime.fromisoformat(a.expires_at)-dt.datetime.now(dt.timezone.utc)<dt.timedelta(hours=1):raise ValueError('Cleanup hour reserved')
    if hashlib.sha256(a.bundle.read_bytes()).hexdigest()!=a.bundle_sha256:raise ValueError('Pillow bundle SHA mismatch')
    a.outdir.mkdir(parents=True,exist_ok=False);output=a.outdir/'results.json'
    result={'status':'starting','started_at':dt.datetime.now(dt.timezone.utc).isoformat(),'paid_model_calls':0,'cpu_only':True}
    save(output,result)
    try:
        with terminate_on_signal(),BoundedSession(a,{f'node{i}':int(i==2) for i in range(1,6)},max_tasks=1,purpose='E2') as s:
            result['session_id']=s.id;task,create_ms=s.create_task('text-vision-mock');s.resume_owned(task)
            for name in ('e2_tool.py','e2_multimodal.py'):s.upload_text(task,name,Path(__file__).with_name(name).read_text(),durable=True)
            s.upload_bytes(task,a.bundle.read_bytes())
            installer="""from pathlib import Path
import hashlib,tarfile,subprocess,sys
p=Path('/workspace/e2-dependencies.tar.gz');assert hashlib.sha256(p.read_bytes()).hexdigest()==sys.argv[1]
target=Path('/workspace/e2-base');target.mkdir(exist_ok=True)
with tarfile.open(p) as t:t.extractall(target,filter='data')
files=list((target/'wheels').glob('*.whl'));assert len(files)==1 and files[0].name.startswith('pillow-12.0.0-')
subprocess.run([sys.executable,'-m','pip','install','--no-index','--no-deps','--no-cache-dir','--target',str(target/'deps'),str(files[0])],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
files[0].unlink();p.unlink()
"""
            s.ax('ssh',task,'--','python3','-c',installer,a.bundle_sha256,timeout=120)
            conn=Connection(s,task,'Vision')
            try:
                result['description']=conn.description;conn.call('dirty',nonce='synthetic-previous-text')
                result['before_clean']=conn.call('check')[0]
                result['controlled_cleanup'],result['cleanup_roundtrip_ms']=conn.call('cleanup')
                if not result['controlled_cleanup']['all_declared_checks_clean']:raise ValueError('Cross-modal cleanup failed')
            finally:conn.close()
            wrapper="import os,runpy;os.setgroups([]);os.setgid(1000);os.setuid(1000);runpy.run_path('/workspace/e2_multimodal.py',run_name='__main__')"
            raw,result['mock_process_roundtrip_ms']=timed(s.ax,'ssh',task,'--','python3','-u','-c',wrapper,timeout=30)
            result['mock']=json.loads(raw)
            if result['mock']['correct'] is not True or result['mock']['pillow']!='12.0.0':raise ValueError('Cross-modal fixed mock validation failed')
            conn=Connection(s,task,'Vision')
            try:result['next_request_residue_check']=conn.call('check')[0]
            finally:conn.close()
            if not result['next_request_residue_check']['all_declared_checks_clean']:raise ValueError('Cross-modal residue found')
            result['placement']=location(s,task);s.release(task);result['status']='completed'
        result['finished_at']=dt.datetime.now(dt.timezone.utc).isoformat();save(output,result)
    except BaseException as exc:
        result.update(status='failed',error_type=type(exc).__name__,finished_at=dt.datetime.now(dt.timezone.utc).isoformat());save(output,result);raise
    print(json.dumps({'event':'completed','correct':True,'paid_model_calls':0}),flush=True)


if __name__=='__main__':main()
