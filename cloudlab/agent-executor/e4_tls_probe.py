"""Isolated, classified PostgreSQL TLS compatibility probe; no performance cells."""
import argparse
import datetime as dt
import hashlib
import json
import shlex
from pathlib import Path

from ax_runtime import terminate_on_signal
from e2_run import save
from e4_database import Database
from e4_runtime import E4Session


def main():
    p=argparse.ArgumentParser();p.add_argument('--context',required=True);p.add_argument('--outdir',type=Path,required=True)
    p.add_argument('--exclusive-pools',action='store_true');p.add_argument('--bundle',type=Path,required=True)
    p.add_argument('--bundle-sha256',required=True);p.add_argument('--expires-at',required=True);a=p.parse_args();a.layout='split'
    if dt.datetime.fromisoformat(a.expires_at)-dt.datetime.now(dt.timezone.utc)<dt.timedelta(hours=1):raise ValueError('Cleanup hour reserved')
    if hashlib.sha256(a.bundle.read_bytes()).hexdigest()!=a.bundle_sha256:raise ValueError('Dependency SHA mismatch')
    a.outdir.mkdir(parents=True,exist_ok=False);out=a.outdir/'results.json';report={'status':'starting','kind':'tls-diagnostic','samples':[], 'paid_model_calls':0}
    save(out,report)
    try:
        with terminate_on_signal(),E4Session(a) as s:
            report['session_id']=s.id;s.start_templates();relay=s.relay()
            with Database(s) as db:
                report['database']=db.public
                s.kc('-n',db.namespace,'patch','service','db','--type=merge','-p',json.dumps({'spec':{'ports':[
                    {'name':'postgres','port':5433,'targetPort':5433},{'name':'tls-compatibility','port':443,'targetPort':5433}]}}))
                s.database_policy(db.host,relay,ports=(5433,443))
                # Verify native PostgreSQL TLS/auth independently of AX, using
                # a private pgpass file and the same CA/hostname. No relaxation.
                conn='host='+db.host+' hostaddr='+db.public['pod_ip']+' port=5433 dbname=e4_business user=e4_ro sslmode=verify-full sslnegotiation=direct sslrootcert=/run/e4-secret/ca.crt connect_timeout=8'
                shell='umask 077; cat > /tmp/e4-owned-pgpass; chmod 0600 /tmp/e4-owned-pgpass; PGPASSFILE=/tmp/e4-owned-pgpass psql '+shlex.quote(conn)+' -tA -c '+shlex.quote('SELECT current_user,inet_client_addr(),ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()')+' 2>&1; rm -f /tmp/e4-owned-pgpass'
                pgpass=db.host+':5433:e4_business:e4_ro:'+db.credentials['password']+'\n'
                native=s.kc('-n',db.namespace,'exec','-i','database','--','sh','-c',shell,data=pgpass,timeout=20)
                report['native_postgres_tls_probe']=native.replace(db.credentials['password'],'[REDACTED]')[:1500]
                task,_=s.create_role('tls-compatibility','node4',True);s.resume_owned(task)
                s.upload_text(task,'e4_tool.py',Path(__file__).with_name('e4_tool.py').read_text(),durable=True)
                s.upload_bytes(task,a.bundle.read_bytes())
                install="""from pathlib import Path
import sys,hashlib,tarfile,subprocess
p=Path('/workspace/e2-dependencies.tar.gz');assert hashlib.sha256(p.read_bytes()).hexdigest()==sys.argv[1]
root=Path('/workspace/e2-base');root.mkdir(exist_ok=True)
with tarfile.open(p) as t:t.extractall(root,filter='data')
files=[str(x) for x in (root/'wheels').glob('*.whl') if x.name.startswith(('psycopg-','psycopg_binary-','typing_extensions-'))]
assert len(files)==3
subprocess.run([sys.executable,'-m','pip','install','--no-index','--no-deps','--no-cache-dir','--target',str(root/'deps'),*files],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=90)
"""
                s.ax('ssh',task,'--','python3','-c',install,a.bundle_sha256,timeout=120)
                db.upload_credentials(task)
                script="""import os,sys,json,socket
from pathlib import Path
os.setgroups([]);os.setgid(1000);os.setuid(1000)
sys.path[:0]=['/workspace','/workspace/e2-base/deps']
import psycopg
from e4_tool import connection_diagnostic,configure_home
configure_home()
cfg=json.loads(Path('/workspace/e4-credentials.json').read_text())
result={'libpq':psycopg.pq.version(),'uid':os.getuid(),'home':os.environ['HOME'],'resolved_addresses':sorted({x[4][0] for x in socket.getaddrinfo(cfg['host'],cfg['port'],type=socket.SOCK_STREAM)}),'ports':[]}
for port in (5433,443):
 local={**cfg,'port':port}
 try:
  with psycopg.connect(**local) as c:
   row=c.execute('SELECT current_user,inet_client_addr()::text,(SELECT ssl FROM pg_catalog.pg_stat_ssl WHERE pid=pg_backend_pid()),version()').fetchone()
  observed={'connection_ok':True,'role':row[0],'db_seen_client_ip':row[1],'ssl':row[2],'server_version':row[3]}
 except Exception as e:observed={'connection_ok':False,'error_type':type(e).__name__,'diagnostic':connection_diagnostic(e,password=cfg['password'])}
 result['ports'].append({'port':port,**observed})
print(json.dumps(result))
"""
                report['connection']=json.loads(s.ax('ssh',task,'--','python3','-c',script,timeout=40))
                # Export only server error lines, after exact redaction of the only
                # client credential. Never retain full logs or initialization SQL.
                logs=s.kc('-n',db.namespace,'logs','database')
                safe=[line.replace(db.credentials['password'],'[REDACTED]') for line in logs.splitlines() if 'FATAL:' in line or 'ERROR:' in line or 'ssl' in line.lower()]
                report['database_error_lines']=safe[-8:]
                service=json.loads(s.kc('-n',db.namespace,'get','service','db','-o','json'))
                report['service']={'uid':service['metadata']['uid'],'type':service['spec']['type'],'clusterIP':service['spec']['clusterIP'],
                                   'ports':service['spec']['ports'],'externalIPs':service['spec'].get('externalIPs',[])}
                s.release(task)
            report['database_private_files_removed']=not db.private.exists()
        report['status']='completed';save(out,report)
    except BaseException as exc:report.update(status='failed',error_type=type(exc).__name__);save(out,report);raise
    print(json.dumps({'event':'diagnostic-completed','connection':report.get('connection')}),flush=True)


if __name__=='__main__':main()
