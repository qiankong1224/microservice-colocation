"""E4-specific gateways and pinned templates; E2 frozen adapter is unchanged."""
import json
from pathlib import Path
import re
import time

from bounded_runtime import BoundedSession
from task8_native import NativeTemplates


class E4Session(BoundedSession):
    def __init__(self,args):
        super().__init__(args,{'node1':1,'node2':0,'node3':1,'node4':2,'node5':0},max_tasks=2,purpose='E4')
        self.database_gateway=self.id+'-database';self.database_gateway_created=False

    def start_templates(self):
        self.native_manager=NativeTemplates(self);self.native_manager.start()

    def register_secret(self,task,path):
        super().register_secret(task,path)
        self.audit['owned_secret_paths']={n:sorted(p) for n,p in self.extra_secrets.items()};self.save()

    def release(self,name):
        result=super().release(name)
        self.audit['owned_secret_paths']={n:sorted(p) for n,p in self.extra_secrets.items()};self.save()
        return result

    def database_policy(self,host,relay,ports=(5433,)):
        if tuple(ports) not in ((5433,),(5433,443),(443,)):raise ValueError('Only explicit owned DB service ports')
        if not re.fullmatch(r'db\.coloc-[a-f0-9]{12}-db\.svc\.cluster\.local',host):raise ValueError('Owned private database host required')
        from urllib.parse import urlsplit
        relay_host=urlsplit(relay).hostname
        if relay_host!='relay.'+self.ns+'.svc.cluster.local':raise ValueError('Owned relay required')
        self.database_gateway_created=True
        self.ax('apply','-f','-',data=json.dumps({'apiVersion':'ax.io/v1alpha1','kind':'Gateway',
            'metadata':{'name':self.database_gateway,'atespace':'default'},'spec':{'egress':[
                {'http':{'hostnames':[relay_host]}},{'tlsPassthrough':{'hostnames':[host],'ports':{'numbers':list(ports)}}}]}}))

    def create_role(self,suffix,node,database_access):
        template=self.id+'-'+node
        if len(self.tasks)>=self.max_tasks or template not in self.allowed_templates or node not in ('node1','node3','node4') or not re.fullmatch(r'[a-z0-9-]{1,40}',suffix):raise ValueError('Owned capacity/profile required')
        name=self.id+'-'+suffix;self.tasks.append(name);self.save()
        spec={'profile':{'ate_template':{'name':template,'atespace':'default'}},
            'commands':['sh','-c','sleep 3600'],'debug':True,
            'env':[{'name':n,'value':'1'} for n in ('OPENBLAS_NUM_THREADS','OMP_NUM_THREADS','NUMEXPR_NUM_THREADS')],
            'gateway':{'name':self.database_gateway if database_access else self.gateway}}
        if database_access and not self.database_gateway_created:raise ValueError('Database gateway not ready')
        start=time.monotonic();self.ax('apply','-f','-',data=json.dumps({'apiVersion':'ax.io/v1alpha1','kind':'Task','metadata':{'name':name,'atespace':'default'},'spec':spec}))
        return name,(time.monotonic()-start)*1000

    def __exit__(self,typ,value,tb):
        # Task credentials are removed before any Task suspension by base.release.
        errors=[]
        if self.audit.get('business_database_namespace') and self.audit.get('business_database_removed') is not True:
            errors.append('E4 business database cleanup incomplete')
        for task in list(reversed(self.tasks)):
            try:self.release(task)
            except Exception:errors.append('E4 owned task cleanup failed')
        if not self.tasks and self.database_gateway_created:
            try:self.ax('delete','gateway',self.database_gateway);self.database_gateway_created=False
            except Exception:errors.append('E4 database gateway cleanup failed')
        # Keep the existing lock if our extra connectivity object remains.
        locked=self.locked
        if errors:self.locked=False
        try:super().__exit__(typ,value,tb)
        finally:self.locked=locked
        if errors:
            self.audit.update(status='cleanup_failed',cleanup_errors=errors);self.save();raise RuntimeError('; '.join(errors))
        return False
