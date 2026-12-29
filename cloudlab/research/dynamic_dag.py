"""Variable branch DAGs and bounded offline placement search, never AX launch.

Cost numbers are illustrative, not fitted E1 predictions. Exact enumeration
checks search quality under this same toy objective, not real runtime quality.
"""
import argparse
from collections import Counter
import csv
import json
import math
from pathlib import Path
import random

WORKERS=('node1','node2','node3','node4','node5')
VERIFIED_SLOTS={'node1':1,'node2':2,'node3':2,'node4':2,'node5':2}
BRANCHES=(1,2,3,4,6)


def generate(branch_count):
    if type(branch_count) is not int or branch_count not in BRANCHES:raise ValueError('Supported branch counts: 1,2,3,4,6')
    nodes=[{'id':'Coordinator','role':'Coordinator','illustrative_work_ms':10}];edges=[]
    for i in range(branch_count):
        sql=f'SQL_{i+1}';analysis=f'Analysis_{i+1}'
        nodes.extend([{'id':sql,'role':'SQL','illustrative_work_ms':25},
                      {'id':analysis,'role':'Analysis','illustrative_work_ms':30}])
        edges.extend([{'source':'Coordinator','target':sql,'bytes':256},
                      {'source':sql,'target':analysis,'bytes':12000+4000*i},
                      {'source':analysis,'target':'Report','bytes':512}])
    nodes.extend([{'id':'Report','role':'Report','illustrative_work_ms':15},{'id':'Quality','role':'Quality','illustrative_work_ms':20}])
    edges.append({'source':'Report','target':'Quality','bytes':512})
    return {'branch_count':branch_count,'agent_count':len(nodes),'nodes':nodes,'edges':edges,
        'execution_allowed':False,'actual_model_calls':0,'scope':'offline DAG only; no runtime resource allocation'}


def capacities(branch_count):
    if branch_count==1:return {w:1 for w in WORKERS}
    if branch_count==2:return dict(zip(WORKERS,(1,2,2,1,1)))
    if branch_count==3:return dict(VERIFIED_SLOTS)
    if branch_count==4:return dict(zip(WORKERS,(2,3,2,2,2)))
    if branch_count==6:return {w:3 for w in WORKERS}
    raise ValueError('Unsupported branch count')


def validate(dag,capacity,placement=None):
    ids=[n['id'] for n in dag['nodes']]
    if len(ids)!=len(set(ids)) or dag['agent_count']!=len(ids) or len(ids)!=2*dag['branch_count']+3:raise ValueError('DAG role cardinality')
    if set(capacity)!=set(WORKERS) or any(type(v) is not int or v<0 for v in capacity.values()) or sum(capacity.values())!=len(ids):raise ValueError('Exact integer capacity required')
    seen=set()
    for node in ids:
        if any(e['source'] not in seen for e in dag['edges'] if e['target']==node):raise ValueError('DAG must have verified topological order')
        seen.add(node)
    if any(e['source'] not in seen or e['target'] not in seen or type(e['bytes']) is not int or e['bytes']<0 for e in dag['edges']):raise ValueError('Invalid edge')
    if placement is not None:
        if set(placement)!=set(ids) or dict(Counter(placement.values()))!={w:c for w,c in capacity.items() if c}:raise ValueError('Placement capacity mismatch')
    return all(capacity[w]<=VERIFIED_SLOTS[w] for w in WORKERS)


def candidate_count(capacity):
    result=math.factorial(sum(capacity.values()))
    for count in capacity.values():result//=math.factorial(count)
    return result


def assignments(ids,capacity):
    remaining=dict(capacity);current={}
    def visit(i):
        if i==len(ids):yield dict(current);return
        for worker in WORKERS:
            if remaining[worker]:
                remaining[worker]-=1;current[ids[i]]=worker
                yield from visit(i+1)
                remaining[worker]+=1
    yield from visit(0)


def edge_delay(source,target,nbytes,rtt_ms):
    # Explicit proxy two-leg serialization even if logical roles are colocated.
    # Does NOT model observed GetActor/metadata-PG control loops; no E1 claim.
    proxy='node2'
    def leg(a,b):
        if a==b:return 0.
        cross=(a in WORKERS[:3])!=(b in WORKERS[:3])
        return .10+(rtt_ms/2 if cross else 0)+nbytes/125000
    return leg(source,proxy)+leg(proxy,target)


