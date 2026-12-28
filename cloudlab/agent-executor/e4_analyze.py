"""Validate complete E4 pilot cells against independent original-sales arithmetic."""
import argparse
from collections import Counter
import csv
import hashlib
import json
import math
from pathlib import Path

from e4_campaign import cells
from e4_data import reference


def analyze(root):
    result=json.loads((root/'raw/results/results.json').read_text())
    supervisor=json.loads((root/'supervisor.json').read_text())
    if result['status']!='completed' or supervisor['status']!='completed' or result['paid_model_calls']!=0:raise ValueError('Completed full E4 pilot required')
    wanted={x['cell']:x for x in cells()}
    if Counter(r['cell'] for r in result['samples'])!=Counter({k:1 for k in wanted}):raise ValueError('Incomplete/duplicate sixteen-cell matrix')
    if result['database']['node']!='node1' or result['database_private_files_removed'] is not True or result['unauthorized_network_probe']['unauthorized_tcp_allowed'] is not False:raise ValueError('Database placement/cleanup/private access failed')
    for setup in result['setup']:
        if not setup['invalid_query_selector_denied'] or not setup['safety']['statement_timeout_enforced'] or not all(setup['safety']['write_and_create_denied'].values()) or setup['safety']['tls']['ssl'] is not True:raise ValueError('Database security check failed')
        wanted_count=1 if setup['scheme']=='Direct' else 2
        if len({x['actor_uid'] for x in setup['identities']})!=wanted_count:raise ValueError('Tasks are not independent actors')
    rows=[];digests={};counts={}
    for sample in result['samples']:
        plan=wanted[sample['cell']];observation=sample['observed'];metrics=observation['metrics']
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
        if not math.isfinite(row['agent_end_to_end_ms']) or row['agent_end_to_end_ms']<0:raise ValueError('Invalid end-to-end duration')
        rows.append(row)
    for name in {p['scheme'].lower()+'-'+str(p['rtt']) for p in wanted.values()}:
        folder=root/('netem-'+name)
        cleanup=json.loads((folder/'cleanup.json').read_text())
        if cleanup['errors'] or cleanup['counter_errors']:raise ValueError('Netem incomplete restoration/evidence')
        calibration=json.loads((folder/'calibration.json').read_text())
        if len(calibration['checks'])!=40:raise ValueError('Incomplete host/Pod RTT matrix')
        if any(abs(c['increase_ms']-c['expected_increase_ms'])>3 for c in calibration['checks']):raise ValueError('RTT calibration mismatch')
    output=root/'analysis';output.mkdir(exist_ok=False)
    with (output/'samples.csv').open('w',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    checks={'status':'verified','cells':16,'n_per_cell':1,'paid_model_calls':0,'independent_result_arithmetic':True,
        'identical_raw_sql_result_sha256_across_schemes':digests,'database_write_create_and_timeout_checks':True,
        'independent_actor_ids':True,'database_private_files_removed':True,'private_netem_restored':True,
        'limitations':['One observation per cell; descriptive functionality/performance pilot only.',
            'Agent/Tool and database paths traverse shared egress/relay; same host is not direct DB loopback.',
            'execute_and_transfer_ms combines server execution and buffered transfer; fetch_materialize_ms is client row conversion.',
            'JSON representation sizes are not PostgreSQL wire bytes; physical NIC counters include background/control.',
            'Kubelet database CPU/memory snapshots cover full four-cell blocks, including idle/calibration, and may be coarse.',
            'Startup/dependency preparation is separately recorded, not included in ready Agent business latency.']}
    (output/'checks.json').write_text(json.dumps(checks,indent=2)+'\n')
    return checks


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('root',type=Path);a=p.parse_args();print(json.dumps(analyze(a.root)))
