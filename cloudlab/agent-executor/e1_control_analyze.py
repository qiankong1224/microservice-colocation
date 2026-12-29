"""Independent checks and complete-block analysis of the API-site ablation."""
import argparse
from collections import Counter,defaultdict
import csv
import hashlib
import json
from pathlib import Path
import statistics as st

import e1_analyze
from e1_control_ablation import PROFILES,STRATEGIES,other_infrastructure
from e1_supervisor import infrastructure_key


def analyze(root,output):
    plan=json.loads((root/'plan.json').read_text());schedule=json.loads((root/'schedule.json').read_text())['runs']
    raw=(root/'formal-journal.jsonl').read_bytes();events=[json.loads(line) for line in raw.splitlines()]
    fields=('block','api_profile','api_node','strategy','extra_rtt_ms')
    expected=[tuple(r[k] for k in fields) for r in schedule]
    for kind in ('run_started','run_completed'):
        observed=[tuple(e[k] for k in fields) for e in events if e['event']==kind]
        if observed!=expected[:len(observed)]:raise ValueError('Formal order is not a frozen prefix')
    complete=[e for e in events if e['event']=='run_completed'];rows=[];traces={}
    baseline=other_infrastructure(json.loads((root/'infrastructure-baseline.json').read_text()))
    if len({e['result']['run_id'] for e in complete})!=len(complete):raise ValueError('Duplicate run identity')
    for event in complete:
        row,trace=e1_analyze.verify(root,event,plan,ablation=True);run=row['run_id']
        infra=json.loads((root/('infra-'+run+'.json')).read_text());before=infra['before'];after=infra['after']
        if infrastructure_key(before)!=infrastructure_key(after) or other_infrastructure(before)!=baseline:raise ValueError('Non-API infrastructure drift')
        api=[p for p in before if p['name'].startswith('ate-api-server-') and p['phase']=='Running']
        if len(api)!=1 or api[0]['node']!=PROFILES[event['api_profile']] or event['api_node']!=PROFILES[event['api_profile']]:raise ValueError('API placement evidence mismatch')
        if event['result']['ready_hook_evidence']['api_profile']!=event['api_profile']:raise ValueError('Measurement guard profile mismatch')
        rows.append(row);traces[run]=trace
    counts=Counter(r['block'] for r in rows);blocks=[b for b in (1,2,3) if counts[b]==16]
    primary=[r for r in rows if r['block'] in blocks]
    groups=defaultdict(list)
    for row in rows:row['in_primary']=row['block'] in blocks
    for row in primary:groups[row['api_profile'],row['strategy'],row['extra_rtt_ms']].append(row)
    metrics=('workflow_ms','private_nic_tx_bytes','private_nic_rx_bytes','startup_ms','cleanup_ms','lifecycle_ms','cross_actor_envelope_bytes','cross_site_actor_bytes')
    cells=[]
    for (profile,strategy,rtt),items in sorted(groups.items()):
        cells.append({'api_profile':profile,'strategy':strategy,'extra_rtt_ms':rtt,'n':len(items),
            'metrics':{k:{'mean':st.mean(r[k] for r in items),'min':min(r[k] for r in items),'max':max(r[k] for r in items)} for k in metrics}})
    paired=[]
    for block in blocks:
        for strategy in STRATEGIES:
            for rtt in (0,50):
                by_profile={r['api_profile']:r for r in primary if r['block']==block and r['strategy']==strategy and r['extra_rtt_ms']==rtt}
                a=by_profile['api_cross_site'];b=by_profile['api_same_site']
                paired.append({'block':block,'strategy':strategy,'extra_rtt_ms':rtt,'cross_site_api_ms':a['workflow_ms'],'same_site_api_ms':b['workflow_ms'],
                    'same_minus_cross_ms':b['workflow_ms']-a['workflow_ms'],'same_minus_cross_private_tx_bytes':b['private_nic_tx_bytes']-a['private_nic_tx_bytes']})
    output.mkdir(parents=True,exist_ok=False)
    for name,items in (('runs.csv',rows),('paired-api-effect.csv',paired)):
        if items:
            with (output/name).open('x',newline='') as file:
                writer=csv.DictWriter(file,fieldnames=list(items[0]));writer.writeheader();writer.writerows(items)
    summary={'verified_runs':len(rows),'complete_blocks':blocks,'primary_runs':len(primary),'questions_passed':sum(r['questions_passed'] for r in primary),
        'api_calls':0,'cells':cells,'excluded_partial_runs':[r['run_id'] for r in rows if not r['in_primary']],
        'journal_sha256':hashlib.sha256(raw).hexdigest(),'scope':'New-lease API-site intervention; n<=3 per cell, descriptive pilot-scale',
        'limitations':['API rollout changes pod identity and cache state; same-site does not mean same host','No per-RPC causal attribution','Node contention and sandbox throttling not fully isolated','Physical NIC totals include control/background; no historical runs pooled']}
    (output/'summary.json').write_text(json.dumps(summary,indent=2)+'\n');(output/'timelines.json').write_text(json.dumps(traces,indent=2)+'\n')
    return summary


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('root',type=Path);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    r=analyze(a.root,a.output);print(json.dumps({k:r[k] for k in ('verified_runs','complete_blocks','primary_runs','questions_passed','api_calls')}))
