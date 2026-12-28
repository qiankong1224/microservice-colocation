#!/usr/bin/env python3
"""CloudLab controller. SSH always runs explicit bash, never relies on login shell."""
import argparse
import datetime as dt
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
NODES = ('node0', 'node1', 'node2')


def run(args, **kw):
    return subprocess.run(args, check=True, text=True, **kw)


def config(path=None):
    global NODES
    path = Path(path or os.environ.get('CLOUDLAB_CONFIG', ROOT / 'config/nodes.env'))
    if not path.is_file():
        raise ValueError(f'Missing {path}; copy config/nodes.example.env and fill official SSH endpoints/IPs')
    # The config is explicitly a trusted shell file; values are carried through NUL JSON-free env.
    data = run(['bash', '-c', 'set -a; source "$1"; env -0', 'cloudlab', str(path.resolve())],
               capture_output=True).stdout
    c = dict(v.split('=', 1) for v in data.split('\0') if '=' in v)
    count = int(c.get('NODE_COUNT', '3'))
    if count not in (3, 6):
        raise ValueError('Only explicitly configured three/six-node topologies supported')
    nodes = tuple(f'node{i}' for i in range(count))
    if count == 6 and (not c.get('NETWORK_BASELINE') or not Path(c['NETWORK_BASELINE']).is_absolute()):
        raise ValueError('Six-node lease requires a separate absolute NETWORK_BASELINE path')
    ips = []
    for i in range(count):
        host = c.get(f'NODE{i}_SSH', '')
        if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.@-]*', host):
            raise ValueError(f'NODE{i}_SSH missing/invalid; supply actual CloudLab SSH address')
        ip = ipaddress.IPv4Address(c.get(f'NODE{i}_IP', ''))
        assert any(ip in ipaddress.ip_network(net) for net in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16')), 'Only RFC1918 internal IPs permitted'
        ips.append(ip)
        port = int(c.get(f'NODE{i}_PORT', '22'))
        if not 1 <= port <= 65535:
            raise ValueError('Invalid SSH port')
    if len(set(ips)) != count:
        raise ValueError('Internal IPs must be distinct')
    pods, services = (ipaddress.IPv4Network(c[k]) for k in ('POD_CIDR', 'SERVICE_CIDR'))
    if pods.overlaps(services) or any(ip in pods or ip in services for ip in ips):
        raise ValueError('Pod/service CIDRs conflict with each other or host IPs')
    if not re.fullmatch(r'1\.37\.\d+', c['K8S_VERSION']):
        raise ValueError('This implementation supports Kubernetes 1.37.x; revalidate before changing minor')
    if not re.fullmatch(r'v\d+\.\d+\.\d+', c['FLANNEL_VERSION']):
        raise ValueError('CNI must use a release tag')
    if not Path(c['SSH_KEY']).is_file():
        raise ValueError('SSH_KEY does not exist')
    NODES = nodes
    return c


def ssh(c, node, script, args=(), capture=False, sudo=False):
    i = NODES.index(node)
    (ROOT / '.state').mkdir(exist_ok=True, mode=0o700)
    command = ('sudo -n ' if sudo else '') + 'bash -s -- ' + shlex.join([str(x) for x in args])
    multiplex = (['-o', 'ControlMaster=no', '-o', 'ControlPath=none']
                 if c.get('SSH_MULTIPLEX', 'yes') == 'no' else
                 ['-o', 'ControlMaster=auto', '-o', 'ControlPersist=600',
                  '-o', f'ControlPath={ROOT}/.state/s-{node}-{hashlib.sha256(c[f"NODE{i}_SSH"].encode()).hexdigest()[:8]}'])
    return run(['ssh', '-F', c.get('SSH_CONFIG', str(Path.home()/'.ssh/config')), '-i', c['SSH_KEY'], '-p', c.get(f'NODE{i}_PORT', '22'),
                *multiplex, '-E', str(ROOT/'.state/ssh.log'),
                '-o', 'ServerAliveInterval=15', '-o', 'ServerAliveCountMax=3', '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes', '-o', 'ConnectionAttempts=2', '-o', 'ConnectTimeout=20',
                '-o', 'StrictHostKeyChecking=yes', '-o', f"UserKnownHostsFile={c['SSH_KNOWN_HOSTS']}",
                c[f'NODE{i}_SSH'], command], input='set -euo pipefail\n' + script,
               capture_output=capture)


def kube(c, args, content=None):
    # admin.conf and join tokens stay on node0. No local kubeconfig or public API exposure.
    s = 'kubectl --kubeconfig=/etc/kubernetes/admin.conf ' + shlex.join(args)
    if content is not None:
        s += " <<'CLOUDLAB_MANIFEST'\n" + content + '\nCLOUDLAB_MANIFEST\n'
    return ssh(c, 'node0', s, capture=True, sudo=True).stdout


def result_dir(prefix):
    p = ROOT / 'results'
    p.mkdir(exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=prefix + '-' + dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-', dir=p))


def network_guard(c):
    state = ROOT / '.state'
    state.mkdir(exist_ok=True, mode=0o700)
    path = Path(c.get('NETWORK_BASELINE', state / 'network-before.json'))
    baseline = json.loads(path.read_text()) if path.exists() else {}
    current = {}
    for node in NODES:
        raw = ssh(c,node,"ip -j address; ip -j route show default",capture=True).stdout.splitlines()
        interfaces, routes = map(json.loads,raw)
        # Retain original interfaces only; Kubernetes may add private veth/bridge interfaces.
        wanted = set(baseline[node]['addresses']) if node in baseline else {i['ifname'] for i in interfaces}
        addresses = {i['ifname']: sorted((a['family'],a['local'],a['prefixlen']) for a in i.get('addr_info',[])) for i in interfaces if i['ifname'] in wanted}
        current[node] = {'addresses': addresses, 'default': [{k:r.get(k) for k in ('dst','gateway','dev','prefsrc')} for r in routes]}
    current = json.loads(json.dumps(current))
    if baseline:
        assert baseline == current, 'Original interface addresses/default route changed; STOP for inspection, no automatic restoration'
    else:
        with path.open('x') as f: json.dump(current,f,indent=2)
    return current


def preflight(c, out):
    failed = []
    for i, node in enumerate(NODES):
        try:
            s = '''
cat /etc/os-release
printf '\\nDEFAULT_SHELL '; getent passwd "$(id -un)" | cut -d: -f7
id; sudo -n true
hostname; uname -a; lscpu; free -h; df -h / /var
ip -j address; ip -j route
printf '\\nTIME\\n'; timedatectl status || true
printf '\\nRUNTIME\\n'; command -v kubeadm || true; command -v containerd || true
systemctl is-active containerd kubelet || true
sudo -n ss -lntup
sudo -n nft list ruleset 2>/dev/null || sudo -n iptables-save || true
for target in "$@"; do ip route get "$target"; ping -c 5 -W 2 "$target"; done
'''
            r = ssh(c, node, s, [c[f'NODE{j}_IP'] for j in range(len(NODES)) if j != i], capture=True)
            (out / f'{node}.txt').write_text(r.stdout + r.stderr)
        except subprocess.CalledProcessError as e:
            (out / f'{node}.txt').write_text((e.stdout or '') + (e.stderr or ''))
            failed.append(node)
    if failed:
        raise ValueError(f'Preflight failed on {failed}; see {out}; no host keys automatically accepted')


def ownership(c, node):
    # No takeover of an existing unmanaged kubelet/container runtime. Read-only first.
    ssh(c, node, '''
if [ ! -f /var/lib/cloudlab-colocation/owner ]; then
  for p in /etc/kubernetes /var/lib/kubelet /etc/containerd/config.toml; do
    [ ! -e "$p" ] || { echo "UNMANAGED $p; review target and impact first" >&2; exit 3; }
  done
  ! command -v containerd >/dev/null || { echo 'Existing unmanaged runtime; review first' >&2; exit 3; }
  ! command -v kubeadm >/dev/null || { echo 'Existing unmanaged kubeadm; review first' >&2; exit 3; }
else
  [ "$(cat /var/lib/cloudlab-colocation/owner)" = colocation-cloudlab-v1 ]
fi
''', sudo=True)


def prepare(c, node):
    ownership(c, node)
    i = NODES.index(node)
    ssh(c, node, '''
if [ -f /var/lib/cloudlab-colocation/prepared ]; then
  [ "$(cat /var/lib/cloudlab-colocation/prepared)" = "$*" ] || { echo 'Prepared config differs; review required' >&2; exit 2; }
  echo 'Already prepared; no host changes'; exit 0
fi
. /etc/os-release
case "$ID:$VERSION_ID" in ubuntu:22.04|ubuntu:24.04|debian:12) ;; *) echo "Unsupported OS $ID $VERSION_ID" >&2; exit 2;; esac
[ "$(stat -fc %T /sys/fs/cgroup)" = cgroup2fs ] || { echo 'cgroup v2 required' >&2; exit 2; }
# Must have a directly connected route for all experiment-LAN peers (host-gw).
python3 - "$@" <<'PY'
import hashlib
import ipaddress,json,subprocess,sys
pods,svc=map(ipaddress.ip_network,sys.argv[1:3]); own=sys.argv[3]
addrs=json.loads(subprocess.check_output(['ip','-j','address']))
assert any(a.get('local')==own for n in addrs for a in n.get('addr_info',[])), 'configured IP absent'
for route in json.loads(subprocess.check_output(['ip','-j','route'])):
    if route.get('dst','default')=='default': continue
    net=ipaddress.ip_network(route['dst'],strict=False)
    assert not pods.overlaps(net) and not svc.overlaps(net), f'CIDR conflict: {net}'
for peer in sys.argv[4:]:
    route=json.loads(subprocess.check_output(['ip','-j','route','get',peer]))[0]
    assert not route.get('gateway') and route.get('prefsrc')==own
    assert route['dev'] not in [r['dev'] for r in json.loads(subprocess.check_output(['ip','-j','route','show','default']))], f'host-gw needs direct LAN: {peer}: {route}'
PY
[ "$(timedatectl show -p NTPSynchronized --value)" = yes ] || { echo 'Clock not synchronized; fix time service first' >&2; exit 2; }
# Write ownership only after read-only gates pass.
install -d -m 700 /var/lib/cloudlab-colocation
printf '%s\\n' colocation-cloudlab-v1 > /var/lib/cloudlab-colocation/owner
if [ ! -f /var/lib/cloudlab-colocation/fstab.before ]; then cp -p /etc/fstab /var/lib/cloudlab-colocation/fstab.before; fi
printf 'KUBELET_EXTRA_ARGS="--node-ip=%s --address=%s"\\n' "$3" "$3" > /etc/default/kubelet
swapoff -a
sed -i '/^[^#].*[[:space:]]swap[[:space:]]/s/^/# cloudlab-colocation /' /etc/fstab
printf 'overlay\\nbr_netfilter\\n' > /etc/modules-load.d/cloudlab-colocation.conf
modprobe overlay; modprobe br_netfilter
cat > /etc/sysctl.d/90-cloudlab-colocation.conf <<'SYSCTL'
net.bridge.bridge-nf-call-iptables = 1
net.bridge.bridge-nf-call-ip6tables = 1
net.ipv4.ip_forward = 1
SYSCTL
sysctl -p /etc/sysctl.d/90-cloudlab-colocation.conf
printf '%s\\n' "$*" > /var/lib/cloudlab-colocation/prepared
''', [c['POD_CIDR'], c['SERVICE_CIDR'], c[f'NODE{i}_IP'], *[c[f'NODE{j}_IP'] for j in range(len(NODES)) if j != i]], sudo=True)


def install(c, node):
    ownership(c, node)
    ssh(c, node, '''
[ -f /var/lib/cloudlab-colocation/owner ] || { echo 'Run prepare first' >&2; exit 2; }
version=$1
export DEBIAN_FRONTEND=noninteractive
if [ -f /var/lib/cloudlab-colocation/versions.txt ]; then
  grep -qx "kubernetes=$version" /var/lib/cloudlab-colocation/versions.txt
  [ "$(dpkg-query -W -f='${Version}' kubeadm)" = "$(cat /var/lib/cloudlab-colocation/k8s-package)" ]
  [ "$(dpkg-query -W -f='${Version}' containerd.io)" = "$(cat /var/lib/cloudlab-colocation/containerd-package)" ]
  echo 'Managed installation exists; no upgrades/restarts'; exit 0
fi
[ ! -f /etc/kubernetes/kubelet.conf ] || { echo "Incomplete installation marker on live node; inspect first" >&2; exit 2; }
apt-get update
apt-get -o Dpkg::Options::=--force-confold install -y ca-certificates curl gpg iproute2 iputils-ping python3 </dev/null
install -d -m 755 /etc/apt/keyrings
curl -fsSL https://pkgs.k8s.io/core:/stable:/v1.37/deb/Release.key | gpg --batch --yes --dearmor -o /etc/apt/keyrings/cloudlab-kubernetes.gpg
printf '%s\\n' 'deb [signed-by=/etc/apt/keyrings/cloudlab-kubernetes.gpg] https://pkgs.k8s.io/core:/stable:/v1.37/deb/ /' > /etc/apt/sources.list.d/cloudlab-kubernetes.list
apt-get update
pkg=$(apt-cache madison kubeadm | awk -v v="$version-" 'index($3,v)==1 && !found {print $3;found=1}')
[ -n "$pkg" ] || { echo "Version unavailable: $version" >&2; exit 2; }
. /etc/os-release
case "$ID" in ubuntu|debian) ;; *) exit 2;; esac
curl -fsSL "https://download.docker.com/linux/$ID/gpg" | gpg --batch --yes --dearmor -o /etc/apt/keyrings/cloudlab-containerd.gpg
printf 'deb [arch=%s signed-by=/etc/apt/keyrings/cloudlab-containerd.gpg] https://download.docker.com/linux/%s %s stable\\n' "$(dpkg --print-architecture)" "$ID" "$VERSION_CODENAME" > /etc/apt/sources.list.d/cloudlab-containerd.list
apt-get update
rt=$(apt-cache madison containerd.io | awk '$3 ~ /^2[.]2[.]/ && !found {print $3;found=1}')
[ -n "$rt" ] || { echo 'containerd.io 2.2 package unavailable; review official runtime compatibility' >&2; exit 2; }
apt-get -o Dpkg::Options::=--force-confold install -y "containerd.io=$rt" "kubelet=$pkg" "kubeadm=$pkg" "kubectl=$pkg" </dev/null
printf 'KUBELET_EXTRA_ARGS="--node-ip=%s --address=%s"\\n' "$2" "$2" > /etc/default/kubelet
install -d /etc/containerd
containerd config default | sed 's/SystemdCgroup = false/SystemdCgroup = true/' > /etc/containerd/config.toml
systemctl enable --now containerd
systemctl restart containerd
systemctl enable kubelet
apt-mark hold containerd.io kubelet kubeadm kubectl
printf '%s\\n' "$rt" > /var/lib/cloudlab-colocation/containerd-package
printf '%s\\n' "$pkg" > /var/lib/cloudlab-colocation/k8s-package
{ printf 'kubernetes=%s\\ncontainerd_package=%s\\n' "$version" "$rt"; containerd --version; kubeadm version -o short; } > /var/lib/cloudlab-colocation/versions.txt
cat /var/lib/cloudlab-colocation/versions.txt
''', [c['K8S_VERSION'], c[f'NODE{NODES.index(node)}_IP']], sudo=True)


def init(c):
    import yaml
    gates = 'ClusterTrustBundle=true,ClusterTrustBundleProjection=true,PodCertificateRequest=true'
    docs = [
        {'apiVersion':'kubeadm.k8s.io/v1beta4','kind':'InitConfiguration',
         'localAPIEndpoint':{'advertiseAddress':c['NODE0_IP'],'bindPort':6443},
         'nodeRegistration':{'name':'node0','criSocket':'unix:///run/containerd/containerd.sock'}},
        {'apiVersion':'kubeadm.k8s.io/v1beta4','kind':'ClusterConfiguration',
         'kubernetesVersion':'v'+c['K8S_VERSION'],
         'networking':{'podSubnet':c['POD_CIDR'],'serviceSubnet':c['SERVICE_CIDR']},
         'apiServer':{'extraArgs':[{'name':'bind-address','value':c['NODE0_IP']},
                                    {'name':'feature-gates','value':gates},
                                    {'name':'runtime-config','value':'certificates.k8s.io/v1beta1=true'}]}},
        {'apiVersion':'kubelet.config.k8s.io/v1beta1','kind':'KubeletConfiguration',
         'cgroupDriver':'systemd','featureGates':{'ClusterTrustBundleProjection':True,'PodCertificateRequest':True}},
        {'apiVersion':'kubeproxy.config.k8s.io/v1alpha1','kind':'KubeProxyConfiguration',
         'nodePortAddresses':['10.0.0.0/8','172.16.0.0/12','192.168.0.0/16']}
    ]
    content=yaml.safe_dump_all(docs)
    script = '''
[ "$(cat /var/lib/cloudlab-colocation/owner)" = colocation-cloudlab-v1 ]
if [ -f /etc/kubernetes/admin.conf ]; then
  kubectl --kubeconfig=/etc/kubernetes/admin.conf get --raw=/readyz
  echo 'Existing control-plane preserved'; exit 0
fi
[ ! -e /etc/kubernetes/manifests/kube-apiserver.yaml ] || { echo 'Partial init: inspect before recovery' >&2; exit 2; }
cat > /var/lib/cloudlab-colocation/kubeadm.yaml <<'KUBEADM_CONFIG'
''' + content + '''KUBEADM_CONFIG
kubeadm config validate --config /var/lib/cloudlab-colocation/kubeadm.yaml
kubeadm init --config /var/lib/cloudlab-colocation/kubeadm.yaml --skip-token-print
'''
    ssh(c,'node0',script,sudo=True)


def join(c):
    for i, node in enumerate(NODES[1:], 1):
        state = ssh(c, node, 'if [ -f /etc/kubernetes/kubelet.conf ]; then echo joined; else echo fresh; fi', capture=True, sudo=True).stdout.strip()
        if state == 'joined':
            # Require a record in OUR API before treating an existing worker as joined.
            d = json.loads(kube(c, ['get', 'node', node, '-o', 'json']))
            assert c[f'NODE{i}_IP'] in [a['address'] for a in d['status']['addresses']], 'worker identity differs'
            continue
        token = ssh(c, 'node0', 'kubeadm token create --ttl 15m --print-join-command', capture=True, sudo=True).stdout.strip()
        if not token.startswith('kubeadm join '):
            raise ValueError('Invalid join response')
        # Captured, never printed or saved. Passed only over encrypted stdin.
        ssh(c, node, '[ "$(cat /var/lib/cloudlab-colocation/owner)" = colocation-cloudlab-v1 ]\n' + token + ' --node-name ' + node + ' --cri-socket unix:///run/containerd/containerd.sock\n', sudo=True)


def cni(c, out):
    url = f"https://github.com/flannel-io/flannel/releases/download/{c['FLANNEL_VERSION']}/kube-flannel.yml"
    command = ['curl', '-fsSL', '--max-time', '60', url]
    delivery = 'controller'
    try:
        data = run(command, capture_output=True).stdout
    except subprocess.CalledProcessError:
        # A workstation may lose its Internet proxy after reboot. Retrieve the
        # exact same pinned HTTPS URL via node0; never downgrade TLS or versions.
        print('Local Flannel download failed; retrying the same official URL via node0', flush=True)
        data = ssh(c, 'node0', shlex.join(command), capture=True).stdout
        delivery = 'node0'
    (out / 'flannel-source.json').write_text(json.dumps({
        'url': url, 'delivery': delivery,
        'upstream_sha256': hashlib.sha256(data.encode()).hexdigest(),
    }, indent=2) + '\n')
    import yaml
    docs = list(yaml.safe_load_all(data))
    for d in docs:
        if d.get('kind') == 'ConfigMap' and d['metadata']['name'] == 'kube-flannel-cfg':
            net = json.loads(d['data']['net-conf.json'])
            net.update(Network=c['POD_CIDR'], Backend={'Type': 'host-gw'})
            d['data']['net-conf.json'] = json.dumps(net)
        if d.get('kind') == 'DaemonSet':
            containers = d['spec']['template']['spec']['containers']
            flannel = next(x for x in containers if x['name'] == 'kube-flannel')
            flannel.setdefault('env', []).append({'name': 'NODE_IP', 'valueFrom': {'fieldRef': {'fieldPath': 'status.hostIP'}}})
            flannel['args'].append('--iface=$(NODE_IP)')
    rendered = yaml.safe_dump_all(docs)
    (out / 'flannel.yaml').write_text(rendered)
    # Refuse to overwrite a different CNI/config, including an earlier managed version.
    current = kube(c, ['get', 'cm', '-n', 'kube-flannel', 'kube-flannel-cfg', '--ignore-not-found', '-o', 'json'])
    if current.strip():
        old = json.loads(json.loads(current)['data']['net-conf.json'])
        if old.get('Backend', {}).get('Type') != 'host-gw' or old.get('Network') != c['POD_CIDR']:
            raise ValueError('Existing CNI differs; review before changing live networking')
    print(kube(c, ['apply', '-f', '-'], rendered))
    print(kube(c, ['rollout', 'status', '-n', 'kube-flannel', 'ds/kube-flannel-ds', '--timeout=300s']))
    for i, node in enumerate(NODES):
        print(kube(c, ['label', 'node', node, f'cloudlab-node={node}', '--overwrite']))
        ssh(c, node, 'cat /var/lib/cloudlab-colocation/versions.txt', capture=True, sudo=True)


def probe_namespace(out):
    # tempfile suffixes may contain underscores, which Kubernetes DNS labels reject.
    return 'cl-verify-' + hashlib.sha256(str(out).encode()).hexdigest()[:12]


def verify(c, out):
    print(kube(c, ['wait', '--for=condition=Ready', 'nodes', '--all', '--timeout=300s']))
    d = json.loads(kube(c, ['get', 'nodes', '-o', 'json']))
    assert {n['metadata']['name'] for n in d['items']} == set(NODES), 'Cluster membership differs from configured topology'
    for i, node in enumerate(NODES):
        n = next(x for x in d['items'] if x['metadata']['name'] == node)
        assert c[f'NODE{i}_IP'] in [x['address'] for x in n['status']['addresses'] if x['type'] == 'InternalIP']
    print(kube(c, ['rollout', 'status', '-n', 'kube-system', 'deployment/coredns', '--timeout=300s']))
    for args, name in [(['get','nodes','-o','wide'],'nodes.txt'), (['get','pods','-A','-o','wide'],'pods.txt'), (['cluster-info'],'cluster-info.txt')]:
        data = kube(c, args); (out/name).write_text(data); print(data)
    preflight(c, out)
    for node in NODES:
        v = ssh(c, node, 'cat /var/lib/cloudlab-colocation/versions.txt', capture=True, sudo=True).stdout
        (out / f'{node}-versions.txt').write_text(v)
    # Unique owned namespace; intentionally kept for evidence, no automatic deletion.
    ns = probe_namespace(out)
    print(kube(c, ['create', 'namespace', ns]))
    import yaml
    docs = []
    for node in NODES[1:]:
        docs.append({'apiVersion':'v1','kind':'Pod','metadata':{'name':node,'namespace':ns},'spec':{
            'restartPolicy':'Never','activeDeadlineSeconds':600,'nodeSelector':{'cloudlab-node':node},'containers':[{'name':'probe','image':'busybox:1.37.0','command':['sh','-c','mkdir -p /tmp/www; echo cloudlab-network-ok > /tmp/www/index.html; httpd -h /tmp/www -p 8080; sleep 600'],
            'resources':{'requests':{'cpu':'10m','memory':'16Mi'},'limits':{'cpu':'100m','memory':'64Mi'}},
            'readinessProbe':{'tcpSocket':{'port':8080}}}]}})
    print(kube(c,['apply','-f','-'],yaml.safe_dump_all(docs)))
    print(kube(c,['wait','-n',ns,'pod','--all','--for=condition=Ready','--timeout=180s']))
    logs=[]
    for src in NODES[1:]:
        for dst in NODES[1:]:
            if src == dst:
                continue
            ip=json.loads(kube(c,['get','pod','-n',ns,dst,'-o','json']))['status']['podIP']
            for command in [['nslookup','kubernetes.default.svc.cluster.local'],['ping','-c','5',ip],['wget','-O','/dev/null',f'http://{ip}:8080']]:
                logs.append(f'{src} -> {dst}: {command}\n'+kube(c,['exec','-n',ns,src,'--',*command]))
    (out/'pod-network.txt').write_text('\n'.join(logs))
    (out/'probe-namespace.txt').write_text(ns+'\n')
    if c.get('VERIFY_CLEANUP') == 'yes':
        kube(c, ['delete', 'namespace', ns, '--wait=true', '--timeout=90s'])
        (out/'probe-cleaned.txt').write_text(ns+'\n')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('step', choices=['check','prepare','install','init','join','cni','verify','deploy'])
    parser.add_argument('--config')
    a = parser.parse_args()
    c = config(a.config)
    out = result_dir(a.step)
    print(f'Evidence: {out}', flush=True)
    steps = ['check','prepare','install','init','join','cni','verify'] if a.step=='deploy' else [a.step]
    for step in steps:
        print(f'Step {step}', flush=True)
        if step=='check': preflight(c,out); network_guard(c)
        elif step in ('prepare','install'):
            # Audit every target before mutating any one target.
            network_guard(c)
            for n in NODES: ownership(c,n)
            for n in NODES: (prepare if step=='prepare' else install)(c,n)
        elif step=='init':
            assert c.get('K8S_NETWORK_APPROVED')=='yes', 'Kubernetes networking approval required (see README)'
            init(c)
        elif step=='join': join(c)
        elif step=='cni':
            assert c.get('K8S_NETWORK_APPROVED')=='yes', 'Kubernetes networking approval required (see README)'
            cni(c,out)
        else: verify(c,out)
        network_guard(c)
    (out/'SUCCESS').write_text('Completed '+','.join(steps)+'\n')


if __name__ == '__main__':
    try:
        main()
    except (ValueError, AssertionError, subprocess.CalledProcessError) as e:
        # CalledProcessError.cmd may contain privileged/token commands; never dump it.
        print(f'ERROR: {e if not isinstance(e, subprocess.CalledProcessError) else "command failed rc="+str(e.returncode)+"; "+(e.stderr or "inspect step output")}',file=sys.stderr)
        sys.exit(1)
