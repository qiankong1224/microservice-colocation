"""Private, owned PostgreSQL business instance; no AX infrastructure DB edits."""
import base64
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess

from e4_data import seed_sql


class Database:
    def __init__(self,session):
        self.s=session;self.namespace=session.id+'-db';self.uid=None;self.created=False
        self.private=Path('/var/lib/cloudlab-colocation')/(session.id+'-db-private')
        self.host='db.'+self.namespace+'.svc.cluster.local';self.image=None;self.private_created=False

    def __enter__(self):
        try:
            self.private.mkdir(mode=0o700,exist_ok=False)
            self.private_created=True
            self.s.audit.update(business_database_namespace=self.namespace,business_database_private_dir=str(self.private));self.s.save()
            # Reuse the already installed official PostgreSQL image by digest.
            pods=json.loads(self.s.kc('-n','ax-system','get','pods','-o','json'))['items']
            candidates=[p for p in pods if p['metadata']['labels'].get('app.kubernetes.io/name')=='ax-postgres']
            if len(candidates)!=1:raise ValueError('Expected separate AX postgres image reference')
            images=[c['imageID'].removeprefix('docker-pullable://') for c in candidates[0]['status']['containerStatuses'] if 'postgres' in c['imageID']]
            if len(images)!=1 or '@sha256:' not in images[0]:raise ValueError('Pinned PostgreSQL image ID required')
            self.image=images[0]
            account=self.s.kc('-n','ax-system','exec',candidates[0]['metadata']['name'],'--','id','postgres')
            if 'uid=70(' not in account or 'gid=70(' not in account:raise ValueError('Postgres image account differs; validate secret ownership before deployment')
            for args in (
                ['openssl','req','-x509','-newkey','rsa:3072','-nodes','-keyout',str(self.private/'ca.key'),'-out',str(self.private/'ca.crt'),'-days','2','-subj','/CN=colocation-e4-owned-ca'],
                ['openssl','req','-new','-newkey','rsa:3072','-nodes','-keyout',str(self.private/'server.key'),'-out',str(self.private/'server.csr'),'-subj','/CN='+self.host]):
                subprocess.run(args,check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=30)
            (self.private/'extensions').write_text('subjectAltName=DNS:'+self.host+'\nextendedKeyUsage=serverAuth\nbasicConstraints=CA:FALSE\n')
            subprocess.run(['openssl','x509','-req','-in',str(self.private/'server.csr'),'-CA',str(self.private/'ca.crt'),'-CAkey',str(self.private/'ca.key'),'-CAcreateserial','-out',str(self.private/'server.crt'),'-days','2','-extfile',str(self.private/'extensions')],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=30)
            for path in self.private.iterdir():path.chmod(0o600)
            admin=secrets.token_urlsafe(32);reader=secrets.token_urlsafe(32)
            initialization=seed_sql()+f"""
CREATE ROLE e4_ro LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOINHERIT PASSWORD '{reader}';
REVOKE ALL ON DATABASE e4_business FROM PUBLIC;
GRANT CONNECT ON DATABASE e4_business TO e4_ro;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA sales TO e4_ro;
GRANT SELECT ON ALL TABLES IN SCHEMA sales TO e4_ro;
ALTER ROLE e4_ro IN DATABASE e4_business SET default_transaction_read_only=on;
ALTER ROLE e4_ro IN DATABASE e4_business SET statement_timeout='2s';
ALTER ROLE e4_ro IN DATABASE e4_business SET idle_in_transaction_session_timeout='5s';
"""
            self.created=True
            self.s.apply({'apiVersion':'v1','kind':'Namespace','metadata':{'name':self.namespace,'labels':{'cloudlab-owner':'colocation','cloudlab-run':self.s.id}}},create=True)
            self.uid=json.loads(self.s.kc('get','namespace',self.namespace,'-o','json'))['metadata']['uid']
            data={'admin-password':admin.encode(),'reader-password':reader.encode(),'init.sql':initialization.encode(),
                  'server.key':(self.private/'server.key').read_bytes(),'server.crt':(self.private/'server.crt').read_bytes(),
                  'ca.crt':(self.private/'ca.crt').read_bytes()}
            self.s.apply({'apiVersion':'v1','kind':'Secret','metadata':{'name':'database-private','namespace':self.namespace},
                          'type':'Opaque','data':{k:base64.b64encode(v).decode() for k,v in data.items()}})
            self.s.apply({'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':'postgres-config','namespace':self.namespace},
                'data':{'pg_hba.conf':'local all all trust\nhostssl e4_business e4_ro 10.244.0.0/16 scram-sha-256\n'}})
            self.s.apply({'apiVersion':'networking.k8s.io/v1','kind':'NetworkPolicy','metadata':{'name':'only-authorized-egress','namespace':self.namespace},
                'spec':{'podSelector':{'matchLabels':{'app':'e4-business-db'}},'policyTypes':['Ingress'],'ingress':[{
                    'from':[{'namespaceSelector':{'matchLabels':{'kubernetes.io/metadata.name':'ate-system'}},'podSelector':{'matchLabels':{'app':'atenet-egress'}}}],
                    'ports':[{'protocol':'TCP','port':5433}]}]}})
            spec={'nodeSelector':{'cloudlab-node':'node1'},'securityContext':{'runAsUser':70,'runAsGroup':70,'fsGroup':70},
                'containers':[{'name':'postgres','image':self.image,'imagePullPolicy':'IfNotPresent',
                    'args':['postgres','-c','port=5433','-c','ssl=on','-c','ssl_cert_file=/run/e4-secret/server.crt',
                            '-c','ssl_key_file=/run/e4-secret/server.key','-c','hba_file=/etc/e4-postgres/pg_hba.conf',
                            '-c','log_statement=none','-c','log_min_error_statement=panic','-c','shared_buffers=128MB','-c','max_connections=20'],
                    'env':[{'name':'POSTGRES_USER','value':'e4_admin'},{'name':'POSTGRES_DB','value':'e4_business'},
                           {'name':'POSTGRES_PASSWORD_FILE','value':'/run/e4-secret/admin-password'},{'name':'PGDATA','value':'/var/lib/postgresql/data/pgdata'},
                           {'name':'POSTGRES_INITDB_ARGS','value':'--auth-host=scram-sha-256 --auth-local=trust'}],
                    'resources':{'requests':{'cpu':'500m','memory':'256Mi'},'limits':{'cpu':'2','memory':'1Gi'}},
                    'securityContext':{'allowPrivilegeEscalation':False},
                    'readinessProbe':{'exec':{'command':['pg_isready','-U','e4_admin','-d','e4_business','-p','5433']},'initialDelaySeconds':3,'periodSeconds':2},
                    'volumeMounts':[{'name':'data','mountPath':'/var/lib/postgresql/data'},
                        {'name':'private','mountPath':'/run/e4-secret','readOnly':True},
                        {'name':'private','mountPath':'/docker-entrypoint-initdb.d/01-init.sql','subPath':'init.sql','readOnly':True},
                        {'name':'config','mountPath':'/etc/e4-postgres','readOnly':True}]}],
                'volumes':[{'name':'data','emptyDir':{}},{'name':'private','secret':{'secretName':'database-private','defaultMode':0o440}},
                           {'name':'config','configMap':{'name':'postgres-config'}}]}
            self.s.apply({'apiVersion':'v1','kind':'Pod','metadata':{'name':'database','namespace':self.namespace,'labels':{'app':'e4-business-db'}},'spec':spec})
            self.s.apply({'apiVersion':'v1','kind':'Service','metadata':{'name':'db','namespace':self.namespace},'spec':{
                'selector':{'app':'e4-business-db'},'ports':[{'port':5433,'targetPort':5433}],'type':'ClusterIP'}})
            self.s.kc('wait','-n',self.namespace,'pod/database','--for=condition=Ready','--timeout=180s',timeout=190)
            pod=json.loads(self.s.kc('-n',self.namespace,'get','pod','database','-o','json'))
            if pod['spec']['nodeName']!='node1':raise ValueError('Business DB must be physically node1')
            self.credentials={'host':self.host,'port':5433,'dbname':'e4_business','user':'e4_ro','password':reader,
                'sslmode':'verify-full','sslnegotiation':'direct','sslrootcert':'/workspace/e4-ca.crt','connect_timeout':10,'gssencmode':'disable',
                'options':'-c search_path=sales,pg_catalog -c statement_timeout=2000 -c idle_in_transaction_session_timeout=5000'}
            private_reader=self.private/'reader.json';private_reader.write_text(json.dumps(self.credentials));private_reader.chmod(0o600)
            self.public={'namespace':self.namespace,'namespace_uid':self.uid,'node':'node1','pod_uid':pod['metadata']['uid'],
                'pod_ip':pod['status']['podIP'],'image':self.image,'host':self.host,'port':5433,'read_only_role':'e4_ro',
                'tls':'private CA / verify-full / direct TLS / SNI','no_public_service':True,
                'resources':spec['containers'][0]['resources']}
            return self
        except BaseException:self.__exit__(None,None,None);raise

    def upload_credentials(self,task):
        self.s.register_secret(task,'/workspace/e4-credentials.json')
        script="""import json,os,sys
from pathlib import Path
p=Path('/workspace/e4-credentials.json');os.umask(0o077)
p.write_text(sys.stdin.read());p.chmod(0o600);os.chown(p,1000,1000)
"""
        self.s.ax('ssh',task,'--','python3','-c',script,data=json.dumps(self.credentials))
        self.s.upload_text(task,'e4-ca.crt',(self.private/'ca.crt').read_text(),durable=True)

    def resources(self):
        try:
            data=json.loads(self.s.kc('get','--raw','/api/v1/nodes/node1/proxy/stats/summary'))
            pods=[p for p in data.get('pods',[]) if p.get('podRef',{}).get('namespace')==self.namespace and p['podRef'].get('uid')==self.public['pod_uid']]
            if len(pods)!=1:raise ValueError('Owned database Pod metric missing')
            pod=pods[0]
            return {'pod_ref':pod['podRef'],'cpu':pod.get('cpu'),'memory':pod.get('memory'),
                    'containers':[{'name':x['name'],'cpu':x.get('cpu'),'memory':x.get('memory')} for x in pod.get('containers',[])],
                    'scope':'Kubelet snapshots around the four-cell layout block; includes idle/calibration, sampling may be coarse.'}
        except Exception as exc:return {'unavailable':True,'error_type':type(exc).__name__,'scope':'No database CPU/memory consumption inferred from configured limits'}

    def __exit__(self,*args):
        if self.created:
            current=json.loads(self.s.kc('get','namespace',self.namespace,'-o','json'))
            if current['metadata'].get('labels',{}).get('cloudlab-run')!=self.s.id:raise ValueError('DB namespace owner label changed')
            if self.uid is not None and current['metadata']['uid']!=self.uid:raise ValueError('DB namespace ownership changed')
            self.s.kc('delete','namespace',self.namespace,'--wait=true','--timeout=120s',timeout=130);self.created=False
        if self.private_created and self.private.exists():
            if self.private.parent!=Path('/var/lib/cloudlab-colocation') or self.private.name!=self.s.id+'-db-private':raise ValueError('Private cleanup scope mismatch')
            shutil.rmtree(self.private)
            self.private_created=False
        self.s.audit['business_database_removed']=not self.created and not self.private_created;self.s.save()
        return False
