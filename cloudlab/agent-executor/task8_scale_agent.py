"""Nine independent AX roles with parallel SQL/analysis and a separate auditor."""
import argparse
import json
from pathlib import Path
import time

from task7_agent import Model, Relay, emit
from task7_tools import execute_tool
from task7_data import CASES
import task8_scale as s

CHECKS=['sum','ranking','report_facts','row_hash']


def definition(name,properties):
    return {'type':'function','function':{'name':name,'description':'Execute the declared workflow checks; factual results are computed by tools.',
        'parameters':{'type':'object','properties':properties,'required':list(properties),'additionalProperties':False}}}


def envelope(source,request_id,kind,payload):
    return {'source':source,'request_id':request_id,'kind':kind,'payload':payload}


class TimedRelay(Relay):
    def send(self, role, payload):
        start = time.time_ns(); tick = time.monotonic_ns()
        super().send(role, payload)
        emit('v4_send', request_id=payload['request_id'], start_ns=start,
             end_ns=time.time_ns(), duration_ns=time.monotonic_ns()-tick)

    def receive(self, role, *args, **kwargs):
        start = time.time_ns(); tick = time.monotonic_ns()
        payload = super().receive(role, *args, **kwargs)
        emit('v4_receive', request_id=payload['request_id'], start_ns=start,
             end_ns=time.time_ns(), duration_ns=time.monotonic_ns()-tick)
        return payload


def action(model,kind,context,tool,*,custom=None,scripted=None):
    traces=[];error=None
    for _ in range(2 if kind=='sql' else 1):
        arguments,meta=model.choose(kind,context,error,definition=custom,scripted_override=scripted)
        started=time.monotonic()
        try:result=tool(arguments)
        except Exception as exc:
            traces.append({'model':meta,'tool_success':False,'tool_error':type(exc).__name__})
            if kind=='sql' and len(traces)==1:
                error=str(exc)[:200].replace(model.key,'[REDACTED]') if model.key else str(exc)[:200]
                continue
            raise
        traces.append({'model':meta,'tool_success':True,'tool_ms':round((time.monotonic()-started)*1000,3)})
        if getattr(model, 'trace_v4', False):
            emit('v4_tool', stage=kind, duration_ms=traces[-1]['tool_ms'])
        return result,traces
    raise RuntimeError('SQL retry budget exhausted')


def check_message(message,source,kind):
    if message['source']!=source or message['kind']!=kind:raise ValueError('Unexpected workflow sender/type')
    return message['payload']


