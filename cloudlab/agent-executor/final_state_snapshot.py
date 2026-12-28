"""Read-only final-state snapshot for the nine-agent placement campaign.

Used by ``task8_scale_repeat.snapshot()``, which execs everything before the
literal output-writer marker below and reads the resulting ``report``. That
caller injects the already-parsed ``CONFIG`` (nodes.env dict) and ``BASELINE``
(network-before.json dict) into the namespace, so this script is bound to the
current lease's config and baseline rather than hardcoding the previous
experiment's paths or the physical private-NIC name. The trailing standalone
writer after that marker is stripped by the caller; the campaign path performs
no writes.

Run standalone (manual verification)::

    STATE_DIR=cloudlab/.state/<experiment> \
        python3 cloudlab/agent-executor/final_state_snapshot.py

``STATE_DIR`` must contain ``nodes.env``, ``controller-root``, and the
controller-root's ``.state/network-before.json`` baseline.
"""
import datetime as dt
import hashlib
import json
import os
import shlex
import sys
from pathlib import Path


def _repo_root():
    candidate = Path(__file__).resolve()
    for parent in (candidate, *candidate.parents):
        if (parent / 'cloudlab' / 'scripts' / 'cluster.py').is_file():
            return parent
    raise ValueError('repository root not found')


repo = _repo_root()
sys.path.insert(0, str(repo / 'cloudlab' / 'scripts'))
import cluster as cl


def _load_inputs():
    """Prefer injected dicts; fall back to a STATE_DIR for standalone use."""
    c = globals().get('CONFIG')
    baseline = globals().get('BASELINE')
    if c is not None and baseline is not None:
        return c, baseline
    state_dir = Path(os.environ.get('STATE_DIR', repo / 'cloudlab' / '.state' / 'task8-scale-20261208'))
    c = cl.config(state_dir / 'nodes.env')
    cl.ROOT = Path((state_dir / 'controller-root').read_text().strip())
    baseline = json.loads((cl.ROOT / '.state' / 'network-before.json').read_text())
    return c, baseline


def _peer_ip(c, node):
    peer = 'node2' if node == 'node1' else 'node1'
    return c['NODE' + str(cl.NODES.index(peer)) + '_IP']


def _private_interface(c, node):
    peer_ip = _peer_ip(c, node)
    script = f'''import json,subprocess
route=json.loads(subprocess.check_output(['ip','-j','route','get','{peer_ip}']))[0]
public={{x['dev'] for x in json.loads(subprocess.check_output(['ip','-j','route','show','default']))}}
dev=route['dev'];assert dev not in public,'private NIC must not be the default-route interface'
print(json.dumps({{'dev':dev}}))
'''
    return json.loads(cl.ssh(c, node, 'python3 -c ' + shlex.quote(script), capture=True, sudo=True).stdout)['dev']


def _current_network(c, baseline):
    """Mirror cluster.network_guard against an injected baseline (no disk write)."""
    current = {}
    for node in cl.NODES:
        raw = cl.ssh(c, node, 'ip -j address; ip -j route show default', capture=True).stdout.splitlines()
        interfaces, routes = map(json.loads, raw)
        wanted = set(baseline[node]['addresses'])
        addresses = {i['ifname']: sorted((a['family'], a['local'], a['prefixlen']) for a in i.get('addr_info', []))
                     for i in interfaces if i['ifname'] in wanted}
        current[node] = {'addresses': addresses,
                         'default': [{k: r.get(k) for k in ('dst', 'gateway', 'dev', 'prefsrc')} for r in routes]}
    current = json.loads(json.dumps(current))
    assert current == baseline, 'Original interface addresses/default route changed; STOP for inspection'
    return current


