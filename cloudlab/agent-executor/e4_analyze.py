"""Validate complete E4 pilot cells against independent original-sales arithmetic."""
import argparse
from collections import Counter
import csv
import hashlib
import json
import math
from pathlib import Path

from e4_campaign import cells
from e4_run import SCHEMES
from e4_data import reference
import e4_schedule


def analyze(root,repeat_plan=None):
    result=json.loads((root/'raw/results/results.json').read_text())
    supervisor=json.loads((root/'supervisor.json').read_text())
    if result['status']!='completed' or supervisor['status']!='completed' or result['paid_model_calls']!=0:raise ValueError('Completed full E4 pilot required')
    schedule=json.loads(repeat_plan.read_text()) if repeat_plan else None
    expected=e4_schedule.cells(schedule) if schedule else cells()
    wanted={x['cell']:x for x in expected}
    if Counter(r['cell'] for r in result['samples'])!=Counter({k:1 for k in wanted}):raise ValueError('Incomplete/duplicate frozen cell matrix')
    if schedule:
        digest=hashlib.sha256(repeat_plan.read_bytes()).hexdigest()
        if result.get('repeat_plan_sha256')!=digest:raise ValueError('Runtime used a different repeat plan')
        if len(result['setup'])!=12 or {s.get('setup_group') for s in result['setup']}!={x['setup_group'] for x in expected}:raise ValueError('Missing independent setup groups')
        identities=[identity for setup in result['setup'] for identity in setup['identities']]
        if len(identities)!=21 or any(len({i[key] for i in identities})!=21 for key in ('task_uid','actor_uid')):raise ValueError('Repetition blocks must create twenty-one independent Task/actor identities')
    if result['database']['node']!='node1' or result['database_private_files_removed'] is not True or result['unauthorized_network_probe']['unauthorized_tcp_allowed'] is not False:raise ValueError('Database placement/cleanup/private access failed')
    for setup in result['setup']:
        if not setup['invalid_query_selector_denied'] or not setup['safety']['statement_timeout_enforced'] or not all(setup['safety']['write_and_create_denied'].values()) or setup['safety']['tls']['ssl'] is not True:raise ValueError('Database security check failed')
        wanted_count=1 if setup['scheme']=='Direct' else 2
        if len({x['actor_uid'] for x in setup['identities']})!=wanted_count:raise ValueError('Tasks are not independent actors')
        places=setup['placement'];agents=[v for k,v in places.items() if k.endswith('-agent')];tools=[v for k,v in places.items() if k.endswith('-tool')]
        if len(agents)!=1 or agents[0]['node']!='node4':raise ValueError('SQL Agent physical placement drift')
        target=SCHEMES[setup['scheme']]
        if (target is None and tools) or (target is not None and (len(tools)!=1 or tools[0]['node']!=target)):raise ValueError('Tool physical placement drift')
    rows=[];digests={};counts={}
    for sample in result['samples']:
        plan=wanted[sample['cell']];observation=sample['observed'];metrics=observation['metrics']
        if sample['scheme']!=plan['scheme'] or sample['load']!=plan['load'] or sample['extra_rtt_ms']!=plan['rtt']:raise ValueError('Frozen condition identity drift')
        if sample['correct'] is not True or sample['paid_model_calls']!=0 or observation['result']!=reference(plan['load']):raise ValueError('Independent result arithmetic failed')
        if metrics['tls']['ssl'] is not True or metrics['raw_rows']!=(4 if plan['load']=='aggregate' else 10000):raise ValueError('TLS/real row count mismatch')
        if metrics['raw_result_json_bytes']>8*1024**2 or metrics['final_result_json_bytes']<=0:raise ValueError('Result limits')
        previous=digests.setdefault(plan['load'],metrics['raw_result_sha256'])
        if previous!=metrics['raw_result_sha256']:raise ValueError('Different SQL rows between placements/conditions')
        raw_measure=json.loads((root/(sample['cell']+'-measurement.json')).read_text())
        if raw_measure['result']!=sample:raise ValueError('Remote/local measurement record mismatch')
        delta=raw_measure['delta'];tx=sum(x['tx_bytes'] for x in delta.values());rx=sum(x['rx_bytes'] for x in delta.values())
        if tx<0 or rx<0 or len(delta)!=5:raise ValueError('Invalid five-worker counters')
        row={'scheme':plan['scheme'],'load':plan['load'],'extra_rtt_ms':plan['rtt'],'n':1,
            'agent_end_to_end_ms':observation['agent_end_to_end_ms'],
            'agent_tool_send_ack_ms':observation.get('agent_tool_metrics',{}).get('request_send_ack_ms'),
            'agent_tool_response_wait_ms':observation.get('agent_tool_metrics',{}).get('response_wait_ms'),
            **{k:metrics[k] for k in ('connect_and_tls_verify_ms','execute_and_transfer_ms','fetch_materialize_ms','analysis_ms','tool_business_ms','size_instrumentation_ms','raw_rows','raw_result_json_bytes','final_result_json_bytes','json_reduction_ratio')},
            'private_nic_tx_bytes':tx,'private_nic_rx_bytes':rx,'correct':True,'paid_model_calls':0}
        if schedule:
            if sample.get('block')!=plan['block'] or sample.get('setup_group')!=plan['setup_group']:raise ValueError('Frozen block identity drift')
            row.update(block=plan['block'],setup_group=plan['setup_group'])
        if plan['scheme']!='Direct':
            # Deterministic source-protocol serialization of the observed reply;
            # separate from in-actor measured raw/final sizes and NIC wire totals.
            setup=next(s for s in result['setup'] if s['scheme']==plan['scheme'] and (not schedule or s['setup_group']==plan['setup_group']))
            agent=next(k for k in setup['placement'] if k.endswith('-agent'))
            tool=next(k for k in setup['placement'] if k.endswith('-tool'))
            request={'work_id':'e4-'+sample['cell'],'load':plan['load']}
            response={k:v for k,v in observation.items() if k not in ('agent_tool_metrics','agent_end_to_end_ms')}
            compact=lambda item:json.dumps(item,separators=(',',':'))
            row['derived_agent_tool_request_body_bytes']=len(json.dumps({'to':tool,'msg':compact(request)}).encode())
            row['derived_tool_reply_json_bytes']=len(compact(response).encode())
            row['derived_tool_reply_relay_body_bytes']=len(json.dumps({'to':agent,'msg':compact(response)}).encode())
        else:
            row.update(derived_agent_tool_request_body_bytes=0,derived_tool_reply_json_bytes=0,derived_tool_reply_relay_body_bytes=0)
        if not math.isfinite(row['agent_end_to_end_ms']) or row['agent_end_to_end_ms']<0:raise ValueError('Invalid end-to-end duration')
        rows.append(row)
    for name in {p.get('network_group',p['scheme'].lower()+'-'+str(p['rtt'])) for p in wanted.values()}:
        folder=root/('netem-'+name)
        cleanup=json.loads((folder/'cleanup.json').read_text())
        if cleanup['errors'] or cleanup['counter_errors']:raise ValueError('Netem incomplete restoration/evidence')
        calibration=json.loads((folder/'calibration.json').read_text())
        if len(calibration['checks'])!=40:raise ValueError('Incomplete host/Pod RTT matrix')
        if any(abs(c['increase_ms']-c['expected_increase_ms'])>3 for c in calibration['checks']):raise ValueError('RTT calibration mismatch')
    output=root/'analysis';output.mkdir(exist_ok=False)
    with (output/'samples.csv').open('w',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    checks={'status':'verified','cells':len(wanted),'n_per_cell':3 if schedule else 1,'paid_model_calls':0,'independent_result_arithmetic':True,
        'identical_raw_sql_result_sha256_across_schemes':digests,'database_write_create_and_timeout_checks':True,
        'independent_actor_ids':True,'database_private_files_removed':True,'private_netem_restored':True,
        'limitations':['Three blocked observations per factorial combination; descriptive pilot-scale only.' if schedule else 'One observation per cell; descriptive functionality/performance pilot only.',
            'Agent/Tool and database paths traverse shared egress/relay; same host is not direct DB loopback.',
            'execute_and_transfer_ms combines server execution and buffered transfer; fetch_materialize_ms is client row conversion.',
            'JSON representation sizes are not PostgreSQL wire bytes; physical NIC counters include background/control.',
            'Intermediate Tool RPC byte fields are deterministic source-protocol reserializations of observed replies, including measurement metadata, not packet captures.',
            'Kubelet database CPU/memory snapshots cover full four-cell blocks, including idle/calibration, and may be coarse.',
            'Three blocks control some order trends but do not isolate cache, same-host resource contention or per-sandbox CPU throttling.' if schedule else 'Single fixed-order observations do not isolate cache, time trend, same-host resource contention or per-sandbox CPU throttling.',
            'Startup/dependency preparation is separately recorded, not included in ready Agent business latency.']}
    (output/'checks.json').write_text(json.dumps(checks,indent=2)+'\n')
    return checks


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('root',type=Path);p.add_argument('--repeat-plan',type=Path);a=p.parse_args();print(json.dumps(analyze(a.root,a.repeat_plan)))
