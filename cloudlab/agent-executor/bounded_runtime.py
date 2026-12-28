"""Owned six-node lifecycle/tool sessions bounded by the verified E1 capacity.

Uses the frozen Session's ownership/cleanup contract; this separate adapter
selects a smaller explicit pool budget for new E2/E4 workloads. No E1 code or
historical data is changed. All tasks remain <=500m CPU/512Mi memory.
"""
import argparse
import copy
import json
from pathlib import Path
import re
import subprocess
import time

from ax_runtime import Session, IMAGE

MAXIMUM={f'node{i}':1 if i==1 else 2 for i in range(1,6)}
TEXT_FILES={'e2_tool.py','e2_multimodal.py','e2_request.json','e4_tool.py','e4_request.json','e4-ca.crt'}
SECRET_FILES={'/workspace/e4-credentials.json'}


class BoundedSession(Session):
    def __init__(self,args,slots,*,max_tasks,purpose):
        if set(slots)!=set(MAXIMUM) or any(type(v) is not int or not 0<=v<=MAXIMUM[n] for n,v in slots.items()):
            raise ValueError('Explicit six-node budgets must stay within verified E1 capacity')
        if type(max_tasks) is not int or not 1<=max_tasks<=sum(slots.values()) or purpose not in ('E2','E4'):
            raise ValueError('Bounded task count and declared workload required')
        # Session topology is configured explicitly below before __enter__.
        base=copy.copy(args);base.actor_count=2;base.node_slots=None;base.layout='split';base.lifecycle_timing=True
        super().__init__(base)
        self.expected_nodes={'node'+str(i) for i in range(6)}
        self.pool_nodes={n:'ax-workers' if n=='node1' else 'cloudlab-'+n for n in slots}
        self.desired_counts={self.pool_nodes[n]:v for n,v in slots.items()}
        self.max_tasks=max_tasks;self.workspaces=[];self.extra_secrets={}
        self.audit.update(purpose=purpose,max_concurrent_tasks=max_tasks,desired_pool_counts=self.desired_counts,
                          owned_workspaces=self.workspaces,scope='Controlled tools only; no model API credentials')

    def create_task(self,suffix,workspace=None,template=None,gateway=False):
        if len(self.tasks)>=self.max_tasks or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,40}',suffix):
            raise ValueError('Task count or suffix outside declared scope')
        if workspace is not None and workspace not in self.workspaces:raise ValueError('Workspace is not owned')
        if template is not None and template not in self.allowed_templates:raise ValueError('Template is not owned')
        if workspace and template:raise ValueError('Use the workspace profile or an explicit template, not both')
        name=self.id+'-'+suffix
        if name in self.tasks:raise ValueError('Task name already owned')
        self.tasks.append(name);self.save()
        spec={'commands':['sh','-c','sleep 1800'],'debug':True,'env':[{'name':n,'value':'1'} for n in ('OPENBLAS_NUM_THREADS','OMP_NUM_THREADS','NUMEXPR_NUM_THREADS')]}
        if workspace:spec['workspace']={'name':workspace}
        elif template:spec['profile']={'ate_template':{'name':template,'atespace':'default'}}
        else:spec['profile']={'image':IMAGE,'resources':{'limits':{'cpu':'500m','memory':'512Mi'}}}
        if gateway:spec['gateway']={'name':self.gateway}
        started=time.monotonic();self.ax('apply','-f','-',data=json.dumps({'apiVersion':'ax.io/v1alpha1','kind':'Task','metadata':{'name':name,'atespace':'default'},'spec':spec}))
        return name,(time.monotonic()-started)*1000

    def upload_text(self,task,filename,text,*,durable=False):
        if task not in self.tasks or filename not in TEXT_FILES or not isinstance(text,str):raise ValueError('Unsupported controlled upload')
        destination=('/workspace/' if durable else '/tmp/')+filename
        # These whitelisted files contain only fixed public tool source or a CA,
        # never credentials. Readability is needed by the unprivileged UID 1000.
        self.ax('ssh',task,'--','sh','-c','umask 077; cat > '+destination+'; chmod 0644 '+destination,data=text)

    def upload_bytes(self,task,data,filename='e2-dependencies.tar.gz'):
        if task not in self.tasks or filename!='e2-dependencies.tar.gz' or not isinstance(data,bytes) or len(data)>64*1024**2:
            raise ValueError('Only a bounded trusted dependency bundle is supported')
        p=subprocess.run(self.axcli+['ssh',task,'--','sh','-c','umask 077; cat > /workspace/'+filename],
                         input=data,capture_output=True,timeout=180,env={**__import__('os').environ,'KUBECONFIG':'/etc/kubernetes/admin.conf'})
        if p.returncode:raise RuntimeError('Dependency bundle upload failed')

    def register_secret(self,task,path):
        if task not in self.tasks or path not in SECRET_FILES:raise ValueError('Unowned secret path')
        self.extra_secrets.setdefault(task,set()).add(path)

    def release(self,name):
        for path in sorted(self.extra_secrets.get(name,set())):
            self.ax('ssh',name,'--','rm','-f',path)
        self.extra_secrets.pop(name,None)
        return super().release(name)

    def __exit__(self,typ,value,tb):
        errors=[]
        for task in list(reversed(self.tasks)):
            try:self.release(task)
            except Exception:errors.append('owned task cleanup failed: '+task)
        if not self.tasks:
            for workspace in list(reversed(self.workspaces)):
                try:
                    self.ax('delete','workspace',workspace);self.workspaces.remove(workspace)
                except Exception:errors.append('owned workspace cleanup failed: '+workspace)
        if self.workspaces:
            # Retain the existing lock and native labels/templates so a failed
            # workspace cleanup cannot silently unlock another experiment.
            locked=self.locked;manager=self.native_manager
            self.locked=False;self.native_manager=None
            try:super().__exit__(typ,value,tb)
            except Exception:errors.append('base cleanup failed')
            finally:self.locked=locked;self.native_manager=manager
            errors.append('workspace/template recovery required')
        else:
            try:super().__exit__(typ,value,tb)
            except Exception:errors.append('base cleanup failed')
        if errors:
            self.audit.update(status='cleanup_failed',cleanup_errors=self.audit.get('cleanup_errors',[])+errors)
            self.save();raise RuntimeError('; '.join(errors)) from value
        return False
