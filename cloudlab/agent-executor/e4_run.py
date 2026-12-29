"""Node0 E4 controller. Measured work waits for external private-netem guards."""
import argparse
import datetime as dt
import hashlib
import json
import os
import re
from pathlib import Path
import subprocess
import tempfile
import time

from ax_runtime import terminate_on_signal
from e2_run import Connection,prepare,save,timed
from placement import task_nodes
from e4_data import QUERIES,reference
from e4_database import Database
from e4_runtime import E4Session
from e4_schedule import SCHEMES,groups


class E4Connection(Connection):
    def __init__(self,session,task):
        self.buffer=b'';self.started=time.monotonic();self.error_log=tempfile.TemporaryFile()
        wrapper="import os,runpy,sys;os.setgroups([]);os.setgid(1000);os.setuid(1000);sys.argv=['/workspace/e4_tool.py'];runpy.run_path('/workspace/e4_tool.py',run_name='__main__')"
        self.p=subprocess.Popen(session.axcli+['ssh',task,'--','python3','-u','-c',wrapper],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=self.error_log,
            env={**os.environ,'KUBECONFIG':'/etc/kubernetes/admin.conf'})
        try:
            line=self.line(90)
            if not line.startswith('E4_READY '):raise ValueError('E4 readiness protocol')
            self.description=json.loads(line[len('E4_READY '):]);self.start_ms=(time.monotonic()-self.started)*1000
            if self.description['uid']!=1000:raise ValueError('Nonprivileged E4 process required')
        except BaseException:
            # Never retain stderr from a database client: it may contain DSN context.
            self.abort();raise

    def call(self,op,**kwargs):
        started=time.monotonic();self.p.stdin.write((json.dumps({'op':op,**kwargs})+'\n').encode());self.p.stdin.flush()
        reply=json.loads(self.line(90))
        if reply.get('ok') is not True:
            diagnostic=reply.get('diagnostic') or {}
            raise RuntimeError('E4 controlled tool failed: '+str(reply.get('error_type'))+'; '+json.dumps(diagnostic))
        return reply['result'],(time.monotonic()-started)*1000


def wait(path,a,seconds=900):
    deadline=time.monotonic()+seconds
    while time.monotonic()<deadline:
        if path.exists():return
        if dt.datetime.fromisoformat(a.expires_at)-dt.datetime.now(dt.timezone.utc)<dt.timedelta(hours=1):raise ValueError('Cleanup hour reserved')
        time.sleep(.2)
    raise TimeoutError('E4 external measurement guard timeout')


def db_network_probe(session,db):
    name='unauthorized-client'
    from ax_runtime import IMAGE
    code="""import socket,json
try:
 c=socket.create_connection(('db',5433),timeout=3);c.close();allowed=True
except OSError:allowed=False
print(json.dumps({'unauthorized_tcp_allowed':allowed}),flush=True)
"""
    session.apply({'apiVersion':'v1','kind':'Pod','metadata':{'name':name,'namespace':db.namespace},'spec':{
        'nodeSelector':{'cloudlab-node':'node4'},'restartPolicy':'Never','activeDeadlineSeconds':60,
        'containers':[{'name':'probe','image':IMAGE,'command':['python3','-c',code],
            'resources':{'requests':{'cpu':'25m','memory':'32Mi'},'limits':{'cpu':'500m','memory':'64Mi'}}}]}})
    for _ in range(60):
        obj=json.loads(session.kc('-n',db.namespace,'get','pod',name,'-o','json'))
        if obj['status']['phase'] in ('Succeeded','Failed'):break
        time.sleep(1)
    proof=json.loads(session.kc('-n',db.namespace,'logs',name))
    session.kc('-n',db.namespace,'delete','pod',name,'--wait=true','--timeout=30s')
    if proof.get('unauthorized_tcp_allowed') is not False:raise ValueError('Database private authorization policy was not enforced')
    return proof


