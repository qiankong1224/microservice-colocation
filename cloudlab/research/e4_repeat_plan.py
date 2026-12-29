"""Freeze a future repeat schedule after pilot success; deliberately no executor."""
import argparse
import hashlib
import json
from pathlib import Path
import random


def plan(checks,output):
    data=json.loads(checks.read_text())
    if data['status']!='verified' or data['cells']!=16:raise ValueError('Complete successful pilot required before planning repetitions')
    rng=random.Random(33241804);schemes=['Direct','Tool-near-agent','Tool-near-db','Tool-remote'];rng.shuffle(schemes);schedule=[]
    for block in range(3):
        sequence=schemes[block:]+schemes[:block]
        for position,scheme in enumerate(sequence):
            delays=[0,50] if (block+position)%2==0 else [50,0]
            for delay in delays:
                loads=['aggregate','row_analysis'];rng.shuffle(loads)
                for load in loads:schedule.append({'order':len(schedule)+1,'block':block+1,'scheme':scheme,'extra_rtt_ms':delay,'load':load})
    if len(schedule)!=48 or len({(s['block'],s['scheme'],s['extra_rtt_ms'],s['load']) for s in schedule})!=48:raise ValueError('Full three-block factorial required')
    report={'status':'future_protocol_frozen_not_executed','pilot_checks_sha256':hashlib.sha256(checks.read_bytes()).hexdigest(),
        'seed':33241804,'formal_cells':48,'blocks':3,'observations_per_cell':3,'schedule':schedule,
        'execution_allowed':False,'executor_supports_this_schedule':False,
        'required_before_execution':['new confirmed lease and read-only deployment/network inventory',
            'implement order-aware executor, smoke all layouts and freeze runtime hash before formal sampling',
            'reserve cleanup time, validate actual private interfaces and node capacity',
            'keep workload, final answer, dependency versions and fresh-connection policy constant',
            'publish all block failures; no selective retry of business results'],
        'primary_metric':'ready Agent end-to-end business latency, paired within complete blocks',
        'secondary_metrics':['five-worker NIC TX/RX with background windows','fresh connection/TLS and query+transfer time','startup/setup/cleanup separately','correctness and resource snapshots'],
        'stop_rules':['lease remaining below cleanup reserve: finish safe boundary and cleanup','wrong result/placement/network drift: stop, save evidence, no substitution','permission or credential cleanup failure: retain recovery lock'],
        'interpretation':'n=3 remains descriptive pilot-scale; no automatic significance or general speedup claim'}
    with output.open('x') as file:json.dump(report,file,indent=2);file.write('\n')
    return report


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--pilot-checks',type=Path,required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    print(json.dumps({k:v for k,v in plan(a.pilot_checks,a.output).items() if k!='schedule'},indent=2))
