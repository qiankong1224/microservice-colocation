"""Owned AX trusted-baseline prewarm and clean-clone capability verification."""
import hashlib
import json
import re
from pathlib import Path
import time

from ax_runtime import IMAGE


def artifact_service(session,bundle,digest):
    if hashlib.sha256(bundle.read_bytes()).hexdigest()!=digest:raise ValueError('Dependency SHA mismatch')
    if session.namespace_created or session.gateway_created:raise ValueError('Dedicated owned artifact namespace/gateway required')
    session.apply({'apiVersion':'v1','kind':'Namespace','metadata':{'name':session.ns,'labels':{'cloudlab-owner':'colocation'}}},create=True)
    session.namespace_created=True
    deployment={'apiVersion':'apps/v1','kind':'Deployment','metadata':{'name':'artifact','namespace':session.ns},'spec':{
        'replicas':1,'selector':{'matchLabels':{'app':'artifact'}},'template':{'metadata':{'labels':{'app':'artifact'}},'spec':{
            'nodeSelector':{'cloudlab-node':'node0'},'tolerations':[{'key':'node-role.kubernetes.io/control-plane','operator':'Exists','effect':'NoSchedule'}],
            'containers':[{'name':'artifact','image':IMAGE,'command':['python3','-m','http.server','8080','--directory','/artifacts'],
                'securityContext':{'allowPrivilegeEscalation':False,'readOnlyRootFilesystem':True,'runAsUser':1000,'runAsGroup':1000},
                'resources':{'requests':{'cpu':'50m','memory':'32Mi'},'limits':{'cpu':'500m','memory':'128Mi'}},
                'readinessProbe':{'tcpSocket':{'port':8080}},
                'volumeMounts':[{'name':'bundle','mountPath':'/artifacts/dependencies.tar.gz','readOnly':True}]}],
            'volumes':[{'name':'bundle','hostPath':{'path':str(bundle.absolute()),'type':'File'}}]}}}}
    # Nonsecret pinned wheels only. Make only this single mounted file readable.
    bundle.chmod(0o644)
    session.apply(deployment)
    session.apply({'apiVersion':'v1','kind':'Service','metadata':{'name':'artifact','namespace':session.ns},'spec':{
        'selector':{'app':'artifact'},'ports':[{'port':80,'targetPort':8080}]}})
    session.kc('-n',session.ns,'rollout','status','deploy/artifact','--timeout=180s',timeout=190)
    host='artifact.'+session.ns+'.svc.cluster.local'
    session.gateway_created=True
    session.ax('apply','-f','-',data=json.dumps({'apiVersion':'ax.io/v1alpha1','kind':'Gateway',
        'metadata':{'name':session.gateway,'atespace':'default'},'spec':{'egress':[{'http':{'hostnames':[host]}}]}}))
    return 'http://'+host+'/dependencies.tar.gz'