def main():
    p=argparse.ArgumentParser();p.add_argument('--context',required=True);p.add_argument('--outdir',type=Path,required=True)
    p.add_argument('--exclusive-pools',action='store_true');p.add_argument('--bundle',type=Path,required=True)
    p.add_argument('--bundle-sha256',required=True);p.add_argument('--expires-at',required=True)
    p.add_argument('--repeat-plan',type=Path);a=p.parse_args();a.layout='split'
    schedule=json.loads(a.repeat_plan.read_text()) if a.repeat_plan else None
    planned=groups(schedule)
    if dt.datetime.fromisoformat(a.expires_at)-dt.datetime.now(dt.timezone.utc)<dt.timedelta(hours=2):raise ValueError('E4 requires two hours including cleanup reserve')
    if hashlib.sha256(a.bundle.read_bytes()).hexdigest()!=a.bundle_sha256:raise ValueError('Dependency SHA mismatch')
    a.outdir.mkdir(parents=True,exist_ok=False);output=a.outdir/'results.json'
    report={'status':'starting','paid_model_calls':0,'samples':[],'setup':[],'started_at':dt.datetime.now(dt.timezone.utc).isoformat(),
        'scope':'48-cell three-block repetition; scripted SQL selection only' if schedule else '16-cell functionality/performance pilot; one repetition per cell; scripted SQL selection only',
        'repeat_plan_sha256':hashlib.sha256(a.repeat_plan.read_bytes()).hexdigest() if a.repeat_plan else None,
        'conditions':{'schemes':list(SCHEMES),'loads':list(QUERIES),'extra_cross_site_rtt_ms':[0,50],'copies':500}}
    save(output,report)
    try:
        with terminate_on_signal(),E4Session(a) as session:
            report['session_id']=session.id;session.start_templates();relay=session.relay()
            with Database(session) as db:
                report['database']=db.public;report['unauthorized_network_probe']=db_network_probe(session,db)
                session.database_policy(db.host,relay);save(output,report)
                for group in planned:
                    scheme=group['scheme'];node=SCHEMES[scheme];prefix=(f"b{group['block']}-" if group['block'] else '')
                    agent=tool=None;agent_conn=tool_conn=None;setup={'scheme':scheme,'block':group['block'],'setup_group':group['setup_group'],'tasks':[]}
                    try:
                        before=time.monotonic();agent,_=session.create_role(prefix+scheme.lower()+'-agent','node4',node is None)
                        session.resume_owned(agent);setup['tasks'].append({'name':agent,**prepare(session,agent,'Data',a.bundle,a.bundle_sha256)})
                        if node is not None:
                            tool,_=session.create_role(prefix+scheme.lower()+'-tool',node,True);session.resume_owned(tool)
                            setup['tasks'].append({'name':tool,**prepare(session,tool,'Data',a.bundle,a.bundle_sha256)})
                        for task,role in ((agent,'Direct' if node is None else 'Agent'),*([(tool,'Tool')] if tool else [])):
                            session.upload_text(task,'e4_tool.py',Path(__file__).with_name('e4_tool.py').read_text(),durable=True)
                            session.upload_text(task,'e4_request.json',json.dumps({'role':role,'relay':relay,'agent':agent,'tool':tool or agent}),durable=True)
                            if role in ('Direct','Tool'):db.upload_credentials(task)
                        if tool:tool_conn=E4Connection(session,tool)
                        agent_conn=E4Connection(session,agent)
                        setup['ready_ms']=(time.monotonic()-before)*1000
                        places=task_nodes([agent]+([tool] if tool else []));setup['placement']=places
                        if places[agent]['node']!='node4' or (tool and places[tool]['node']!=node):raise ValueError('Actual E4 placement mismatch')
                        identities=[]
                        for task in (agent,*([tool] if tool else [])):
                            yaml=session.ax('get','task',task)
                            uid=re.findall(r'^    uid: ([a-z0-9-]+)$',yaml,flags=re.MULTILINE)
                            actor_uid=re.findall(r'^    actorUid: ([a-z0-9-]+)$',yaml,flags=re.MULTILINE)
                            if len(uid)!=1 or len(actor_uid)!=1:raise ValueError('Task/actor identity not resolved')
                            identities.append({'task':task,'task_uid':uid[0],'actor_uid':actor_uid[0]})
                        if len({i['task_uid'] for i in identities})!=len(identities) or len({i['actor_uid'] for i in identities})!=len(identities):raise ValueError('Independent Task/actor identities required')
                        setup['identities']=identities
                        checker=tool_conn or agent_conn;setup['safety']=checker.call('safety')[0]
                        # Reject an unrecognised SQL selector before any database query.
                        try:agent_conn.call('work',load='arbitrary-sql',work_id='e4-denied')
                        except RuntimeError:setup['invalid_query_selector_denied']=True
                        else:raise ValueError('SQL selector allowlist failed')
                        report['setup'].append(setup);save(output,report)
                        setup['database_resources_before']=db.resources()
                        for network in group['rtt_groups']:
                            rtt=network['rtt']
                            for condition in network['cells']:
                                load=condition['load'];cell=condition['cell']
                                if tool_conn and tool_conn.call('health')[0]['background_error'] is not None:raise ValueError('SQL Tool relay worker failed')
                                ready={'cell':cell,'scheme':scheme,'load':load,'extra_rtt_ms':rtt,'placement':places,
                                       'group_first':condition['group_first'],'group_last':condition['group_last'],
                                       'block':group['block'],'setup_group':group['setup_group'],'network_group':network['network_group']}
                                save(a.outdir/('READY-'+cell+'.json'),ready)
                                wait(a.outdir/('GO-'+cell),a)
                                observed,rpc_ms=agent_conn.call('work',load=load,work_id='e4-'+cell)
                                if observed['result']!=reference(load):raise ValueError('Independent business answer mismatch')
                                row={**ready,'observed':observed,'controller_roundtrip_ms':rpc_ms,'correct':True,'paid_model_calls':0}
                                report['samples'].append(row);save(output,report);save(a.outdir/('DONE-'+cell+'.json'),row)
                                wait(a.outdir/('COUNTERS-'+cell),a,120)
                                print(json.dumps({'event':'cell','cell':cell,'correct':True}),flush=True)
                            wait(a.outdir/('NETWORK-RESTORED-'+network['network_group']),a,120)
                        setup['database_resources_after']=db.resources();save(output,report)
                    finally:
                        if agent_conn:agent_conn.close()
                        if tool_conn:tool_conn.close()
                        for task in (tool,agent):
                            if task in session.tasks:session.release(task)
                report['status']='completed'
            report['database_private_files_removed']=not db.private.exists()
        report['finished_at']=dt.datetime.now(dt.timezone.utc).isoformat();save(output,report)
    except BaseException as exc:
        report.update(status='failed',error_type=type(exc).__name__,finished_at=dt.datetime.now(dt.timezone.utc).isoformat());save(output,report);raise
    print(json.dumps({'event':'completed','cells':len(report['samples'])}),flush=True)


if __name__=='__main__':main()
