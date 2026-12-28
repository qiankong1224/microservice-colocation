"""Owned AX resources for coordinated experiments on node0; no network shaping.

Pool resizing requires an explicitly coordinated idle cluster. A Kubernetes lock
serializes these tools; it cannot exclude other users or older AX clients.
"""
import contextlib
import ipaddress
import json
import os
from pathlib import Path
import socket
import subprocess
import time
import urllib.request
import uuid

AX = '/var/lib/cloudlab-colocation/agent-executor/bin/ax'
IMAGE = ('docker.io/library/python:3.12-slim@sha256:'
         '5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016')
HERE = Path(__file__).resolve().parent
POOLS = ('ax-workers', 'cloudlab-node2')
LOCK = 'colocation-experiment-lock'


class CommandFailed(RuntimeError):
    def __init__(self,args,output):
        # Keep only a classifier, never stderr, provider output, or stdin.
        self.temporary_worker_capacity = 'no worker has room for the actor' in output.lower()
        super().__init__('command failed: '+' '.join(args[:5]))


def command(args, *, data=None, timeout=120):
    # Never put stdin (which can contain a credential) in exception messages.
    p = subprocess.run(args, input=data, stdin=subprocess.DEVNULL if data is None else None,
                       capture_output=True, text=True,
                       timeout=timeout, env={**os.environ, 'AX_SERVER': '', 'KUBECONFIG': '/etc/kubernetes/admin.conf'})
    if p.returncode:
        raise CommandFailed(args,(p.stderr or '')+'\n'+(p.stdout or ''))
    return p.stdout


