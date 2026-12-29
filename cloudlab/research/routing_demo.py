"""Synthetic capability routing on non-oracle BIRD features, no inference."""
import argparse
from dataclasses import asdict
import json
from pathlib import Path
import random

try:
    from .bird_prepare import csv_write
    from .routing_policies import POLICIES,route,synthetic_profiles,validate_observation
except ImportError:
    from bird_prepare import csv_write
    from routing_policies import POLICIES,route,synthetic_profiles,validate_observation


def demo(bird,output):
    import csv
    with (bird/'online_features.csv').open() as file:rows=[r for r in csv.DictReader(file) if r['dialect']=='sqlite']
    dbs=sorted({r['database_id'] for r in rows});random.Random(332418).shuffle(dbs)
    splits={'future_train':dbs[:7],'future_validation':dbs[7:9],'future_test':dbs[9:]}
    if len(dbs)!=11 or sum(map(len,splits.values()))!=11:raise ValueError('Eleven grouped databases required')
    memberships={db:split for split,db_list in splits.items() for db in db_list}
    split_rows=[{'task_id':r['task_id'],'database_id':r['database_id'],'future_partition':memberships[r['database_id']],
                 'all_dialects_group_together':True} for r in rows]
    decisions=[];profiles=synthetic_profiles()
    # All 500 rows exercise seven interfaces, NOT a benchmark of real models.
    for row in rows:
        features={k:(v if k=='agent_role' else int(v)) for k,v in row.items() if k not in ('dialect','task_id','database_id')}
        for policy in POLICIES:
            result=route(policy,features,profiles)
            decisions.append({'task_id':row['task_id'],'database_id':row['database_id'],
                **{k:result[k] for k in ('policy','selected_model','verification_model','predicted_probability','quality_target_met_by_prediction',
                                       'estimated_latency_ms','estimated_cost_units','actual_model_calls','semantic_quality_verified')},
                'capabilities_and_predictions':'synthetic/untrained; not measured quality or service cost'})
    synthetic_observation={'task_id':'synthetic-fixture','database_id':'synthetic-db','role':'SQL','model_id':'mock-cheap','prompt_version':'mock-v1',
        'execution_correct':True,'semantic_correct':False,'input_tokens':None,'output_tokens':None,'latency_ms':None,'cost':None,
        'error_type':'wrong_business_filter','observation_source':'synthetic'}
    validate_observation(synthetic_observation)
    output.mkdir(parents=True,exist_ok=False);csv_write(output/'decisions-synthetic.csv',decisions);csv_write(output/'future-grouped-split.csv',split_rows)
    (output/'observation-synthetic.json').write_text(json.dumps(synthetic_observation,indent=2)+'\n')
    report={'status':'interfaces_exercised','policies':list(POLICIES),'decisions':len(decisions),'input_questions':500,
        'profile_source':'synthetic','profiles':[asdict(p) for p in profiles],'quality_predictor':'untrained feature heuristic, not fitted IRT',
        'actual_model_calls':0,'measured_model_observations':0,'models_trained':0,'future_partitions':splits,
        'partition_status':'prospective design only; no labels fitted or held-out score computed',
        'leakage_controls':['database-disjoint future split','same question/dialects remain in same group','gold SQL/difficulty/answers excluded from router input'],
        'caveat':'Using the entire Mini-Dev for preparation leaves no independent final benchmark; reserve a different untouched test set before publishing generalization claims'}
    (output/'summary.json').write_text(json.dumps(report,indent=2)+'\n');return report


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--bird',type=Path,required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    print(json.dumps(demo(a.bird,a.output),indent=2))
