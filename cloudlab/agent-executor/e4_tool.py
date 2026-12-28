"""Fixed SQL Agent/Tool roles. No arbitrary SQL, code, provider or URL input."""
import argparse
import contextlib
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import sys
import threading
import time
import urllib.parse
import urllib.request

sys.path.insert(0,'/workspace/e2-base/deps')
QUERIES={
 'aggregate':"SELECT o.region, SUM(i.quantity::bigint*i.unit_price_cents)::bigint, COUNT(*)::integer FROM sales.orders o JOIN sales.order_items i USING(order_id) WHERE o.status='completed' GROUP BY o.region ORDER BY o.region",
 'row_analysis':"SELECT o.order_id,o.day::text,o.region,p.name,i.quantity,i.unit_price_cents,i.quantity::bigint*i.unit_price_cents FROM sales.orders o JOIN sales.order_items i USING(order_id) JOIN sales.products p USING(product_id) WHERE o.status='completed' ORDER BY o.order_id,i.product_id"}


def configure_home(path=Path('/workspace/e4-home')):
    # Dropping UID does not update inherited HOME=/root. libpq otherwise probes
    # /root/.postgresql/postgresql.crt and fails before attempting TLS.
    if os.getuid()==0:raise ValueError('Unprivileged tool HOME required')
    path=Path(path);path.mkdir(mode=0o700,exist_ok=True)
    info=path.stat()
    if info.st_uid!=os.getuid() or info.st_mode&0o777!=0o700:raise ValueError('Tool HOME must be private and owned')
    os.environ['HOME']=str(path);return str(path)


def connection_diagnostic(error,password=None):
    # libpq messages can contain DSN/credential context. Only allowlisted
    # categories and a private peer IP are exported, never the original text.
    text=str(error).lower()
    patterns=[('no pg_hba.conf entry','pg_hba_rejected'),('password authentication failed','authentication_rejected'),
              ('certificate verify failed','certificate_verification_failed'),('certificate has expired','certificate_expired'),
              ('certificate is not yet valid','certificate_not_yet_valid'),('does not match host name','certificate_hostname_mismatch'),
              ('could not translate host name','dns_failed'),('invalid connection option','driver_option_rejected'),
              ('no application protocol','tls_alpn_rejected'),('connection refused','connection_refused'),
              ('server closed the connection','peer_closed_connection'),('eof detected','peer_closed_connection'),
              ('closed unexpectedly','peer_closed_connection'),('timeout expired','connection_timeout'),('timed out','connection_timeout'),
              ('ssl error','tls_error')]
    category=next((name for needle,name in patterns if needle in text),'unclassified_connection_failure')
    if 'could not open certificate file' in text and 'permission denied' in text:category='client_home_permission_denied'
    result={'category':category}
    if isinstance(password,str) and password:
        safe=str(error).replace(password,'[REDACTED]')
        safe=re.sub(r'postgres(?:ql)?://[^@\s]+@','postgresql://[REDACTED]@',safe)
        safe=re.sub(r'(?i)(password\s*=\s*)(?:\x27[^\x27]*\x27|[^\s]+)',r'\1[REDACTED]',safe)
        result['redacted_message']=safe[:1200]
    state=getattr(error,'sqlstate',None)
    if isinstance(state,str) and re.fullmatch(r'[A-Z0-9]{5}',state):result['sqlstate']=state
    if category=='pg_hba_rejected':
        found=re.search(r'host "([0-9.]+)"',text)
        if found:
            address=ipaddress.ip_address(found[1])
            if address.is_private:result['private_peer_ip']=str(address)
    return result