def create_workspace(session,environment,url,digest):
    if environment not in ('Light','Data'):raise ValueError('Known trusted environment required')
    if session.tasks:raise ValueError('Workspace setup needs the single free actor slot')
    name=session.id+'-'+environment.lower()+'-baseline'
    script="""from pathlib import Path
import hashlib,urllib.request,tarfile,subprocess,sys,json,os
root=Path('/workspace')
"""
    if environment=='Data':
        script+=f"""with urllib.request.urlopen({url!r},timeout=120) as r:data=r.read(64*1024**2+1)
assert len(data)<=64*1024**2 and hashlib.sha256(data).hexdigest()=={digest!r}
archive=root/'dependencies.tar.gz';archive.write_bytes(data)
target=root/'e2-base';target.mkdir(exist_ok=True)
with tarfile.open(archive) as t:t.extractall(target,filter='data')
files=sorted(str(x) for x in (target/'wheels').glob('*.whl'));assert len(files)==9
subprocess.run([sys.executable,'-m','pip','install','--no-index','--no-deps','--no-cache-dir','--target',str(target/'deps'),*files],check=True,timeout=120)
for wheel in (target/'wheels').glob('*'):wheel.unlink()
archive.unlink()
"""
    script+=f"""(root/'e2-baseline.json').write_text(json.dumps({{'trusted':True,'environment':{environment!r},'dependency_bundle_sha256':{digest!r}}}))
(root/'e2_tool.py').chmod(0o644)
"""
    spec={'profile':{'image':IMAGE,'resources':{'limits':{'cpu':'500m','memory':'512Mi'}}},
        'setup':{'files':[{'path':'e2-setup.py','content':script},{'path':'e2_tool.py','content':Path(__file__).with_name('e2_tool.py').read_text()}],
                 'commands':['python3 /workspace/e2-setup.py'],'gateway':{'name':session.gateway}}}
    session.workspaces.append(name);session.save();start=time.monotonic()
    session.ax('apply','-f','-',data=json.dumps({'apiVersion':'ax.io/v1alpha1','kind':'Workspace',
        'metadata':{'name':name,'atespace':'default'},'spec':spec}),timeout=360)
    return name,{'prewarm_ms':(time.monotonic()-start)*1000,'workspace_yaml':session.ax('get','workspace',name)}


def probe_clone(session,workspace,environment,url,connection_class):
    records=[]
    for suffix in ('a','b'):
        task,create_ms=session.create_task('clone-check-'+suffix,workspace=workspace)
        try:
            session.resume_owned(task)
            conn=connection_class(session,task,environment)
            try:
                check=conn.call('check')[0]
                baseline=session.ax('ssh',task,'--','cat','/workspace/e2-baseline.json')
                if suffix=='a':
                    conn.call('dirty',nonce='isolated-clone-a');dirty=conn.call('check')[0]
                    if not all(dirty['previous_marker_visible'].values()):raise ValueError('Clone dirty fixture incomplete')
                    # Suspend with the tool alive: snapshot captures A's private disk state.
                    session.ax('suspend','task',task)
                    conn.abort()
                else:
                    if not check['all_declared_checks_clean']:raise ValueError('Trusted baseline contaminated by another Task')
                    conn.close()
                records.append({'task':task,'create_ms':create_ms,'task_yaml':session.ax('get','task',task),
                                'baseline':json.loads(baseline),'check':check})
            finally:
                if conn.p.poll() is None:conn.close()
        finally:session.release(task)
    uids=[]
    for record in records:
        found=re.findall(r'^    uid: ([a-z0-9-]+)$',record['task_yaml'],flags=re.MULTILINE)
        if len(found)!=1:raise ValueError('Task UID not independently resolved')
        record['task_uid']=found[0];uids+=found
    if len(set(uids))!=2:raise ValueError('Workspace clones must have independent Task identities')
    # An otherwise identical explicit gateway grant succeeds; setup-only grant
    # must not be inherited. No provider or credential is involved.
    access=[]
    for grant in (False,True):
        task,_=session.create_task('network-'+str(grant).lower(),workspace=workspace,gateway=grant)
        try:
            session.resume_owned(task)
            script="""import urllib.request,json,sys
try:
 with urllib.request.urlopen(sys.argv[1],timeout=8) as r:data=r.read(32)
 print(json.dumps({'allowed':True,'bytes':len(data)}))
except Exception as e:print(json.dumps({'allowed':False,'error_type':type(e).__name__}))
"""
            observed=json.loads(session.ax('ssh',task,'--','python3','-c',script,url,timeout=30))
            if observed['allowed']!=grant:raise ValueError('Setup-only gateway inheritance contract failed')
            access.append({'explicit_task_gateway':grant,**observed})
        finally:session.release(task)
    return {'clean_clone_verified':True,'scope':'New Task from trusted Workspace tag; not arbitrary dirty Task cloning or memory rewind',
            'clone_tasks':records,'setup_gateway_not_inherited':access}
