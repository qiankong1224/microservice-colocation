#!/usr/bin/env python3
"""Pinned AX + reference Substrate integration on the existing CloudLab cluster."""
import argparse
import base64
import hashlib
import json
import re
from pathlib import Path
import secrets
import shlex
import subprocess
import sys
import time
import uuid
import yaml
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import cluster as cl
HERE=Path(__file__).resolve().parent
LOCK=json.loads((HERE/'versions.json').read_text())
PREFIX='/var/lib/cloudlab-colocation/agent-executor'
AX=PREFIX+'/bin/ax'
DEFAULT_VERIFY_IMAGE='ghcr.io/google/ax/ax-task-runner@sha256:3a61e70d70cede25cec04c34b2902e2febac08bd78741207101d5c102f6e7a2c'
RUNNER_VOLUME_IMAGE='ghcr.io/google/ax/ax-runner-volume@sha256:ac849f8357ac5b412d2d35d9076ef94b00557399d95c52c62353954e2101be07'


def owned_namespace(c,ns):
    raw=cl.kube(c,['get','ns',ns,'--ignore-not-found','-o','json'])
    if raw.strip():
        assert json.loads(raw)['metadata'].get('labels',{}).get('cloudlab-owner')=='colocation', f'Unmanaged namespace {ns}; review required'
    else:
        cl.kube(c,['apply','-f','-'],yaml.safe_dump({'apiVersion':'v1','kind':'Namespace','metadata':{'name':ns,'labels':{'cloudlab-owner':'colocation'}}}))


def shell(c,script,capture=False): return cl.ssh(c,'node0',script,capture=capture,sudo=True)


def tools(c,out):
    go=LOCK['go']; asset=LOCK['ax_assets']['ax_linux_amd64.tar.gz']
    script=f'''[ "$(cat /var/lib/cloudlab-colocation/owner)" = colocation-cloudlab-v1 ]
install -d -m 700 {PREFIX} {PREFIX}/bin {PREFIX}/bootstrap
if [ ! -x {PREFIX}/go/bin/go ]; then
  curl -fsSL --max-time 180 {shlex.quote(go['url'])} -o {PREFIX}/go.tar.gz
  printf '%s  %s\\n' {shlex.quote(go['sha256'])} {PREFIX}/go.tar.gz | sha256sum -c -
  tar -xzf {PREFIX}/go.tar.gz -C {PREFIX}
fi
{PREFIX}/go/bin/go version
if [ ! -f {PREFIX}/ax-version ]; then
  curl -fsSL --max-time 180 {shlex.quote(asset['url'])} -o {PREFIX}/ax.tar.gz
  printf '%s  %s\\n' {shlex.quote(asset['sha256'])} {PREFIX}/ax.tar.gz | sha256sum -c -
  tar -xzf {PREFIX}/ax.tar.gz -C {PREFIX}/bin
  printf '%s\\n' {shlex.quote(LOCK['ax_version'])} > {PREFIX}/ax-version
fi
{AX} version
'''
    shell(c,script)
    for file in ('go.mod','bootstrap.go','bootstrap_test.go'):
        payload=base64.b64encode((HERE/file).read_bytes()).decode()
        shell(c,f'printf %s {shlex.quote(payload)} | base64 -d > {PREFIX}/bootstrap/{file}')
    shell(c,f'''export PATH={PREFIX}/go/bin:$PATH
export GOTOOLCHAIN=local GOPATH={PREFIX}/gopath GOCACHE={PREFIX}/cache
cd {PREFIX}/bootstrap
gofmt -w bootstrap.go bootstrap_test.go
go mod tidy
go test -v ./...
go build -o {PREFIX}/bin/cloudlab-bootstrap .
''')
    identity=shell(c,f'{AX} version; {PREFIX}/go/bin/go version; sha256sum {PREFIX}/bin/cloudlab-bootstrap',True).stdout
    (out/'tools.txt').write_text(identity)
    (out/'go.sum').write_text(shell(c,f'cat {PREFIX}/bootstrap/go.sum',True).stdout)