def objective(dag,placement,rtt_ms=50):
    completed={}
    for node in dag['nodes']:
        waits=[completed[e['source']]+edge_delay(placement[e['source']],placement[node['id']],e['bytes'],rtt_ms)
               for e in dag['edges'] if e['target']==node['id']]
        completed[node['id']]=max(waits,default=0)+node['illustrative_work_ms']
    return max(completed.values())


def greedy(dag,capacity,rtt_ms):
    placement={};remaining=dict(capacity)
    for node in dag['nodes']:
        def incremental(worker):
            return sum(edge_delay(placement[e['source']],worker,e['bytes'],rtt_ms) for e in dag['edges'] if e['target']==node['id'])
        worker=min((w for w in WORKERS if remaining[w]),key=lambda w:(incremental(w),w))
        placement[node['id']]=worker;remaining[worker]-=1
    return placement


def local_search(dag,capacity,rtt_ms=50,seed=332418,restarts=4):
    validate(dag,capacity);ids=[n['id'] for n in dag['nodes']];rng=random.Random(seed)
    best=None;best_score=math.inf;evaluations=0
    for restart in range(restarts):
        if restart==0:current=greedy(dag,capacity,rtt_ms)
        else:
            slots=[w for w in WORKERS for _ in range(capacity[w])];rng.shuffle(slots);current=dict(zip(ids,slots))
        score=objective(dag,current,rtt_ms);evaluations+=1
        for _ in range(50):
            next_placement=None;next_score=score
            for i,a in enumerate(ids):
                for b in ids[i+1:]:
                    if current[a]==current[b]:continue
                    swapped=dict(current);swapped[a],swapped[b]=swapped[b],swapped[a]
                    value=objective(dag,swapped,rtt_ms);evaluations+=1
                    if value<next_score-1e-9:next_placement=swapped;next_score=value
            if next_placement is None:break
            current=next_placement;score=next_score
        if score<best_score:best=current;best_score=score
    validate(dag,capacity,best)
    return best,best_score,evaluations


def demo(output):
    output.mkdir(parents=True,exist_ok=False);results=[]
    for branches in BRANCHES:
        dag=generate(branches);capacity=capacities(branches);fits=validate(dag,capacity)
        layout,score,evaluations=local_search(dag,capacity);count=candidate_count(capacity);exact=None;exact_evaluated=0
        if count<=25000:
            ids=[n['id'] for n in dag['nodes']];exact=math.inf
            with (output/f'candidates-{dag["agent_count"]}.csv').open('x',newline='') as file:
                writer=csv.DictWriter(file,fieldnames=['layout_json','illustrative_critical_path_ms']);writer.writeheader()
                for candidate in assignments(ids,capacity):
                    cost=objective(dag,candidate);exact=min(exact,cost);exact_evaluated+=1
                    writer.writerow({'layout_json':json.dumps(candidate,separators=(',',':'),sort_keys=True),'illustrative_critical_path_ms':cost})
            if exact_evaluated!=count:raise ValueError('Enumeration count mismatch')
        row={'branch_count':branches,'agent_count':dag['agent_count'],'capacity':capacity,'fits_previously_verified_slots':fits,
            'capacity_source':'historically verified slot ceiling' if fits else 'hypothetical offline capacity, never deployed',
            'candidate_count':count,'exact_candidates_evaluated':exact_evaluated,'exact_objective_ms':exact,
            'heuristic_objective_ms':score,'heuristic_optimality_gap_percent':100*(score-exact)/exact if exact else None,
            'heuristic_evaluations':evaluations,'placement':layout,'execution_allowed':False,
            'cost_source':'illustrative synthetic, not calibrated','actual_model_calls':0}
        (output/f'dag-{dag["agent_count"]}.json').write_text(json.dumps(dag,indent=2)+'\n');results.append(row)
    report={'status':'offline_prepared','results':results,'network_extra_rtt_ms':50,'seed':332418,'max_restarts':4,
            'max_local_steps':50,'actual_AX_tasks_created':0,'actual_model_calls':0,
            'limitations':['No live lease','No concurrency/queueing/interference model','Proxy/control-path costs illustrative, not validated predictions','No model quality optimization performed']}
    (output/'summary.json').write_text(json.dumps(report,indent=2)+'\n');return report


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--output',type=Path,required=True);a=p.parse_args();r=demo(a.output)
    print(json.dumps(r,indent=2))
