"""Exact small-graph placement planner using measured application envelope bytes.

This plans actor placement under declared slot budgets, accounting for fixed
egress/relay locations. Application body bytes are NOT wire traffic or a
prediction of latency; protocol, control and background traffic are excluded.
"""
import argparse
from collections import Counter
import itertools
import hashlib
import json
from pathlib import Path

from task7_tools import ROLES


def graph_from_record(record):
    if record.get('status') != 'ok' or record.get('valid') is not True or record.get('cleanup_ok') is not True:
        raise ValueError('Use a completed, cleaned, QC-passed Task7 run')
    messages = record.get('messages')
    if not isinstance(messages,list) or not messages:
        raise ValueError('No measured communication graph')
    graph = {}
    for msg in messages:
        source,destination = msg['source'],msg['destination']
        if source not in ROLES or destination not in ROLES or source == destination:
            raise ValueError('Unexpected communication endpoint')
        size = msg['message_bytes']
        if type(size) is not int or size <= 0:
            raise ValueError('Invalid measured envelope byte count')
        edge = graph.setdefault((source,destination),{'messages':0,'envelope_bytes':0})
        edge['messages'] += 1
        edge['envelope_bytes'] += size
    return graph


def score(graph, placement):
    crossed = [v for (a,b),v in graph.items() if placement[a] != placement[b]]
    return {'cross_actor_envelope_bytes':sum(v['envelope_bytes'] for v in crossed),
            'cross_actor_messages':sum(v['messages'] for v in crossed)}



def model_api_bytes(record):
    counts={role:0 for role in ROLES}
    for case in record.get('workflow',{}).get('cases',[]):
        by_role={'coordinator':case.get('coordinator_traces',[])}
        by_role.update({r:v['traces'] for r,v in case.get('stages',{}).items()})
        for role,traces in by_role.items():
            for trace in traces:
                model=trace['model']
                if model.get('api_call'):
                    for key in ('http_request_body_bytes','http_response_body_bytes'):
                        value=model.get(key)
                        if type(value) is not int or value<0:
                            raise ValueError('Real-model profiles need measured API body byte counts')
                        counts[role]+=value
    return counts


def transport_score(graph,placement,api_bytes,proxy_node,relay_node):
    # Every message is uploaded by its sender and fetched by the receiver.
    relay_cost=sum(v['envelope_bytes']*((placement[a]!=proxy_node)+(placement[b]!=proxy_node)+2*(proxy_node!=relay_node))
                   for (a,b),v in graph.items())
    api_cost=sum(size for role,size in api_bytes.items() if placement[role]!=proxy_node)
    return {'estimated_private_application_bytes':relay_cost+api_cost,
            'relay_path_application_bytes':relay_cost,'model_api_path_body_bytes':api_cost}

def optimize(graph, capacities, api_bytes=None, proxy_node="node1", relay_node="node1"):
    if set(capacities) != {'node1','node2'} or any(type(v) is not int or v < 0 for v in capacities.values()):
        raise ValueError('Use explicit nonnegative node1/node2 actor slot budgets')
    if sum(capacities.values()) < len(ROLES):
        raise ValueError('Insufficient actor slot capacity')
    api_bytes=api_bytes or {r:0 for r in ROLES}
    if proxy_node not in capacities or relay_node not in capacities:raise ValueError('Unknown proxy/relay node')
    candidates=[]
    for assignment in itertools.product(sorted(capacities),repeat=len(ROLES)):
        counts=Counter(assignment)
        if any(counts[n]>capacities[n] for n in capacities):continue
        placement=dict(zip(ROLES,assignment))
        candidates.append({'placement':placement,**score(graph,placement),**transport_score(graph,placement,api_bytes,proxy_node,relay_node)})
    candidates.sort(key=lambda c:(c['estimated_private_application_bytes'],c['cross_actor_envelope_bytes'],c['cross_actor_messages'],
                                  tuple(c['placement'][r] for r in ROLES)))
    return candidates[0],candidates


def plan(record, capacities=None, proxy_node="node1", relay_node="node1"):
    capacities=capacities or {'node1':2,'node2':2}
    graph=graph_from_record(record)
    api=model_api_bytes(record)
    best,candidates=optimize(graph,capacities,api,proxy_node,relay_node)
    # Predeclared role-order round robin, never choose the worst layout after seeing results.
    baseline=dict(zip(ROLES,('node1','node2','node1','node2')))
    if any(Counter(baseline.values())[n]>capacities[n] for n in capacities):
        raise ValueError('Round-robin baseline does not fit the given budget')
    return {'source_run_id':record['run_id'],'source_mode':record['mode'],
            'objective':'minimize transport-aware private application bytes under actor slot budgets',
            'source_case_ids':record.get('case_ids'),'sql_context_bytes':record.get('sql_context_bytes',0),
            'golden_sha256':record.get('golden_sha256'),
            'source_profile_sha256':hashlib.sha256(json.dumps(record,sort_keys=True,ensure_ascii=False).encode()).hexdigest(),
            'transport':{'egress_node':proxy_node,'relay_node':relay_node,'model_api_body_bytes_by_role':api},
            'scope':'Application byte estimate through fixed egress/relay; excludes protocol headers, encryption, AX control and background traffic; not a latency model',
            'capacities':capacities,'baseline':{'placement':baseline,**score(graph,baseline),**transport_score(graph,baseline,api,proxy_node,relay_node)},
            'recommended':best,'feasible_assignments':len(candidates),'candidates':candidates,
            'graph':[{'source':a,'destination':b,**v} for (a,b),v in sorted(graph.items())],
            'physical_execution_verified':False,'latency_benefit_verified':False}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('result',type=Path)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--proxy-node',choices=('node1','node2'),default='node1')
    args=parser.parse_args()
    result=plan(json.loads(args.result.read_text()),proxy_node=args.proxy_node)
    args.output.write_text(json.dumps(result,indent=2,ensure_ascii=False)+'\n')
    print(json.dumps(result,ensure_ascii=False))


if __name__=='__main__':main()