def policy(c,out):
    assert c.get('K8S_NETWORK_APPROVED')=='yes', 'Private Kubernetes network rules must be approved'
    raw=cl.kube(c,['get','ds','-n','kube-system','cloudlab-policy','--ignore-not-found','-o','json'])
    if raw.strip(): assert json.loads(raw)['metadata']['labels'].get('cloudlab-owner')=='colocation'
    print(cl.kube(c,['apply','-f','-'],(HERE/'policy-only.yaml').read_text()),flush=True)
    print(cl.kube(c,['rollout','status','-n','kube-system','ds/cloudlab-policy','--timeout=300s']),flush=True)
    # Test isolation on dedicated probes; policy never selects application workloads.
    ns='cl-policy-'+uuid.uuid4().hex[:8]; owned_namespace(c,ns)
    docs=[]
    for name,node in [('server','node1'),('client','node2')]:
        docs.append({'apiVersion':'v1','kind':'Pod','metadata':{'name':name,'namespace':ns,'labels':{'probe':name}},'spec':{
            'restartPolicy':'Never','activeDeadlineSeconds':600,'nodeSelector':{'cloudlab-node':node},'containers':[{'name':'probe','image':'busybox:1.37.0',
            'command':['sh','-c','mkdir -p /tmp/www; echo ok > /tmp/www/index.html; httpd -h /tmp/www -p 8080; sleep 600'],
            'resources':{'requests':{'cpu':'10m','memory':'16Mi'},'limits':{'cpu':'100m','memory':'64Mi'}},'readinessProbe':{'tcpSocket':{'port':8080}}}]}})
    cl.kube(c,['apply','-f','-'],yaml.safe_dump_all(docs))
    cl.kube(c,['wait','-n',ns,'pod','--all','--for=condition=Ready','--timeout=180s'])
    ip=json.loads(cl.kube(c,['get','pod','-n',ns,'server','-o','json']))['status']['podIP']
    before=cl.kube(c,['exec','-n',ns,'client','--','wget','-T','3','-qO-',f'http://{ip}:8080'])
    assert before.strip()=='ok'
    deny={'apiVersion':'networking.k8s.io/v1','kind':'NetworkPolicy','metadata':{'name':'deny-client-egress','namespace':ns},'spec':{'podSelector':{'matchLabels':{'probe':'client'}},'policyTypes':['Egress'],'egress':[]}}
    cl.kube(c,['apply','-f','-'],yaml.safe_dump(deny))
    blocked=False
    for _ in range(15):
        try: cl.kube(c,['exec','-n',ns,'client','--','wget','-T','3','-qO-',f'http://{ip}:8080'])
        except subprocess.CalledProcessError: blocked=True; break
        time.sleep(2)
    assert blocked, 'NetworkPolicy is not enforced; do not deploy AX'
    (out/'policy-enforced.txt').write_text(f'namespace={ns}\nnode2 client -> node1 server {ip}:8080: allowed before policy; denied after policy\n')
    (cl.ROOT/'.state/policy-enforced').write_text(str(out)+'\n')
    cl.network_guard(c)


def storage(c,out):
    for ns in ('ate-system','ate-workers','podcertificate-controller-system','ax-system'): owned_namespace(c,ns)
    usage=shell(c,"df -B1 --output=avail /var | tail -1",True).stdout # node0 tools disk
    node1=cl.ssh(c,'node1',"df -B1 --output=avail /var | tail -1",capture=True,sudo=True).stdout
    assert int(node1)>25*1024**3 and int(usage)>8*1024**3, 'Insufficient disk for bounded experiment storage/tools'
    claims=[('substrate-postgres','ate-system','data-postgres-0','2Gi'),('snapshots','ate-system','rustfs-data','8Gi'),('ax-postgres','ax-system','data-ax-postgres-0','10Gi')]
    docs=[]
    for name,ns,claim,size in claims:
        pv='cloudlab-'+name
        existing=cl.kube(c,['get','pv',pv,'--ignore-not-found','-o','json'])
        if existing.strip():
            item=json.loads(existing)
            assert item['metadata'].get('labels',{}).get('cloudlab-owner')=='colocation'
            assert item['spec']['claimRef']['namespace']==ns and item['spec']['claimRef']['name']==claim
            continue
        directory='/var/lib/cloudlab-colocation/storage/'+name
        cl.ssh(c,'node1','install -d -m 0777 '+shlex.quote(directory),sudo=True)
        docs.append({'apiVersion':'v1','kind':'PersistentVolume','metadata':{'name':pv,'labels':{'cloudlab-owner':'colocation'}},'spec':{
            'capacity':{'storage':size},'volumeMode':'Filesystem','accessModes':['ReadWriteOnce'],'persistentVolumeReclaimPolicy':'Retain','storageClassName':'',
            'local':{'path':directory},'claimRef':{'namespace':ns,'name':claim},'nodeAffinity':{'required':{'nodeSelectorTerms':[{'matchExpressions':[{'key':'cloudlab-node','operator':'In','values':['node1']}]}]}}}})
    if docs: print(cl.kube(c,['apply','-f','-'],yaml.safe_dump_all(docs)),flush=True)
    existing=cl.kube(c,['get','secret','-n','ate-system','cloudlab-objectstore','--ignore-not-found','-o','name'])
    if not existing.strip():
        # Secrets exist only in API/etcd and process memory; never save YAML or log values.
        secret={'apiVersion':'v1','kind':'Secret','metadata':{'name':'cloudlab-objectstore','namespace':'ate-system'},'type':'Opaque',
                'stringData':{'access-key':secrets.token_hex(16),'secret-key':secrets.token_hex(32)}}
        cl.kube(c,['create','-f','-'],yaml.safe_dump(secret))
    (out/'storage.txt').write_text(cl.kube(c,['get','pv','-l','cloudlab-owner=colocation','-o','wide']))