def run(role,request,model,relay,database_dir=Path('/tmp')):
    cases={c['id']:c for c in CASES}
    database=None
    if role.startswith('sql_'):
        database=database_dir/('scale-sales-'+role+'.db');s.create_database(database,request['fixture_copies'])
    emit('ready',logical_role=role,run_id=request['run_id'],mode=request['mode'])
    if role=='coordinator':
        start=time.monotonic()
        if request.get('trace_v4'):emit('v4_origin')
        phases=['sql','analysis','report','validator']
        custom=definition('plan_parallel_workflow',{'phases':{'type':'array','items':{'type':'string','enum':phases},'minItems':4,'maxItems':4}})
        custom['function']['description']='Plan all three branches using this exact dependency order: sql, analysis, report, validator. SQL/analysis branches may run concurrently; verification is mandatory.'
        def plan(a):
            if a!={'phases':phases}:raise ValueError('Dependency order must include verification')
            return a
        planning,traces=action(model,'coordinator',{'case':CASES[0],'branches':CASES},plan,custom=custom,scripted={'phases':phases})
        for branch in s.BRANCHES:
            relay.send('sql_'+branch,envelope(role,branch+'-sql','query',{'case':cases[branch]}))
        message=relay.receive(role,timeout=240)
        if message['kind']=='error':raise RuntimeError('Peer failed: '+message['payload']['role'])
        output=check_message(message,'validator','audited')
        output.update(run_id=request['run_id'],mode=request['mode'],actor_count=9,fixture_copies=request['fixture_copies'],
                      coordinator_traces=traces,plan=planning,elapsed_ms=round((time.monotonic()-start)*1000,3))
        print('SCALE_WORKFLOW_RESULT '+json.dumps(output,ensure_ascii=False),flush=True)
    elif role.startswith('sql_'):
        branch=role.removeprefix('sql_');message=relay.receive(role,branch+'-sql',timeout=240)
        context=check_message(message,'coordinator','query')
        def query(a):
            if not isinstance(a,dict) or set(a)!={'sql'}:raise ValueError('Use the read-only SQL tool')
            return s.query(database,a['sql'])
        rows,traces=action(model,'sql',context,query)
        digest=s.row_digest(rows)
        # Fetch bulk evidence only AFTER the NIC measurement window; streaming
        # all rows through AX SSH stdout would itself distort communication.
        (database_dir/(role+'-rows.json')).write_text(json.dumps({'branch':branch,'rows':rows,'row_sha256':digest,'row_count':len(rows)}))
        emit('sql_rows_saved',logical_role=role,branch=branch,row_sha256=digest,row_count=len(rows))
        payload={'case':context['case'],'rows':rows,'row_sha256':digest,'sql_traces':traces}
        relay.send('analysis_'+branch,envelope(role,branch+'-analysis','rows',payload))
        relay.send('validator',envelope(role,branch+'-audit','audit_rows',payload))
    elif role.startswith('analysis_'):
        branch=role.removeprefix('analysis_');message=relay.receive(role,branch+'-analysis',timeout=240)
        payload=check_message(message,'sql_'+branch,'rows');rows=payload['rows']
        if s.row_digest(rows)!=payload['row_sha256']:raise ValueError('Input row checksum mismatch')
        def aggregate(a):
            if a!={'group_column':'group_key','value_column':'revenue_cents'}:raise ValueError('Unsupported analysis parameters')
            return s.analyze(rows)
        # Full data is held by the tool; the model selects its operation from a
        # bounded schema/sample, without paying to resend thousands of rows.
        context={'case':payload['case'],'row_count':len(rows),'row_sample':rows[:3]}
        facts,traces=action(model,'analysis',context,aggregate)
        relay.send('report',envelope(role,branch+'-report','analysis',{'case':payload['case'],'analysis':facts,
            'sql_row_count':len(rows),'sql_row_sha256':payload['row_sha256'],'sql_traces':payload['sql_traces'],'analysis_traces':traces}))
    elif role=='report':
        incoming={}
        while len(incoming)<len(s.BRANCHES):
            message=relay.receive(role,timeout=240)
            branch=message['payload']['case']['id'];payload=check_message(message,'analysis_'+branch,'analysis')
            if branch not in s.BRANCHES or branch in incoming:raise ValueError('Duplicate/unexpected analysis')
            incoming[branch]=payload
        reports={}
        for branch in s.BRANCHES:
            payload=incoming[branch]
            context={'case':payload['case'],'analysis':payload['analysis']}
            report,traces=action(model,'report',context,lambda a:execute_tool('report',a,context))
            if request.get('trace_v4'):emit('v4_report_ready', branch=branch)
            reports[branch]={**payload,'report':report,'report_traces':traces}
        relay.send('validator',envelope(role,'reports','reports',{'reports':reports}))
    else:
        audits={};reports=None
        while len(audits)<len(s.BRANCHES) or reports is None:
            message=relay.receive(role,timeout=240)
            if message['kind']=='reports':
                if reports is not None:raise ValueError('Duplicate reports')
                reports=check_message(message,'report','reports')['reports']
            elif message['kind']=='audit_rows':
                branch=message['payload']['case']['id'];payload=check_message(message,'sql_'+branch,'audit_rows')
                if branch not in s.BRANCHES or branch in audits:raise ValueError('Duplicate/unexpected audit')
                audits[branch]=payload
            else:raise ValueError('Unexpected audit message')
        custom=definition('audit_workflow',{'checks':{'type':'array','items':{'type':'string','enum':CHECKS},'minItems':4,'maxItems':4}})
        def audit(arguments):
            if set(arguments)!={'checks'} or sorted(arguments['checks'])!=sorted(CHECKS):raise ValueError('All checks are mandatory')
            verified={}
            if set(reports)!=set(s.BRANCHES):raise ValueError('Missing report branches')
            for branch in s.BRANCHES:
                data=audits[branch];r=reports[branch];rows=data['rows'];totals={}
                for row in rows:
                    if set(row)!={'group_key','revenue_cents'} or type(row['revenue_cents']) is not int:raise ValueError('Invalid audit row')
                    totals[row['group_key']]=totals.get(row['group_key'],0)+row['revenue_cents']
                ordered=sorted(totals,key=lambda k:(-totals[k],k))
                facts={'metrics_cents':{k:totals[k] for k in ordered},'top_group':ordered[0],'total_cents':sum(totals.values())}
                if facts!=r['analysis'] or any(r['report'].get(k)!=v for k,v in facts.items()):raise ValueError('Independent row arithmetic disagrees with report')
                if not len(rows)==r['sql_row_count'] or not s.row_digest(rows)==data['row_sha256']==r['sql_row_sha256']:raise ValueError('Audit row integrity mismatch')
                arguments=r['report_traces'][-1]['model']['arguments']
                if execute_tool('report',arguments,{'case':r['case'],'analysis':facts})!=r['report']:raise ValueError('Report rendering/facts mismatch')
                verified[branch]={'facts':facts,'row_count':len(rows),'row_sha256':s.row_digest(rows),'checks_passed':CHECKS}
            return verified
        metadata={'branches':[{'case':cases[b],'row_count':len(audits[b]['rows']),'report_total_cents':reports[b]['report']['total_cents']} for b in s.BRANCHES]}
        checks,traces=action(model,'validator',metadata,audit,custom=custom,scripted={'checks':CHECKS})
        relay.send('coordinator',envelope(role,'audited','audited',{'reports':reports,'audit':checks,'validator_traces':traces}))
    emit('finished',logical_role=role,model_actions=model.calls)


def main():
    p=argparse.ArgumentParser();p.add_argument('--role',choices=s.ROLES,required=True)
    p.add_argument('--request',default='/tmp/scale_request.json');a=p.parse_args()
    request=json.loads(Path(a.request).read_text());mode=request['mode']
    if mode not in ('scripted','llm'):raise ValueError('Explicit mode required')
    model=Model(mode,request['model'],base_url=request['api_base_url'])
    model.trace_v4=request.get('trace_v4',False)
    relay=(TimedRelay if model.trace_v4 else Relay)(request['relay'],request['run_id'],request['tasks'])
    try:run(a.role,request,model,relay)
    except Exception as exc:
        emit('role_error',logical_role=a.role,error_type=type(exc).__name__)
        if a.role!='coordinator':
            try:relay.send('coordinator',envelope(a.role,'error','error',{'role':a.role,'error_type':type(exc).__name__}))
            except Exception:pass
        raise

if __name__=='__main__':main()
