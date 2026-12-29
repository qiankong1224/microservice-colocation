"""Reproduce offline P2 preparation in a new output directory, zero model calls."""
import argparse
import json
from pathlib import Path

try:
    from . import bird_prepare,bird_oci,bird_eval,database_inventory,routing_demo,dynamic_dag
except ImportError:
    import bird_prepare,bird_oci,bird_eval,database_inventory,routing_demo,dynamic_dag


def run(state,output,download=False):
    if output.exists():raise ValueError('New output directory required; preserve prior results')
    state.mkdir(parents=True,exist_ok=True)
    bird_prepare.prepare(state,output/'bird',download)
    if download:bird_oci.prepare(state,postgres_dump=True)
    database_inventory.inspect(state,output/'bird/database-inventory.json')
    bird_eval.smoke(state,output/'bird/executor-smoke.json')
    bird_eval.publisher_regressions(state,output/'bird/publisher-regressions.json')
    routing_demo.demo(output/'bird',output/'routing');dynamic_dag.demo(output/'dynamic-dag')
    report={'status':'prepared','actual_model_calls':0,'actual_AX_tasks_created':0,'paid_api_calls':0,
            'postgresql_restored':False,'scope':'local dataset/feature preparation, bounded SQLite executor smoke, synthetic routing, offline DAG'}
    (output/'completion.json').write_text(json.dumps(report,indent=2)+'\n');return report


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--state',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--download',action='store_true');a=p.parse_args()
    print(json.dumps(run(a.state,a.output,a.download),indent=2))