def pool_counts(layout, actor_count=2):
    if layout not in ('local', 'split'):
        raise ValueError('unknown layout')
    if actor_count not in (2, 4, 9):
        raise ValueError('Only bounded two/four/nine actor experiments supported')
    return (actor_count, 0) if layout == 'local' else ((actor_count+1)//2, actor_count//2)


def add_arguments(parser):
    parser.add_argument('--context', required=True, help='explicit Kubernetes context on node0')
    parser.add_argument('--exclusive-pools', action='store_true',
                        help='acknowledge coordination for idle, exclusive worker-pool use')
    parser.add_argument('--layout', required=True, choices=('local', 'split'))
    parser.add_argument('--outdir', type=Path, required=True)


class Session:
    def __init__(self, args):
        if not args.exclusive_pools:
            raise ValueError('Pool resizing requires --exclusive-pools after coordinating an idle cluster')
        self.id = 'coloc-' + uuid.uuid4().hex[:12]
        self.ns = self.id
        self.gateway = self.id + '-gw'
        self.args = args
        slots = getattr(args, 'node_slots', None)
        if slots is not None:
            expected = {f'node{i}': (1 if i == 1 else 2) for i in range(1, 6)}
            if slots != expected or args.layout != 'split' or getattr(args, 'actor_count', None) != 9:
                raise ValueError('Six-node E1 requires the frozen 1+2+2+2+2 nine-actor capacity')
            self.expected_nodes = {'node0', *slots}
            self.pool_nodes = {n: ('ax-workers' if n == 'node1' else 'cloudlab-'+n) for n in slots}
            self.desired_counts = {self.pool_nodes[n]: slots[n] for n in slots}
        else:
            self.expected_nodes = {'node0', 'node1', 'node2'}
            self.pool_nodes = {'node1': POOLS[0], 'node2': POOLS[1]}
            self.desired_counts = dict(zip(POOLS, pool_counts(args.layout, getattr(args, 'actor_count', 2))))
        self.out = args.outdir / self.id
        self.out.mkdir(mode=0o700, parents=True, exist_ok=False)
        self.kubectl = ['kubectl', '--kubeconfig=/etc/kubernetes/admin.conf', '--context', args.context]
        self.axcli = [AX, '--context', args.context, '--namespace', 'ax-system', '--atespace', 'default']
        self.tasks = []
        self.allowed_templates = set()
        self.credential_tasks = set()
        self.native_manager = None
        self.snapshots = {}
        self.changed = []
        self.forward = None
        self.locked = self.namespace_created = self.gateway_created = False
        self.audit = {'run_id': self.id, 'context': args.context, 'layout': args.layout,
                      'status': 'starting', 'desired_pool_counts': self.desired_counts,
                      'pool_snapshots': self.snapshots, 'owned_tasks': self.tasks,
                      'relay_namespace': self.ns, 'gateway': self.gateway}

    def save(self):
        (self.out / 'session.json').write_text(json.dumps(self.audit, indent=2) + '\n')

    def kc(self, *args, **kwargs):
        return command(self.kubectl + list(args), **kwargs)

    def ax(self, *args, **kwargs):
        started = time.monotonic()
        error = None
        try:
            return command(self.axcli + list(args), **kwargs)
        except BaseException as exc:
            error = type(exc).__name__
            raise
        finally:
            if getattr(self.args, 'lifecycle_timing', False):
                self.audit.setdefault('ax_operation_timings', []).append({
                    'operation': args[0] if args else '',
                    'duration_ms': (time.monotonic()-started)*1000, 'error_type': error})
                self.save()

    def apply(self, obj, create=False):
        return self.kc('create' if create else 'apply', '-f', '-', data=json.dumps(obj))

    def assert_idle(self):
        lines = self.ax('get', 'tasks').strip().splitlines()
        if not lines or lines[0].split()[:2] != ['NAME', 'ATESPACE']:
            raise RuntimeError('Unrecognised task listing; refusing pool changes')
        foreign = [r for r in lines[1:] if r.split() and r.split()[0] not in self.tasks]
        if foreign:
            raise RuntimeError('Other AX tasks exist; coordinate capacity, never delete them automatically')

    def start_forward(self):
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            port = s.getsockname()[1]
        self.forward_log = (self.out / 'forward.log').open('w')
        self.forward = subprocess.Popen(self.kubectl + ['-n', 'ax-system', 'port-forward',
            '--address=127.0.0.1', 'svc/ax-server', f'{port}:8080'],
            stdin=subprocess.DEVNULL, stdout=self.forward_log, stderr=subprocess.STDOUT)
        self.axcli += ['--server', f'http://127.0.0.1:{port}']
        self.audit['local_ax_server'] = f'http://127.0.0.1:{port}'
        for _ in range(30):
            if self.forward.poll() is not None:
                break
            try:
                with urllib.request.urlopen(f'http://127.0.0.1:{port}/healthz', timeout=1) as r:
                    if r.status == 200:
                        return
            except OSError:
                time.sleep(.3)
        raise RuntimeError('Owned AX port-forward failed; see forward.log')

    def __enter__(self):
        try:
            # Require the expected three RFC1918 nodes. This only reads addresses.
            nodes = json.loads(self.kc('get', 'nodes', '-o', 'json'))['items']
            if {n['metadata']['name'] for n in nodes} != self.expected_nodes:
                raise RuntimeError('Node membership differs from the explicit experiment topology')
            private = [ipaddress.ip_network(x) for x in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16')]
            for n in nodes:
                ips = [a['address'] for a in n['status']['addresses'] if a['type'] == 'InternalIP']
                if not ips or any(not any(ipaddress.ip_address(ip) in net for net in private) for ip in ips):
                    raise RuntimeError('Expected RFC1918 InternalIP on every node')
            self.apply({'apiVersion': 'v1', 'kind': 'ConfigMap',
                'metadata': {'name': LOCK, 'namespace': 'ax-system'},
                'data': {'run_id': self.id, 'recovery_dir': str(self.out)}}, create=True)
            self.locked = True
            self.start_forward()
            self.assert_idle()
            for node, name in self.pool_nodes.items():
                obj = json.loads(self.kc('-n', 'ate-workers', 'get', 'workerpool', name, '-o', 'json'))
                if obj['spec']['template'].get('nodeSelector') != {'cloudlab-node': node}:
                    raise RuntimeError('Pool selector differs from expected physical node: ' + name)
                self.snapshots[name] = {'uid': obj['metadata']['uid'],
                                        'replicas': obj['spec'].get('replicas', 1)}
            self.save()  # durable original replicas before the first mutation
            for name, count in self.desired_counts.items():
                self.changed.append((name, count))  # also restore an uncertain partial failure
                self.kc('-n', 'ate-workers', 'patch', 'workerpool', name, '--type=merge',
                        '-p', json.dumps({'spec': {'replicas': count}}))
            expected = {node: self.desired_counts[pool] for node, pool in self.pool_nodes.items() if self.desired_counts[pool]}
            for _ in range(80):
                pods = json.loads(self.kc('-n', 'ate-workers', 'get', 'pods', '-o', 'json'))['items']
                live = [p for p in pods if not p['metadata'].get('deletionTimestamp')]
                counts = {}
                for p in live:
                    if any(c['type'] == 'Ready' and c['status'] == 'True' for c in p['status'].get('conditions', [])):
                        node = p['spec'].get('nodeName')
                        counts[node] = counts.get(node, 0) + 1
                if counts == expected and len(live) == sum(expected.values()):
                    break
                time.sleep(2)
            else:
                raise RuntimeError('Workers did not converge; no worker reset will be attempted')
            self.audit['status'] = 'ready'
            self.save()
            return self
        except BaseException:
            self.__exit__(*__import__('sys').exc_info())
            raise

    def relay(self, real=False, api_host="api.deepseek.com"):
        self.apply({'apiVersion': 'v1', 'kind': 'Namespace',
                    'metadata': {'name': self.ns, 'labels': {'cloudlab-owner': 'colocation'}}}, create=True)
        self.namespace_created = True
        self.apply({'apiVersion': 'v1', 'kind': 'ConfigMap',
            'metadata': {'name': 'relay-src', 'namespace': self.ns},
            'data': {'relay.py': (HERE / 'relay.py').read_text()}})
        self.apply({'apiVersion': 'apps/v1', 'kind': 'Deployment',
            'metadata': {'name': 'relay', 'namespace': self.ns}, 'spec': {'replicas': 1,
                'selector': {'matchLabels': {'app': 'relay'}}, 'template': {
                    'metadata': {'labels': {'app': 'relay'}}, 'spec': {
                        'nodeSelector': {'cloudlab-node': 'node1'},
                        'containers': [{'name': 'relay', 'image': IMAGE,
                            'command': ['python3', '/src/relay.py'],
                            'resources': {'requests': {'cpu': '100m', 'memory': '64Mi'},
                                          'limits': {'memory': '256Mi'}},
                            'readinessProbe': {'httpGet': {'path': '/stats', 'port': 8080}},
                            'volumeMounts': [{'name': 'src', 'mountPath': '/src', 'readOnly': True}]}],
                        'volumes': [{'name': 'src', 'configMap': {'name': 'relay-src'}}]}}}})
        self.apply({'apiVersion': 'v1', 'kind': 'Service',
            'metadata': {'name': 'relay', 'namespace': self.ns},
            'spec': {'selector': {'app': 'relay'}, 'ports': [{'port': 80, 'targetPort': 8080}]}})
        self.kc('-n', self.ns, 'rollout', 'status', 'deploy/relay', '--timeout=180s', timeout=190)
        host = f'relay.{self.ns}.svc.cluster.local'
        egress = [{'http': {'hostnames': [host]}}]
        if real:
            if api_host not in ('api.deepseek.com','api.wokey.ai'):
                raise ValueError('Model Gateway hostname must match explicitly supported provider')
            egress.append({'https': {'hostnames': [api_host]}})
        # Register before apply, so an uncertain command result is still cleaned.
        self.gateway_created = True
        self.ax('apply', '-f', '-', data=json.dumps({'apiVersion': 'ax.io/v1alpha1', 'kind': 'Gateway',
            'metadata': {'name': self.gateway, 'atespace': 'default'}, 'spec': {'egress': egress}}))
        return 'http://' + host

    def task(self, suffix, gateway=False, template=None):
        if template is not None and template not in self.allowed_templates:
            raise ValueError('Refuse an unowned/unverified ActorTemplate')
        profile = ({'ate_template':{'name':template,'atespace':'default'}} if template else
                   {'image':IMAGE,'resources':{'limits':{'cpu':'500m','memory':'512Mi'}}})
        name = self.id + '-' + suffix
        if name in self.tasks:
            raise ValueError('Task suffix reused')
        self.tasks.append(name)
        self.save()
        self.ax('apply', '-f', '-', data=json.dumps({'apiVersion': 'ax.io/v1alpha1', 'kind': 'Task',
            'metadata': {'name': name, 'atespace': 'default'}, 'spec': {
                'profile': profile,
                'commands': ['sh', '-c', 'sleep 900'], 'debug': True,
                **({'gateway': {'name': self.gateway}} if gateway else {})}}))
        self.resume_owned(name)
        return name

    def resume_owned(self,name):
        """Wait for asynchronous worker bookkeeping only before workflow start.

        Never retry model calls, tool work, permission errors, or unknown errors;
        never change capacity or reset a worker to make an actor fit.
        """
        if name not in self.tasks:raise ValueError('Refuse resume of unowned task')
        deadline=time.monotonic()+30
        attempt=0
        while True:
            try:
                self.ax('resume','task',name)
                return
            except CommandFailed as exc:
                if not exc.temporary_worker_capacity or time.monotonic()>=deadline:raise
                attempt+=1
                self.audit.setdefault('startup_capacity_waits',[]).append({'task':name,'attempt':attempt,'wait_seconds':1})
                self.save()
                time.sleep(1)

    def upload(self, task, filename, text, private=False):
        # SSH stdin is forwarded by AX v0.4.0-rc.1; credentials never enter argv/source.
        if filename not in ('agent_llm.py', 'dk', 'stage.py', 'input.txt', 'task7_data.py',
                            'task7_tools.py', 'task7_agent.py', 'task7_request.json',
                            'task8_scale.py','task8_scale_agent.py','scale_request.json'):
            raise ValueError('Unsupported upload filename')
        if task not in self.tasks:
            raise ValueError('Refuse upload to an unowned task')
        if filename=='dk':
            self.credential_tasks.add(task)  # include an uncertain partial transfer in cleanup
        self.ax('ssh', task, '--', 'sh', '-c',
                f'umask 077; cat > /tmp/{filename}', data=text)

    def release(self, name):
        if name not in self.tasks:
            raise ValueError('Refuse cleanup of unowned task')
        if name in self.credential_tasks:
            self.ax('ssh', name, '--', 'rm', '-f', '/tmp/dk')
            self.credential_tasks.remove(name)
        self.ax('suspend', 'task', name)
        self.ax('delete', 'task', name)
        self.tasks.remove(name)

    def __exit__(self, typ, value, tb):
        cleanup_started = time.monotonic()
        errors = []
        for name in list(reversed(self.tasks)):
            try:
                self.release(name)
            except Exception:
                errors.append('task cleanup failed: ' + name)
        if self.native_manager is not None and self.tasks:
            errors.append('native template cleanup blocked until owned tasks are removed')
        elif self.native_manager is not None:
            try:
                self.native_manager.close()
            except Exception:
                errors.append('owned native template cleanup failed')
        # Do not resize away actors if tasks cannot be cleaned or another user arrived.
        try:
            if self.changed:
                if self.tasks:
                    raise RuntimeError('Owned tasks remain')
                self.assert_idle()
                for name, desired in reversed(self.changed):
                    try:
                        obj = json.loads(self.kc('-n', 'ate-workers', 'get', 'workerpool', name, '-o', 'json'))
                        old = self.snapshots[name]
                        if obj['metadata']['uid'] != old['uid'] or obj['spec'].get('replicas', 1) not in (desired, old['replicas']):
                            raise RuntimeError('Concurrent pool change')
                        self.kc('-n', 'ate-workers', 'patch', 'workerpool', name, '--type=merge',
                                '-p', json.dumps({'spec': {'replicas': old['replicas']}}))
                    except Exception:
                        errors.append('pool restore failed: ' + name)
        except Exception:
            errors.append('pool restoration blocked; inspect recovery record')
        for owned, cleanup in (
            (self.gateway_created, lambda: self.ax('delete', 'gateway', self.gateway)),
            (self.namespace_created, lambda: self.kc('delete', 'namespace', self.ns, '--wait=false')),
        ):
            if owned:
                try:
                    cleanup()
                except Exception:
                    errors.append('owned relay/gateway cleanup failed')
        if self.forward:
            self.forward.terminate()
            try:
                self.forward.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.forward.kill(); self.forward.wait()
            self.forward_log.close()
        # Keep the lock if anything failed, so a later run cannot silently overwrite state.
        if self.locked and not errors:
            try:
                lock = json.loads(self.kc('-n', 'ax-system', 'get', 'configmap', LOCK, '-o', 'json'))
                if lock.get('data', {}).get('run_id') != self.id:
                    raise RuntimeError('Cluster lock ownership changed')
                self.kc('-n', 'ax-system', 'delete', 'configmap', LOCK)
            except Exception:
                errors.append('cluster lock removal failed')
        self.audit.update(status='cleanup_failed' if errors else ('failed' if typ else 'finished'),
                          cleanup_errors=errors)
        if getattr(self.args, 'lifecycle_timing', False):
            self.audit['cleanup_ms'] = (time.monotonic()-cleanup_started)*1000
        self.save()
        if errors:
            raise RuntimeError('; '.join(errors) + '; recovery: ' + str(self.out)) from value
        return False


@contextlib.contextmanager
def terminate_on_signal():
    import signal
    def stop(signum, frame):
        raise SystemExit(128 + signum)
    previous = signal.signal(signal.SIGTERM, stop)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)
