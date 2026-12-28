"""Fixed paired Task8 schedule and bounded execution; never resume silently.

Each run has three questions; a pair, rather than a question, is the comparison
unit. A failed run stops the batch and remains in the append-only journal.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import hashlib
import json
from pathlib import Path
import random
import time

import task8_measure as m


def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()


def make_schedule(plans):
    rng=random.Random(1208);blocks=[]
    for context in (0,131072):
        orders=[['baseline','recommended'],['recommended','baseline']]*4
        rng.shuffle(orders)
        for i,order in enumerate(orders):
            blocks.append({'pair_id':f'scripted-{context}-{i+1:02d}','mode':'scripted',
                           'context_bytes':context,'order':order,'plan':plans[f'scripted-{context}']})
    rng.shuffle(blocks)
    # Model requests have a separate cap; balance order as closely as 3 pairs permit.
    for i,order in enumerate((['baseline','recommended'],['recommended','baseline'],['baseline','recommended'])):
        blocks.append({'pair_id':f'llm-0-{i+1:02d}','mode':'llm','context_bytes':0,
                       'order':order,'plan':plans['llm-0']})
    return {'created_at':dt.datetime.now(dt.timezone.utc).isoformat(),'seed':1208,'pairs':blocks,
            'pair_is_statistical_unit':True,'api_calls_cap_including_profile':90,
            'exclusions':'no latency exclusions; stop on first failed run or QC/cleanup/network drift',
            'scope':'fixed 2+2 actor slots; application-context stress is scripted-only; no netem'}


def api_calls(record):
    return sum(bool(t['model'].get('api_call')) for c in record.get('workflow',{}).get('cases',[])
               for traces in [c.get('coordinator_traces',[]),*[s['traces'] for s in c.get('stages',{}).values()]] for t in traces)


def guard(c,baseline):
    def node_check(node):
        wanted=list(baseline[node]['addresses'])
        peer='node2' if node=='node1' else 'node1'
        peer_ip=c['NODE'+str(m.cl.NODES.index(peer))+'_IP']
        code=f'''import json,subprocess,shutil
from pathlib import Path
interfaces=json.loads(subprocess.check_output(['ip','-j','address']))
routes=json.loads(subprocess.check_output(['ip','-j','route','show','default']))
addresses={{i['ifname']:sorted((a['family'],a['local'],a['prefixlen']) for a in i.get('addr_info',[])) for i in interfaces if i['ifname'] in {wanted!r}}}
state={{'addresses':addresses,'default':[{{k:r.get(k) for k in ('dst','gateway','dev','prefsrc')}} for r in routes]}}
disk=shutil.disk_usage('{m.REMOTE}')
out={{'network':state,'free_disk_bytes':disk.free}}
if '{node}'!='node0':
 route=json.loads(subprocess.check_output(['ip','-j','route','get','{peer_ip}']))[0]
 public={{x['dev'] for x in json.loads(subprocess.check_output(['ip','-j','route','show','default']))}}
 dev=route['dev'];assert dev not in public,'private NIC must not be the default-route interface'
 out['private_interface']=dev
 q=json.loads(subprocess.check_output(['tc','-j','qdisc','show','dev',dev]))
 out['private_root_qdisc']=[x['kind'] for x in q if x.get('root')]
 assert out['private_root_qdisc']==['mq'] and not any(x['kind']=='netem' for x in q)
assert disk.free>=15*1024**3,'Disk safety margin below 15GiB'
print(json.dumps(out))
'''
        state=json.loads(m.remote(c,node,code))
        if state.pop('network')!=baseline[node]:raise ValueError('Original addresses/default route changed')
        return node,state
    with ThreadPoolExecutor(max_workers=3) as pool:values=dict(pool.map(node_check,m.cl.NODES))
    return {'at_utc':dt.datetime.now(dt.timezone.utc).isoformat(),'network_unchanged':True,
            'network_baseline_sha256':hashlib.sha256(json.dumps(baseline,sort_keys=True).encode()).hexdigest(),'nodes':values}


def execute(c,schedule_path,out,key_file,baseline_path,profile_path):
    schedule=json.loads(schedule_path.read_text());baseline=json.loads(baseline_path.read_text())
    used_calls=api_calls(json.loads(profile_path.read_text()))
    journal=out/'formal-journal.jsonl';journal.parent.mkdir(parents=True,exist_ok=True)
    frozen={str(m.HERE/name):sha(m.HERE/name) for name in ('ax_runtime.py','placement.py','relay.py','task7_data.py','task7_tools.py','fixtures/task7-golden.json','task7_agent.py','task7_run.py','task8_native.py','task8_plan.py','task8_measure.py','task8_batch.py')}
    summary={'status':'running','schedule_sha256':sha(schedule_path),'profile_api_calls':used_calls,
             'api_calls_used':used_calls,'completed_pairs':0,'source_hashes':frozen,'events':[]}
    def emit(event):
        summary['events'].append(event)
        with journal.open('a') as f:f.write(json.dumps(event)+'\n');f.flush()
        (out/'batch-status.json').write_text(json.dumps(summary,indent=2)+'\n')
        print(json.dumps(event),flush=True)
    # Refuse accidental repeated billable execution, including a previous partial run.
    with journal.open('x'):pass
    try:
        with m.Connections(c) as connections:
            c=dict(c);c['_rpc']=connections
            for block in schedule['pairs']:
                if any(sha(Path(p))!=v for p,v in frozen.items()):raise ValueError('Frozen experimental source changed')
                if block['mode']=='llm' and used_calls+30>schedule['api_calls_cap_including_profile']:
                    emit({'event':'pair_skipped_api_budget','pair_id':block['pair_id'],'api_calls_used':used_calls});break
                emit({'event':'pre_pair_guard','pair_id':block['pair_id'],'state':guard(c,baseline)})
                plan_path=Path(block['plan']['path'])
                if sha(plan_path)!=block['plan']['sha256']:raise ValueError('Frozen plan changed')
                for variant in block['order']:
                    emit({'event':'run_started','pair_id':block['pair_id'],'variant':variant,'mode':block['mode'],'context_bytes':block['context_bytes'],'at_utc':dt.datetime.now(dt.timezone.utc).isoformat()})
                    result=m.measure(c,plan_path,variant,block['context_bytes'],block['mode'],out,key_file,label=block['pair_id'])
                    record=json.loads((out/result['run_id']/'task7-result.json').read_text())
                    calls=api_calls(record);used_calls+=calls;summary['api_calls_used']=used_calls
                    if used_calls>schedule['api_calls_cap_including_profile']:raise ValueError('API call budget exceeded')
                    emit({'event':'run_completed','pair_id':block['pair_id'],'variant':variant,'result':result,'api_calls':calls})
                summary['completed_pairs']+=1
                emit({'event':'pair_completed','pair_id':block['pair_id'],'state':guard(c,baseline)})
        summary['status']='completed'
        emit({'event':'batch_completed','completed_pairs':summary['completed_pairs'],'api_calls_used':used_calls})
    except BaseException as exc:
        summary['status']='failed'
        emit({'event':'batch_failed','error_type':type(exc).__name__,'api_calls_used_before_failed_run':used_calls,
              'failed_real_run_additional_calls_unknown_max':15})
        raise
    return summary


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config',type=Path,required=True);p.add_argument('--schedule',type=Path,required=True)
    p.add_argument('--outdir',type=Path,required=True);p.add_argument('--key-file',type=Path,required=True)
    p.add_argument('--network-baseline',type=Path,required=True);p.add_argument('--profile',type=Path,required=True)
    a=p.parse_args();execute(m.cl.config(a.config),a.schedule,a.outdir,a.key_file,a.network_baseline,a.profile)

if __name__=='__main__':main()
