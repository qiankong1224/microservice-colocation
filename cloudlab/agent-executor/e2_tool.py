"""Bounded local tool and harmless residue fixture for E2 AX sandboxes.

Not an arbitrary Python executor. Only declared synthetic SQLite/Data work and
fixed marker operations are accepted. Clean checks cover this controlled scope,
not arbitrary user writes or a new tenant/security domain.
"""
import argparse
import csv
import contextlib
import importlib
import importlib.metadata
import io
import json
import os
from pathlib import Path
import platform
import re
import resource
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
import types
import zipfile


class Tool:
    def __init__(self,root,environment,temporary=None):
        if environment not in ('Light','Data','Vision'):raise ValueError('Unknown environment')
        self.root=Path(root);self.root.mkdir(parents=True,exist_ok=True)
        self.temporary=Path(temporary or '/tmp/e2-controlled');self.environment=environment
        self.user=self.root/'user';self.cache=self.root/'package-cache'
        self.packages=self.root/'user-packages';self.database=self.root/'trusted-fixture.sqlite'
        self.nonce=None;self.python_marker=None;self.child=None;self.connection=None;self.network=None;self.listener=None
        deps=self.root.parent/'e2-base/deps'
        if deps.is_dir():sys.path.insert(0,str(deps))
        if not self.database.exists():
            with contextlib.closing(sqlite3.connect(self.database)) as db, db:
                db.execute('CREATE TABLE sales(id INTEGER PRIMARY KEY,bucket INTEGER,revenue INTEGER)')
                db.executemany('INSERT INTO sales VALUES(?,?,?)',[(i,i%4,(i*37)%10000) for i in range(2000)])
            self.database.chmod(0o400)

    def describe(self):
        packages={}
        for name in ('numpy','pandas','psycopg','psycopg-binary','pillow'):
            try:packages[name]=importlib.metadata.version(name)
            except importlib.metadata.PackageNotFoundError:pass
        return {'environment':self.environment,'python_version':platform.python_version(),'platform':platform.platform(),
                'packages':packages,'pid':os.getpid(),'uid':os.getuid(),'gid':os.getgid(),'base_image':'pinned by controller',
                'resources':self.resources(),
                'scope':'Trusted fixed tools; no arbitrary-code or cross-domain reuse guarantee'}

    def resources(self):
        out={'peak_rss_bytes':resource.getrusage(resource.RUSAGE_SELF).ru_maxrss*1024,
             'process_cpu_ms':time.process_time()*1000}
        for name in ('memory.current','memory.max','cpu.max','cpu.stat'):
            path=Path('/sys/fs/cgroup')/name
            if path.is_file():out[name]=path.read_text().strip()
        return out

    def work(self):
        started=time.monotonic();cpu=time.process_time();before=self.resources()
        imported=time.monotonic()
        if self.environment=='Data':
            import numpy as np
            import pandas as pd
            import psycopg
            versions={'numpy':np.__version__,'pandas':pd.__version__,'psycopg':psycopg.__version__,'libpq':psycopg.pq.version()}
        else:versions={}
        import_ms=(time.monotonic()-imported)*1000
        with contextlib.closing(sqlite3.connect(self.database.resolve().as_uri()+'?mode=ro',uri=True)) as db:
            db.execute('PRAGMA query_only=ON')
            rows=db.execute('SELECT bucket,revenue FROM sales ORDER BY id').fetchall()
            try:db.execute('INSERT INTO sales VALUES(2001,0,0)')
            except sqlite3.OperationalError:read_only=True
            else:raise RuntimeError('SQLite read-only enforcement failed')
        if self.environment=='Data':
            frame=pd.DataFrame(rows,columns=['bucket','revenue'])
            totals={str(k):int(v) for k,v in frame.groupby('bucket')['revenue'].sum().items()}
            mean=float(np.mean(frame['revenue'].to_numpy()))
        else:
            totals={str(i):0 for i in range(4)}
            for k,v in rows:totals[str(k)]+=v
            mean=sum(v for _,v in rows)/len(rows)
        return {'row_count':len(rows),'totals':totals,'mean_revenue':mean,'versions':versions,'read_only_enforced':read_only,
                'import_ms':import_ms,'tool_ms':(time.monotonic()-started)*1000,
                'process_cpu_ms':(time.process_time()-cpu)*1000,'peak_rss_bytes':resource.getrusage(resource.RUSAGE_SELF).ru_maxrss*1024,
                'resources_before':before,'resources_after':self.resources()}

    def dirty(self,nonce):
        if not isinstance(nonce,str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}',nonce):raise ValueError('Bounded synthetic nonce required')
        if self.nonce is not None:raise ValueError('Clean the previous fixture first')
        self.nonce=nonce
        for p in (self.user,self.temporary,self.cache,self.packages):p.mkdir(parents=True,exist_ok=True)
        for p in (self.user/'previous.txt',self.temporary/'previous.txt',self.cache/'previous.txt',self.user/'previous.log'):
            p.write_text(nonce)
        (self.user/'mock-credential.json').write_text(json.dumps({'subject':nonce,'token':'SYNTHETIC-ONLY-'+nonce}))
        self.python_marker=nonce;module=types.ModuleType('e2_previous_module');module.marker=nonce;sys.modules[module.__name__]=module
        self.child=subprocess.Popen([sys.executable,'-c','import time;time.sleep(600)',nonce],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        self.connection=sqlite3.connect(self.user/'previous.sqlite')
        self.connection.execute('CREATE TEMP TABLE previous(value TEXT)');self.connection.execute('INSERT INTO previous VALUES(?)',(nonce,))
        self.listener=socket.socket();self.listener.bind(('127.0.0.1',0));self.listener.listen(1)
        self.network=socket.create_connection(self.listener.getsockname());accepted,_=self.listener.accept();accepted.close()
        wheel=self.user/'e2_markerpkg-0.0.1-py3-none-any.whl'
        entries={'e2_markerpkg/__init__.py':'MARKER='+repr(nonce)+'\n',
                 'e2_markerpkg-0.0.1.dist-info/METADATA':'Metadata-Version: 2.1\nName: e2-markerpkg\nVersion: 0.0.1\n',
                 'e2_markerpkg-0.0.1.dist-info/WHEEL':'Wheel-Version: 1.0\nGenerator: controlled-e2\nRoot-Is-Purelib: true\nTag: py3-none-any\n'}
        records=io.StringIO();writer=csv.writer(records)
        for name in entries:writer.writerow([name,'',''])
        writer.writerow(['e2_markerpkg-0.0.1.dist-info/RECORD','','']);entries['e2_markerpkg-0.0.1.dist-info/RECORD']=records.getvalue()
        with zipfile.ZipFile(wheel,'w') as z:
            for name,content in entries.items():z.writestr(name,content)
        p=subprocess.run([sys.executable,'-m','pip','install','--no-index','--no-deps','--no-cache-dir','--target',str(self.packages),str(wheel)],capture_output=True,text=True,timeout=60)
        if p.returncode:raise RuntimeError('Controlled marker package installation failed')
        sys.path.insert(0,str(self.packages));importlib.invalidate_caches();importlib.import_module('e2_markerpkg')
        return {'child_pid':self.child.pid,'socket_address':self.listener.getsockname(),'marker_categories':10,'synthetic_only':True}

    def check(self):
        # Boolean findings only; previous task values/credentials are not output.
        findings={
            'workdir':(self.user/'previous.txt').exists(),
            'temporary_files':(self.temporary/'previous.txt').exists(),
            'python_state':self.python_marker is not None or 'e2_previous_module' in sys.modules,
            'background_processes':self.child is not None and self.child.poll() is None,
            'user_packages':any(self.packages.glob('*')) if self.packages.exists() else False,
            'package_cache':any(self.cache.glob('*')) if self.cache.exists() else False,
            'mock_credentials':(self.user/'mock-credential.json').exists(),
            'database_state':self.connection is not None or (self.user/'previous.sqlite').exists(),
            'network_connections':self.network is not None and self.network.fileno()>=0,
            'task_logs':(self.user/'previous.log').exists()}
        return {'previous_marker_visible':findings,'all_declared_checks_clean':not any(findings.values()),'scope':'Declared controlled marker locations/state only'}

    def cleanup(self):
        started=time.monotonic()
        if self.child is not None and self.child.poll() is None:
            self.child.terminate()
            try:self.child.wait(timeout=5)
            except subprocess.TimeoutExpired:self.child.kill();self.child.wait()
        if self.connection is not None:self.connection.rollback();self.connection.close()
        for s in (self.network,self.listener):
            if s is not None:s.close()
        self.child=self.connection=self.network=self.listener=None;self.python_marker=None
        for name in ('e2_previous_module','e2_markerpkg'):sys.modules.pop(name,None)
        while str(self.packages) in sys.path:sys.path.remove(str(self.packages))
        for p in (self.user,self.temporary,self.cache,self.packages):
            if p.exists():shutil.rmtree(p)
        (self.root/'current-request.json').unlink(missing_ok=True)
        self.nonce=None;importlib.invalidate_caches()
        return {'cleanup_ms':(time.monotonic()-started)*1000,**self.check()}

    def rebind(self,subject):
        if not isinstance(subject,str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}',subject):raise ValueError('Synthetic subject required')
        path=self.root/'current-request.json'
        with path.open('w') as f:json.dump({'subject':subject,'token':'SYNTHETIC-ONLY-'+subject},f)
        path.chmod(0o600)
        if json.loads(path.read_text())['subject']!=subject:raise ValueError('Mock credential rebind failed')
        return {'subject':subject,'mock_credential_file_verified':True,'network_policy':'unchanged AX Task policy',
                'scope':'Synthetic application identity only; not AX/mTLS identity or network-policy rebinding'}


def main():
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,default=Path('/workspace/e2'));p.add_argument('--environment',choices=('Light','Data','Vision'),required=True);a=p.parse_args()
    tool=Tool(a.root,a.environment)
    print('E2_READY '+json.dumps(tool.describe()),flush=True)
    try:
        for line in sys.stdin:
            try:
                if len(line)>8192:raise ValueError('Request too large')
                request=json.loads(line)
                if not isinstance(request,dict) or set(request)-{'op','nonce'}:raise ValueError('Unknown fields')
                op=request['op']
                if op=='work':result=tool.work()
                elif op=='dirty':result=tool.dirty(request['nonce'])
                elif op=='check':result=tool.check()
                elif op=='cleanup':result=tool.cleanup()
                elif op=='describe':result=tool.describe()
                elif op=='rebind':result=tool.rebind(request['nonce'])
                elif op=='exit':break
                else:raise ValueError('Unsupported controlled operation')
                print(json.dumps({'ok':True,'op':op,'result':result}),flush=True)
            except Exception as exc:print(json.dumps({'ok':False,'error_type':type(exc).__name__}),flush=True)
    finally:tool.cleanup()


if __name__=='__main__':main()