def deploy(c,out):
    assert (cl.ROOT/'.state/policy-enforced').is_file(), 'Run policy action and prove enforcement first'
    for ns in ('ate-system','ate-workers','podcertificate-controller-system','ax-system'): owned_namespace(c,ns)
    worker_nodes=c.get('AX_WORKER_NODES','node1 node2').split()
    replicas=int(c.get('AX_WORKERS_PER_NODE','1'))
    assert set(worker_nodes)<=set(cl.NODES[1:]) and len(worker_nodes)==len(set(worker_nodes)) and worker_nodes and 1<=replicas<=4
    context=cl.kube(c,['config','current-context']).strip()
    shell(c,f'''export KUBECONFIG=/etc/kubernetes/admin.conf
export CLOUDLAB_WORKER_NODE={shlex.quote(worker_nodes[0])} CLOUDLAB_WORKER_REPLICAS={replicas}
export CLOUDLAB_BOOTSTRAP_APPROVED=yes CLOUDLAB_KUBE_CONTEXT={shlex.quote(context)}
export PATH={PREFIX}/bin:$PATH
{PREFIX}/bin/cloudlab-bootstrap
{AX} install --context {shlex.quote(context)} --server-image ghcr.io/google/ax/ax-server@sha256:95737151ccc54fdb8d99a8a8674f11777d7b08b7108a7b80820a1c502bb71223 --runner-volume-image ghcr.io/google/ax/ax-runner-volume@sha256:ac849f8357ac5b412d2d35d9076ef94b00557399d95c52c62353954e2101be07
''')
    for ns in ('ate-system','ate-workers','podcertificate-controller-system','ax-system'):
        cl.kube(c,['label','namespace',ns,'cloudlab-owner=colocation','--overwrite'])
    first=json.loads(cl.kube(c,['get','workerpool','-n','ate-workers','ax-workers','-o','json']))
    pools=['ax-workers']
    for node in worker_nodes[1:]:
        name='cloudlab-'+node;pools.append(name)
        spec=json.loads(json.dumps(first['spec']))
        spec['replicas']=replicas
        spec['template']['nodeSelector']={'cloudlab-node':node}
        second={'apiVersion':'ate.dev/v1','kind':'WorkerPool','metadata':{'name':name,'namespace':'ate-workers'},'spec':spec}
        print(cl.kube(c,['apply','-f','-'],yaml.safe_dump(second)),flush=True)
    print(cl.kube(c,['rollout','status','-n','ax-system','deploy/ax-server','--timeout=300s']),flush=True)
    for pool in pools:
        for _ in range(60):
            data=cl.kube(c,['get','deploy','-n','ate-workers',pool,'--ignore-not-found','-o','name'])
            if data.strip(): break
            time.sleep(2)
        print(cl.kube(c,['rollout','status','-n','ate-workers','deploy/'+pool,'--timeout=300s']),flush=True)
    (out/'pods.txt').write_text(cl.kube(c,['get','pods','-A','-o','wide']))
    (out/'pvcs.txt').write_text(cl.kube(c,['get','pvc','-A','-o','wide']))
    cl.network_guard(c)