def _final_state_script(expected_pools=None):
    code = '''import json,subprocess,socket,time,urllib.request
from pathlib import Path
kc=['kubectl','--kubeconfig=/etc/kubernetes/admin.conf','--context','kubernetes-admin@kubernetes']
with socket.socket() as s:s.bind(('127.0.0.1',0));port=s.getsockname()[1]
p=subprocess.Popen(kc+['-n','ax-system','port-forward','--address=127.0.0.1','svc/ax-server',str(port)+':8080'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
try:
 for _ in range(30):
  try:
   with urllib.request.urlopen('http://127.0.0.1:'+str(port)+'/healthz',timeout=1) as r:assert r.status==200
   break
  except OSError:time.sleep(.2)
 else:raise RuntimeError('Read-only health forward failed')
 ax=['/var/lib/cloudlab-colocation/agent-executor/bin/ax','--context','kubernetes-admin@kubernetes','--server','http://127.0.0.1:'+str(port),'--atespace','default']
 tasks=subprocess.check_output(ax+['get','tasks'],text=True).strip().splitlines()
 gateways=subprocess.check_output(ax+['get','gateways'],text=True).strip().splitlines()
 pools=json.loads(subprocess.check_output(kc+['-n','ate-workers','get','workerpools','-o','json']))['items']
 lock=subprocess.check_output(kc+['-n','ax-system','get','cm','colocation-experiment-lock','--ignore-not-found','-o','name'],text=True)
 credentials=Path('/var/lib/cloudlab-colocation/credentials')
 states={'active_or_suspended_ax_tasks':len(tasks)-1,'remaining_gateways':len(gateways)-1,'worker_replicas':{x['metadata']['name']:x['spec']['replicas'] for x in pools},'experiment_lock_present':bool(lock.strip()),'controller_credential_present':(credentials/'task7-api-key').exists(),'credential_directory_mode':oct(credentials.stat().st_mode&0o777),'credential_directory_empty':not any(credentials.iterdir())}
 assert states['active_or_suspended_ax_tasks']==states['remaining_gateways']==0
 assert states['worker_replicas']=={'ax-workers':1,'cloudlab-node2':1}
 assert not states['experiment_lock_present'] and not states['controller_credential_present']
 assert all('cloudlab-colocation-node' not in x['metadata'].get('labels',{}) for x in pools)
 jobs=json.loads(subprocess.check_output(kc+['-n','ax-system','get','jobs','-l','cloudlab-owner=colocation','-o','json']))['items']
 assert not jobs,'Owned native helper job remains'
 states['native_pool_labels_absent']=True
 states['owned_helper_jobs_remaining']=len(jobs)
 assert states['credential_directory_empty'] and states['credential_directory_mode']=='0o700'
 print(json.dumps(states))
finally:p.terminate();p.wait(timeout=5)
'''
    if expected_pools is not None:
        code = code.replace("{'ax-workers':1,'cloudlab-node2':1}", repr(expected_pools))
    return code


def build_report(c, baseline):
    current = _current_network(c, baseline)
    report = {'verified_at_utc': dt.datetime.now(dt.timezone.utc).isoformat(),
              'task': 'Task8 nine-agent extension',
              'original_addresses_and_default_routes_unchanged': baseline == current,
              'baseline_sha256': hashlib.sha256(json.dumps(baseline, sort_keys=True).encode()).hexdigest(),
              'current_sha256': hashlib.sha256(json.dumps(current, sort_keys=True).encode()).hexdigest(),
              'private_qdisc_roots': {},
              'private_interfaces': {}}
    for node in cl.NODES[1:]:
        dev = _private_interface(c, node)
        q = json.loads(cl.ssh(c, node, f'tc -j qdisc show dev {dev}', capture=True, sudo=True).stdout)
        roots = [x['kind'] for x in q if x.get('root')]
        assert roots == ['mq'] and all(x['kind'] != 'netem' for x in q)
        report['private_qdisc_roots'][node] = roots
        report['private_interfaces'][node] = dev
    pools = {('ax-workers' if n=='node1' else 'cloudlab-'+n):1 for n in cl.NODES[1:]}
    report['final_state'] = json.loads(
        cl.ssh(c, 'node0', 'python3 -c ' + shlex.quote(_final_state_script(pools)), capture=True, sudo=True).stdout)
    return report


CONFIG, BASELINE = _load_inputs()
report = build_report(CONFIG, BASELINE)

# Standalone output writer; task8_scale_repeat.snapshot() partitions at the
# output marker on the next line and discards it, leaving no files behind.
out=repo/'cloudlab/results/final-state.json';out.parent.mkdir(parents=True,exist_ok=True);out.write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps(report, indent=2))