class Tool:
    def __init__(self,config):
        started=time.monotonic()
        configure_home()
        import numpy as np
        import pandas as pd
        import psycopg
        self.np=np;self.pd=pd;self.psycopg=psycopg;self.import_ms=(time.monotonic()-started)*1000
        if os.getuid()!=1000:raise ValueError('Nonprivileged tool identity required')
        if set(config)!=set(('role','relay','agent','tool')) or config['role'] not in ('Direct','Agent','Tool'):raise ValueError('Fixed role config required')
        host=urllib.parse.urlsplit(config['relay'])
        if host.scheme!='http' or not re.fullmatch(r'relay\.coloc-[a-f0-9]{12}\.svc\.cluster\.local',host.hostname or '') or host.port not in (None,80):raise ValueError('Owned private relay required')
        if any(not re.fullmatch(r'coloc-[a-f0-9]{12}-[a-z0-9-]+',config[n]) for n in ('agent','tool')):raise ValueError('Owned peer IDs required')
        self.config=config;self.stop=threading.Event();self.thread=None;self.error=None
        if config['role']=='Tool':self.thread=threading.Thread(target=self.serve,daemon=True);self.thread.start()

    def credentials(self):
        p=Path('/workspace/e4-credentials.json')
        if p.stat().st_mode&0o777!=0o600 or p.stat().st_uid!=1000:raise ValueError('Private credentials must be UID1000 mode0600')
        cfg=json.loads(p.read_text())
        if cfg.get('sslmode')!='verify-full' or cfg.get('sslnegotiation')!='direct' or cfg.get('user')!='e4_ro' or not re.fullmatch(r'db\.coloc-[a-f0-9]{12}-db\.svc\.cluster\.local',cfg.get('host','')):raise ValueError('Private verified read-only database configuration required')
        return cfg

    def connect(self,read_only=True):
        configure_home()
        cfg=self.credentials()
        try:c=self.psycopg.connect(**cfg)
        except self.psycopg.OperationalError as exc:
            self.last_connection_diagnostic=connection_diagnostic(exc,password=cfg.get('password'));raise
        c.read_only=read_only
        try:
            ssl=c.execute('SELECT ssl,version,cipher FROM pg_catalog.pg_stat_ssl WHERE pid=pg_backend_pid()').fetchone()
            if not ssl or ssl[0] is not True:raise ValueError('End-to-end PostgreSQL TLS required')
        except BaseException:c.close();raise
        return c,{'ssl':ssl[0],'version':ssl[1],'cipher':ssl[2]}

    def query(self,load):
        if load not in QUERIES:raise ValueError('Fixed query allowlist required')
        started=time.monotonic();before=time.monotonic();connection,tls=self.connect()
        connect_ms=(time.monotonic()-before)*1000
        try:
            with connection.cursor() as cursor:
                before=time.monotonic();cursor.execute(QUERIES[load]);execute_ms=(time.monotonic()-before)*1000
                before=time.monotonic();rows=cursor.fetchmany(20001);materialize_ms=(time.monotonic()-before)*1000
                if len(rows)>20000:raise ValueError('Result row cap exceeded')
        finally:connection.close()
        before=time.monotonic()
        if load=='aggregate':result={'regions':{k:{'revenue_cents':int(v),'line_count':int(n)} for k,v,n in rows}}
        else:
            frame=self.pd.DataFrame(rows,columns=['order_id','day','region','product','quantity','unit_price_cents','revenue_cents'])
            series=frame['revenue_cents'].to_numpy(dtype=self.np.int64)
            p95=round(float(self.np.percentile(series,95)),6)
            result={'regions':{str(k):{'revenue_cents':int(v.sum()),'line_count':int(len(v))} for k,v in frame.groupby('region')['revenue_cents']},
                    'line_count':len(frame),'total_revenue_cents':int(series.sum()),'mean_revenue_cents':round(float(series.mean()),6),
                    'median_revenue_cents':float(self.np.median(series)),'p95_revenue_cents':p95,'high_value_line_count':int((series>p95).sum())}
        analysis_ms=(time.monotonic()-before)*1000;business_ms=(time.monotonic()-started)*1000
        before=time.monotonic();encoded=json.dumps(rows,separators=(',',':')).encode();raw_bytes=len(encoded)
        final_bytes=len(json.dumps(result,separators=(',',':')).encode())
        if raw_bytes>8*1024**2:raise ValueError('Bounded result representation exceeded')
        return {'result':result,'metrics':{'connect_and_tls_verify_ms':connect_ms,'execute_and_transfer_ms':execute_ms,
            'fetch_materialize_ms':materialize_ms,'analysis_ms':analysis_ms,'tool_business_ms':business_ms,
            'size_instrumentation_ms':(time.monotonic()-before)*1000,'raw_rows':len(rows),'raw_result_json_bytes':raw_bytes,
            'raw_result_sha256':hashlib.sha256(encoded).hexdigest(),'final_result_json_bytes':final_bytes,
            'json_reduction_ratio':raw_bytes/final_bytes,'tls':tls,
            'timing_scope':'execute includes server execution plus buffered network transfer; no unsupported exact split',
            'byte_scope':'JSON client representation; not PostgreSQL wire bytes'}}

    def send(self,to,message):
        raw=json.dumps({'to':to,'msg':json.dumps(message,separators=(',',':'))}).encode()
        if len(raw)>262144:raise ValueError('Relay message cap')
        request=urllib.request.Request(self.config['relay']+'/send',data=raw,headers={'Content-Type':'application/json'},method='POST')
        with urllib.request.urlopen(request,timeout=20) as response:
            if response.read()!=b'ok':raise ValueError('Relay acknowledgment failed')

    def poll(self,name):
        with urllib.request.urlopen(self.config['relay']+'/poll?'+urllib.parse.urlencode({'name':name,'wait':2}),timeout=15) as response:raw=response.read(262145)
        if raw==b'TIMEOUT':return None
        if not raw.startswith(b'RECV ') or len(raw)>262144:raise ValueError('Relay response rejected')
        return json.loads(raw[5:])

    def serve(self):
        try:
            while not self.stop.is_set():
                request=self.poll(self.config['tool'])
                if request is None:continue
                if set(request)!=set(('work_id','load')) or request['load'] not in QUERIES or not re.fullmatch(r'e4-[a-z0-9-]{1,60}',request['work_id']):raise ValueError('Tool request rejected')
                result=self.query(request['load']);self.send(self.config['agent'],{'work_id':request['work_id'],**result})
        except Exception as exc:self.error=type(exc).__name__

    def work(self,load,work_id):
        if load not in QUERIES or not re.fullmatch(r'e4-[a-z0-9-]{1,60}',work_id):raise ValueError('Fixed workload required')
        started=time.monotonic()
        if self.config['role']=='Direct':result=self.query(load)
        elif self.config['role']=='Agent':
            before=time.monotonic();self.send(self.config['tool'],{'work_id':work_id,'load':load});send_ms=(time.monotonic()-before)*1000
            before=time.monotonic();result=None
            while time.monotonic()-started<40:
                result=self.poll(self.config['agent'])
                if result is not None:break
            if result is None or result.get('work_id')!=work_id:raise ValueError('Tool response missing or mismatched')
            result['agent_tool_metrics']={'request_send_ack_ms':send_ms,'response_wait_ms':(time.monotonic()-before)*1000,
                'scope':'Actual actor->egress->relay->egress->actor path, not direct host-to-host RPC'}
        else:raise ValueError('Tool role cannot drive Agent work')
        result['agent_end_to_end_ms']=(time.monotonic()-started)*1000;return result

    def safety(self):
        connection,tls=self.connect(read_only=False)
        try:
            flags=connection.execute("SELECT current_user,rolsuper,rolcreatedb,rolcreaterole,rolreplication FROM pg_catalog.pg_roles WHERE rolname=current_user").fetchone()
            privileges=connection.execute("SELECT has_table_privilege(current_user,'sales.products','SELECT'),has_table_privilege(current_user,'sales.products','INSERT'),has_database_privilege(current_user,current_database(),'TEMP')").fetchone()
            connection.rollback();denied={}
            for name,sql in [('insert',"INSERT INTO sales.products VALUES(9999,'must-not-exist')"),('temporary_table','CREATE TEMP TABLE e4_forbidden(x integer)'),('public_table','CREATE TABLE public.e4_forbidden(x integer)')]:
                try:connection.execute(sql)
                except self.psycopg.errors.InsufficientPrivilege:denied[name]=True
                else:denied[name]=False
                finally:connection.rollback()
            if flags!=('e4_ro',False,False,False,False) or privileges!=(True,False,False) or not all(denied.values()):raise ValueError('Database privilege audit failed')
            try:connection.execute('SELECT pg_sleep(3)')
            except self.psycopg.errors.QueryCanceled:timeout=True
            else:timeout=False
            finally:connection.rollback()
            if not timeout:raise ValueError('Database statement timeout not enforced')
            return {'role':'e4_ro','superuser':False,'write_and_create_denied':denied,'temporary_database_privilege':False,
                    'statement_timeout_enforced':True,'fixed_query_allowlist':True,'tls':tls,'libpq_version':self.psycopg.pq.version()}
        finally:connection.close()

    def close(self):
        self.stop.set()
        if self.thread:self.thread.join(timeout=18)


def main():
    p=argparse.ArgumentParser();p.add_argument('--config',default='/workspace/e4_request.json');a=p.parse_args()
    tool=Tool(json.loads(Path(a.config).read_text()))
    print('E4_READY '+json.dumps({'uid':os.getuid(),'role':tool.config['role'],'import_ms':tool.import_ms}),flush=True)
    try:
        for line in sys.stdin:
            try:
                if len(line)>8192:raise ValueError('Request cap')
                req=json.loads(line)
                if set(req)-{'op','load','work_id'}:raise ValueError('Unknown request fields')
                if req['op']=='work':result=tool.work(req['load'],req['work_id'])
                elif req['op']=='safety':result=tool.safety()
                elif req['op']=='health':result={'background_error':tool.error}
                elif req['op']=='exit':break
                else:raise ValueError('Unsupported controlled operation')
                print(json.dumps({'ok':True,'result':result}),flush=True)
            except Exception as exc:print(json.dumps({'ok':False,'error_type':type(exc).__name__,
                'diagnostic':getattr(tool,'last_connection_diagnostic',None)}),flush=True)
    finally:tool.close()


if __name__=='__main__':main()