def verification_image(c):
    image=c.get('AX_VERIFY_TASK_IMAGE','').strip() or DEFAULT_VERIFY_IMAGE
    if image==DEFAULT_VERIFY_IMAGE:
        return image
    if not re.fullmatch(r'[a-z0-9][a-z0-9./:_-]*@sha256:[0-9a-f]{64}',image):
        raise ValueError('AX_VERIFY_TASK_IMAGE must be an immutable digest reference')
    # A bare base image works only because the same release's static runner is
    # mounted read-only. Refuse an override if that live capability is absent.
    deployment=json.loads(cl.kube(c,['get','deployment','-n','ax-system','ax-server','-o','json']))
    server=next(x for x in deployment['spec']['template']['spec']['containers'] if x['name']=='ax-server')
    env={x['name']:x.get('value','') for x in server.get('env',[])}
    if env.get('AX_RUNNER_VOLUME_IMAGE')!=RUNNER_VOLUME_IMAGE:
        raise ValueError('A verification base image requires the pinned AX runner volume on the live server')
    return image


def verify(c,out):
    expected=set(c.get('AX_WORKER_NODES','node1 node2').split())
    if not expected or not expected<=set(cl.NODES[1:]):raise ValueError('Explicit physical worker nodes required')
    image=verification_image(c)
    (out/'task-image.json').write_text(json.dumps({
        'selected_image':image,'release_default_image':DEFAULT_VERIFY_IMAGE,
        'override':image!=DEFAULT_VERIFY_IMAGE,'runner_volume_image':RUNNER_VOLUME_IMAGE,
        'scope':'Runtime smoke only; an override does not repair access to the release default image.',
    },indent=2)+'\n')
    print('Runtime verification image: '+image,flush=True)
    commands=f'''export KUBECONFIG=/etc/kubernetes/admin.conf
{AX} version
{AX} get tasks
kubectl --kubeconfig=/etc/kubernetes/admin.conf -n ax-system get deploy,statefulset,pods -o wide
kubectl --kubeconfig=/etc/kubernetes/admin.conf -n ate-workers get workerpool,pods -o wide
'''
    commands+=f'''if ss -H -lnt 'sport = :18080' | grep -q .; then echo 'Local health probe port occupied; stop for inspection' >&2; exit 2; fi
forward_log=$(mktemp {PREFIX}/health-forward.XXXXXX)
kubectl --kubeconfig=/etc/kubernetes/admin.conf -n ax-system port-forward --address=127.0.0.1 svc/ax-server 18080:8080 > "$forward_log" 2>&1 &
forward_pid=$!
trap 'kill "$forward_pid" 2>/dev/null || true' EXIT
for attempt in $(seq 1 20); do
  if curl --fail --silent --show-error http://127.0.0.1:18080/healthz; then break; fi
  sleep 1
done
curl --fail --silent --show-error http://127.0.0.1:18080/healthz
'''
    (out/'health.txt').write_text(shell(c,commands,True).stdout)
    pods=json.loads(cl.kube(c,['get','pods','-n','ate-workers','-o','json']))
    live=[p for p in pods['items'] if not p['metadata'].get('deletionTimestamp') and any(x['type']=='Ready' and x['status']=='True' for x in p['status'].get('conditions',[]))]
    assert {p['spec']['nodeName'] for p in live}==expected and len(live)==len(expected), 'One Ready worker per declared physical node required'
    (out/'worker-pods.json').write_text(json.dumps(pods,indent=2))
    # Two concurrent bounded runtime tasks, no paid LLM API calls. With 512Mi per
    # actor plus sandbox overhead a 1Gi worker cannot host both at once.
    names=['cloudlab-smoke-'+uuid.uuid4().hex[:8] for _ in expected]
    tasks=[]
    for name in names:
        tasks.append({'apiVersion':'ax.io/v1alpha1','kind':'Task','metadata':{'name':name,'atespace':'default'},'spec':{
            'profile':{'image':image,
                       'resources':{'limits':{'cpu':'500m','memory':'512Mi'}}},
            'commands':['sh','-c','echo cloudlab-agent-smoke; sleep 300'],'debug':True}})
    payload=yaml.safe_dump_all(tasks)
    apply=f'''export KUBECONFIG=/etc/kubernetes/admin.conf
{AX} apply -f - <<'CLOUDLAB_TASK'
{payload}CLOUDLAB_TASK
'''
    (out/'tasks.yaml').write_text(payload)
    shell(c,apply,True)
    identities={}
    for name in names:
        raw=shell(c,f'export KUBECONFIG=/etc/kubernetes/admin.conf\n{AX} get task {name}\n',True).stdout
        task=yaml.safe_load(raw)
        if task['metadata']['name']!=name or not task['metadata'].get('uid'):raise ValueError('Created task identity missing')
        identities[name]=task['metadata']['uid']
    (out/'verification-task-identities.json').write_text(json.dumps(identities,indent=2)+'\n')
    script='export KUBECONFIG=/etc/kubernetes/admin.conf\n'
    for name in names: script+=f'{AX} resume task {name}\n'
    for name in names:
        script+=f'{AX} describe task {name}\n{AX} ssh {name} -- sh -c '+shlex.quote('echo runtime-ok; uname -a; ls -la /workspace')+' </dev/null\n'
    try:
        output=shell(c,script,True).stdout
        (out/'tasks.txt').write_text(output)
        assert output.count('runtime-ok')==len(names), 'Each sandbox command must actually execute'
        logs=cl.kube(c,['logs','-n','ax-system','deploy/ax-server','--tail=1000'])
        (out/'ax-server-task.log').write_text(logs)
        by_ip={p['status']['podIP']:p['spec']['nodeName'] for p in live}
        correlation=[]
        for line in logs.splitlines():
            try: event=json.loads(line)
            except json.JSONDecodeError: continue
            if event.get('name') in names and event.get('msg')=='task successfully resumed':
                ip=event.get('workerIP','').split(':')[0]
                correlation.append({'task':event['name'],'worker_ip':ip,'physical_node':by_ip.get(ip),'event':event})
        (out/'task-node-evidence.json').write_text(json.dumps(correlation,indent=2))
        proven={e['physical_node'] for e in correlation if e['physical_node']}
        assert proven==expected, 'All declared physical task placements must be proved by logs and Pod mapping'
        (out/'scope.txt').write_text(str(len(expected))+' Ready physical worker nodes verified; '+str(len(names))+' runtime tasks executed. Task physical-node correlation: '+str(sorted(proven))+'; only this recorded mapping is evidence, no unobserved migration claim.\n')
    except subprocess.CalledProcessError as error:
        (out/'task-error.txt').write_text((error.stdout or '')+'\n'+(error.stderr or ''))
        raise
    finally:
        cleanup_errors=[]
        for name in names:
            try:
                text=shell(c,f'export KUBECONFIG=/etc/kubernetes/admin.conf\n{AX} suspend task {name}\n{AX} describe task {name}\n',True).stdout
                (out/(name+'-suspended.txt')).write_text(text)
                if c.get('AX_VERIFY_DELETE_TASKS')=='yes':
                    raw=shell(c,f'export KUBECONFIG=/etc/kubernetes/admin.conf\n{AX} get task {name}\n',True).stdout
                    if yaml.safe_load(raw)['metadata']['uid']!=identities[name]:raise ValueError('Task identity changed; never delete')
                    shell(c,f'export KUBECONFIG=/etc/kubernetes/admin.conf\n{AX} delete task {name}\n',True)
            except subprocess.CalledProcessError as error:
                (out/(name+'-cleanup-error.txt')).write_text(error.stderr or 'Suspend failed; inspect task before continuing')
                cleanup_errors.append(name)
        assert not cleanup_errors, 'Task suspension failed: '+str(cleanup_errors)
    for ns in ('ax-system','ate-system'):
        (out/(ns+'-events.txt')).write_text(cl.kube(c,['get','events','-n',ns,'--sort-by=.lastTimestamp']))
    (out/'ax-server.log').write_text(cl.kube(c,['logs','-n','ax-system','deploy/ax-server','--tail=200']))
    for n in cl.NODES:
        (out/(n+'-resources.txt')).write_text(cl.ssh(c,n,'free -h; vmstat 1 3',capture=True).stdout)


def main():
    a=argparse.ArgumentParser();a.add_argument('action',choices=['tools','policy','storage','deploy','verify']);v=a.parse_args()
    c=cl.config();out=cl.result_dir('ax-'+v.action);print(out,flush=True)
    globals()[v.action](c,out)
    (out/'SUCCESS').write_text(v.action+' complete\n')

if __name__=='__main__':
    try: main()
    except (AssertionError,ValueError,subprocess.CalledProcessError) as e:
        print('ERROR: '+(str(e) if not isinstance(e,subprocess.CalledProcessError) else f'command failed rc={e.returncode}; '+(e.stderr or 'inspect output')),file=sys.stderr);sys.exit(1)
