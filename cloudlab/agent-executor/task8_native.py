"""Owned, native ActorTemplates executed via a short-lived authenticated Job.

No new credentials are extracted: the helper uses the existing AX service
account and a 10-minute projected token, with the same cluster trust bundle.
Worker selection uses temporarily labelled pool metadata. The original labels
are saved and restored; no worker Pod specification or upstream source changes.
"""
import copy
import json
import time

from ax_runtime import IMAGE

HELPER_DIRECTORY = '/var/lib/cloudlab-colocation/task8-helper'
POOL_LABEL = 'cloudlab-colocation-node'
POOL_NAMES = {'node1':'ax-workers','node2':'cloudlab-node2'}


def helper_job(run_id, action, server_spec, nodes=('node1', 'node2')):
    import re
    if not re.fullmatch(r'coloc-[0-9a-f]{12}',run_id) or action not in ('create','delete'):
        raise ValueError('Only owned native template operations are supported')
    if tuple(nodes) not in (('node1','node2'), ('node1','node2','node3','node4','node5')):
        raise ValueError('Explicit two/five worker template set required')
    if server_spec.get('serviceAccountName') != 'ax-server':
        raise ValueError('Unexpected AX service account')
    source_volumes = {v['name']:v for v in server_spec.get('volumes',[])}
    names = ('ate-token','servicedns-ca')
    if not all(n in source_volumes and 'projected' in source_volumes[n] for n in names):
        raise ValueError('Expected projected Substrate identity and trust volumes')
    volumes = [copy.deepcopy(source_volumes[n]) for n in names]
    tokens = volumes[0]['projected']['sources']
    if len(tokens) != 1 or tokens[0].get('serviceAccountToken',{}).get('audience') != 'api.ate-system.svc':
        raise ValueError('Unexpected Substrate token audience')
    tokens[0]['serviceAccountToken']['expirationSeconds'] = 600
    volumes.append({'name':'helper','hostPath':{'path':HELPER_DIRECTORY,'type':'Directory'}})
    name = run_id+'-native-'+action
    return {'apiVersion':'batch/v1','kind':'Job',
        'metadata':{'name':name,'namespace':'ax-system','labels':{'cloudlab-owner':'colocation','cloudlab-run':run_id}},
        'spec':{'backoffLimit':0,'activeDeadlineSeconds':90,'ttlSecondsAfterFinished':600,
            'template':{'metadata':{'labels':{'cloudlab-owner':'colocation','cloudlab-run':run_id}},
                'spec':{'serviceAccountName':'ax-server','automountServiceAccountToken':False,
                    'restartPolicy':'Never','nodeSelector':{'cloudlab-node':'node1'},'volumes':volumes,
                    'containers':[{'name':'helper','image':IMAGE,'imagePullPolicy':'IfNotPresent',
                        'command':['/helper/placement-helper','--action',action,'--run-id',run_id,'--nodes',','.join(nodes)],
                        'securityContext':{'runAsUser':0,'allowPrivilegeEscalation':False,'readOnlyRootFilesystem':True},
                        'resources':{'requests':{'cpu':'25m','memory':'32Mi'},'limits':{'cpu':'500m','memory':'128Mi'}},
                        'volumeMounts':[{'name':'helper','mountPath':'/helper','readOnly':True},
                            {'name':'ate-token','mountPath':'/var/run/secrets/ateapi','readOnly':True},
                            {'name':'servicedns-ca','mountPath':'/run/servicedns-ca','readOnly':True}]}]}}}}


class NativeTemplates:
    def __init__(self, session):
        self.session=session
        self.created=False
        self.jobs=[]
        self.labels=[]
        pools = getattr(session, 'pool_nodes', None)
        self.pool_names = pools if isinstance(pools, dict) else POOL_NAMES

    def _job(self, action):
        s=self.session
        deployment=json.loads(s.kc('-n','ax-system','get','deployment','ax-server','-o','json'))
        job=helper_job(s.id,action,deployment['spec']['template']['spec'],tuple(self.pool_names))
        name=job['metadata']['name']
        self.jobs.append(name)
        s.apply(job,create=True)
        try:
            for _ in range(90):
                obj=json.loads(s.kc('-n','ax-system','get','job',name,'-o','json'))
                status=obj.get('status',{})
                if status.get('succeeded') or status.get('failed'):
                    break
                time.sleep(1)
            else:
                raise TimeoutError('Native helper Job did not complete')
            log=s.kc('-n','ax-system','logs','job/'+name)
            (s.out/('native-'+action+'.log')).write_text(log)
            if not status.get('succeeded'):
                raise RuntimeError('Native helper failed; see native-'+action+'.log')
            records=[json.loads(line) for line in log.splitlines() if line.startswith('{')]
            expected={s.id+'-'+n for n in self.pool_names}
            if {r.get('name') for r in records}!=expected or len(records)!=len(expected):
                raise ValueError('Incomplete native template evidence')
            return records
        finally:
            # Always address exactly this owned Job, never a broad selector/delete.
            s.kc('-n','ax-system','delete','job',name,'--wait=true','--timeout=30s')
            self.jobs.remove(name)

    def start(self):
        for node,pool in self.pool_names.items():
            obj=json.loads(self.session.kc('-n','ate-workers','get','workerpool',pool,'-o','json'))
            old=obj['metadata'].get('labels',{}).get(POOL_LABEL)
            if obj['metadata']['uid']!=self.session.snapshots[pool]['uid'] or old not in (None,node):
                raise ValueError('Unmanaged/conflicting pool label; refuse takeover')
            self.labels.append({'pool':pool,'node':node,'old':old,'uid':obj['metadata']['uid']})
            self.session.audit['native_pool_label_snapshots']=copy.deepcopy(self.labels)
            self.session.save()
            self.session.kc('-n','ate-workers','label','workerpool',pool,POOL_LABEL+'='+node,'--overwrite')
        self.created=True  # a partial failed create must also be cleaned
        evidence=self._job('create')
        self.session.allowed_templates.update(r['name'] for r in evidence)
        self.session.audit['native_templates']=evidence
        self.session.save()

    def close(self):
        errors=[]
        if self.created:
            try:
                self._job('delete')
                self.created=False
            except Exception:
                errors.append('template deletion failed')
        for entry in reversed(self.labels):
            try:
                obj=json.loads(self.session.kc('-n','ate-workers','get','workerpool',entry['pool'],'-o','json'))
                current=obj['metadata'].get('labels',{}).get(POOL_LABEL)
                if obj['metadata']['uid']!=entry['uid'] or current not in (entry['node'],entry['old']):
                    raise ValueError('Concurrent pool metadata change')
                if current!=entry['old']:
                    value=POOL_LABEL+'-' if entry['old'] is None else POOL_LABEL+'='+entry['old']
                    self.session.kc('-n','ate-workers','label','workerpool',entry['pool'],value,'--overwrite')
            except Exception:
                errors.append('pool label restore failed: '+entry['pool'])
        if errors:raise RuntimeError('; '.join(errors))
        self.session.audit['native_pool_labels_restored']=True
        self.labels.clear()
