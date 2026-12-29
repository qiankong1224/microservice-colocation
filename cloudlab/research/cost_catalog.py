"""Export measured baselines with units/provenance, without inventing a joint fit."""
import argparse
import csv
import hashlib
import json
from pathlib import Path


def build(repo,output):
    evidence=repo/'cloudlab/evidence';e1=evidence/'2026-12-28-e1-six-node/summary.json'
    e2=evidence/'2026-12-28-e2-lifecycle/combined/analysis/summary.csv';e4=evidence/'2026-12-29-e4-tool-db/analysis/samples.csv'
    first=json.loads(e1.read_text())
    if first['verified_formal_runs']!=24 or first['api_calls']!=0:raise ValueError('Unexpected E1 completeness')
    with e2.open() as file:second=list(csv.DictReader(file))
    with e4.open() as file:fourth=list(csv.DictReader(file))
    if len(second)!=10 or any(int(r['n'])!=5 for r in second) or len(fourth)!=16 or any(r['correct']!='True' for r in fourth):raise ValueError('Verified complete E2/E4 baselines required')
    report={'status':'measured_baselines_exported','units':{'time':'ms','traffic':'bytes','money':'not_measured'},
        'input_sha256':{str(p.relative_to(repo)):hashlib.sha256(p.read_bytes()).hexdigest() for p in (e1,e2,e4)},
        'e1_cells':[{'placement':c['strategy'],'extra_rtt_ms':c['extra_rtt_ms'],'n':c['runs'],
                     **{k:c['metrics'][k]['mean'] for k in ('workflow_ms','startup_ms','cleanup_ms','lifecycle_ms','private_nic_tx_bytes')}} for c in first['cells']],
        'e2_cells':[{**{k:r[k] for k in ('environment','method')},'n':int(r['n']),
                     **{k:float(r[k]) for k in ('request_ready_and_work_ms','lifecycle_operational_ms','shared_setup_teardown_per_request_ms','lifecycle_with_shared_allocation_ms')}} for r in second],
        'e4_cells':[{'scheme':r['scheme'],'load':r['load'],'extra_rtt_ms':int(r['extra_rtt_ms']),'n':1,
                     **{k:float(r[k]) for k in ('agent_end_to_end_ms','connect_and_tls_verify_ms','execute_and_transfer_ms','fetch_materialize_ms','analysis_ms','private_nic_tx_bytes')},
                     **{k:int(r[k]) for k in ('raw_rows','raw_result_json_bytes','final_result_json_bytes')}} for r in fourth],
        'model_capability_matrix':None,'model_latency_ms':None,'model_cost':None,'queueing_cost_ms':None,
        'joint_model_fitted':False,'paid_model_calls':0,
        'limits':['Means from different workloads/batches are not additive per-request estimates',
                  'E2 Data Fresh installs fixed wheels; not pure Task creation',
                  'E2 Snapshot setup amortized in separate batch; final artifact retirement audited separately',
                  'E4 single observations include fresh TLS connections, no connection pooling',
                  'Reuse remains subject to controller-verified compatibility, irrespective of measured speed']}
    with output.open('x') as file:json.dump(report,file,indent=2);file.write('\n')
    return report


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--repo',type=Path,default=Path('.'));p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    r=build(a.repo,a.output);print(json.dumps({'e1_cells':len(r['e1_cells']),'e2_cells':len(r['e2_cells']),'e4_cells':len(r['e4_cells']),'joint_model_fitted':False}))
