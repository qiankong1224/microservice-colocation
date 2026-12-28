"""Exact five-worker E1 planning with an explicit relay request/poll simulator.

Predictions are hypotheses, never measurements. A topology input must describe
the observed worker-to-relay request path, including fixed proxy hops. The
simulator preserves blocking send acknowledgements and three parallel branches.
It omits TCP setup, queue contention and poll timeouts unless calibrated into
the supplied hop costs; compare predictions with physical path probes first.
"""
import argparse
from collections import Counter, defaultdict, deque
import csv
import hashlib
import heapq
import itertools
import json
import math
from pathlib import Path
import random

from task8_scale import ROLES, BRANCHES, validate_roles

CAPACITIES = {f'node{i}': (1 if i == 1 else 2) for i in range(1, 6)}
STRATEGIES = ('staged', 'balanced_random', 'actor_cut', 'network_aware')


def staged_placement():
    groups=[('coordinator',),('sql_region','sql_product'),('sql_day','validator'),('analysis_region','analysis_product'),('analysis_day','report')]
    return {r:'node'+str(i) for i,g in enumerate(groups,1) for r in g}


def assignments(roles=ROLES, capacities=None):
    capacities = capacities or CAPACITIES
    if any(type(v) is not int or v < 0 for v in capacities.values()) or sum(capacities.values()) != len(roles):
        raise ValueError('Exact nonnegative capacities summing to the role count required')
    nodes = tuple(capacities)
    def place(remaining, index, partial):
        node = nodes[index]
        if index == len(nodes)-1:
            yield {**partial, **dict.fromkeys(remaining, node)}
            return
        for group in itertools.combinations(remaining, capacities[node]):
            chosen = set(group)
            yield from place(tuple(r for r in remaining if r not in chosen), index+1,
                             {**partial, **dict.fromkeys(group, node)})
    yield from place(tuple(roles), 0, {})


def validate_topology(t):
    if set(t['sites']) != {'node'+str(i) for i in range(6)}:
        raise ValueError('All six physical nodes need explicit sites, including infrastructure')
    if {n for n,s in t['sites'].items() if s == 'A' and n != 'node0'} != {'node1','node2','node3'} or {n for n,s in t['sites'].items() if s == 'B'} != {'node4','node5'}:
        raise ValueError('E1 site partition differs from the declared experiment')
    if not isinstance(t.get('path_verified'), bool):
        raise ValueError('Explicit path verification state required')
    path=t['request_path']
    if not isinstance(path,list) or len(path)<2 or path[0]!='$actor' or path[-1] not in t['sites'] or any(n not in t['sites'] and n!='$actor' for n in path):
        raise ValueError('Explicit actor-to-relay physical hop sequence required')
    for key in ('same_site_rtt_ms','base_cross_site_rtt_ms','bandwidth_mbps'):
        if not isinstance(t[key],(int,float)) or not math.isfinite(t[key]) or t[key] < 0 or (key=='bandwidth_mbps' and t[key]==0):
            raise ValueError('Finite, nonnegative calibrated network costs required')
    for key in ('request_overhead_ms','connect_round_trips'):
        value=t.get(key,0)
        if not isinstance(value,(int,float)) or not math.isfinite(value) or value<0:
            raise ValueError('Finite nonnegative request calibration required')
    if 'request_roundtrip_ms_by_site' in t:
        costs=t['request_roundtrip_ms_by_site']
        if set(costs)!={'0','50'} or any(set(v)!={'A','B'} for v in costs.values()) or any(not isinstance(v,(int,float)) or not math.isfinite(v) or v<0 for costs_by_site in costs.values() for v in costs_by_site.values()):
            raise ValueError('0/50ms prior HTTP calibration for both sites required')


def path_metrics(node, size, topology, extra_rtt):
    path=[node if n=='$actor' else n for n in topology['request_path']]
    hops=[(a,b) for a,b in zip(path,path[1:]) if a!=b]
    cross=sum(topology['sites'][a]!=topology['sites'][b] for a,b in hops)
    same=len(hops)-cross
    delay=(same*topology['same_site_rtt_ms']+cross*(topology['base_cross_site_rtt_ms']+extra_rtt))/2
    # Each distinct physical hop carries the application envelope once.
    transmission=len(hops)*size*8/(topology['bandwidth_mbps']*1000)
    return delay+transmission, len(hops), cross


def program(role, compute):
    if role=='coordinator':
        yield ('compute',compute[role])
        for b in BRANCHES:yield ('send','sql_'+b)
        yield ('receive',)
    elif role.startswith('sql_'):
        b=role[4:];yield ('receive',);yield ('compute',compute[role])
        yield ('send','analysis_'+b);yield ('send','validator')
    elif role.startswith('analysis_'):
        yield ('receive',);yield ('compute',compute[role]);yield ('send','report')
    elif role=='report':
        for _ in BRANCHES:yield ('receive',)
        yield ('compute',compute[role]);yield ('send','validator')
    else:
        for _ in range(4):yield ('receive',)
        yield ('compute',compute[role]);yield ('send','coordinator')


def simulate(placement, graph, topology, compute, extra_rtt):
    """Discrete events: POST arrival/ack and queued long-poll delivery are distinct."""
    pending={};queues=defaultdict(deque);events=[];serial=itertools.count();initial_polls=set()
    empirical=topology.get('request_roundtrip_ms_by_site')
    def overhead(role):
        if empirical:
            # This measured setup/service cost includes synchronous egress
            # identity/control/database dependencies. It is calibrated before
            # formal runs, not fitted to observed workflow completion times.
            measured=empirical[str(extra_rtt)][topology['sites'][placement[role]]]
            return max(0,measured-2*path_metrics(placement[role],0,topology,extra_rtt)[0])
        return topology.get('request_overhead_ms',0)
    def connect(role):
        # A new urllib connection opens a CONNECT stream even on an existing
        # atunnel HTTP/2 carrier. The response is awaited before HTTP payload.
        return 0 if empirical else topology.get('connect_round_trips',0)*2*path_metrics(placement[role],0,topology,extra_rtt)[0]
    processes={r:program(r,compute) for r in ROLES};finished={}
    def schedule(at,kind,role,payload=None):heapq.heappush(events,(at,next(serial),kind,role,payload))
    def deliver(at,role):
        if role in pending and queues[role]:
            size=queues[role].popleft();pending.pop(role)
            transfer=path_metrics(placement[role],size,topology,extra_rtt)[0]
            schedule(at+transfer,'advance',role)
    for role in ROLES:schedule(0,'advance',role)
    while events:
        at,_,kind,role,payload=heapq.heappop(events)
        if kind=='arrive':queues[role].append(payload);deliver(at,role);continue
        if kind=='poll':pending[role]=True;deliver(at,role);continue
        try:operation=next(processes[role])
        except StopIteration:finished[role]=at;continue
        if operation[0]=='compute':schedule(at+operation[1],'advance',role)
        elif operation[0]=='receive':
            # The poll travels to the relay even when its queue is already full.
            if role!='coordinator' and role not in initial_polls:
                # Peers have already posted their first poll before GO.
                initial_polls.add(role);schedule(at,'poll',role)
            else:
                schedule(at+connect(role)+path_metrics(placement[role],0,topology,extra_rtt)[0]+overhead(role),'poll',role)
        else:
            destination=operation[1];size=graph[role,destination]['envelope_bytes']
            forward=path_metrics(placement[role],size,topology,extra_rtt)[0]
            acknowledgement=path_metrics(placement[role],0,topology,extra_rtt)[0]
            schedule(at+connect(role)+forward+overhead(role),'arrive',destination,size)
            schedule(at+connect(role)+forward+acknowledgement+overhead(role),'advance',role)
    if set(finished)!=set(ROLES) or pending or any(queues.values()):
        raise ValueError('DAG/poll simulation deadlocked or left undelivered messages')
    return {'predicted_workflow_ms':finished['coordinator'], 'predicted_all_roles_ms':max(finished.values())}


def score(placement,graph,topology,compute,extra_rtt):
    logical_node=logical_site=logical_count=site_count=path_node=path_site=path_messages=0
    for (a,b),v in graph.items():
        size=v['envelope_bytes'];different=placement[a]!=placement[b]
        across=topology['sites'][placement[a]]!=topology['sites'][placement[b]]
        logical_node+=size*different;logical_count+=different
        logical_site+=size*across;site_count+=across
        for role in (a,b):
            _,hops,cross=path_metrics(placement[role],size,topology,extra_rtt)
            path_node+=hops*size;path_site+=cross*size;path_messages+=cross
    return {'cross_actor_envelope_bytes':logical_node,'cross_actor_messages':logical_count,
            'cross_site_actor_bytes':logical_site,'cross_site_actor_messages':site_count,
            'estimated_private_application_bytes':path_node,'estimated_cross_site_application_bytes':path_site,
            'cross_site_payload_hops':path_messages,**simulate(placement,graph,topology,compute,extra_rtt)}


def build(profile,topology,compute):
    validate_topology(topology)
    if set(compute)!=set(ROLES) or any(not isinstance(v,(int,float)) or not math.isfinite(v) or v<0 for v in compute.values()):
        raise ValueError('Profiled finite nonnegative tool times required for all nine roles')
    graph={}
    for edge in profile['graph']:
        a,b=edge['source'],edge['destination']
        if a not in ROLES or b not in ROLES or a==b or type(edge['envelope_bytes']) is not int or edge['envelope_bytes']<=0 or edge['messages']!=1 or (a,b) in graph:
            raise ValueError('One profiled envelope per declared DAG edge required')
        graph[a,b]=edge
    required={('coordinator','sql_'+b) for b in BRANCHES}|{('sql_'+b,'analysis_'+b) for b in BRANCHES}|{('sql_'+b,'validator') for b in BRANCHES}|{('analysis_'+b,'report') for b in BRANCHES}|{('report','validator'),('validator','coordinator')}
    if set(graph)!=required or profile.get('fixture_copies')!=100:raise ValueError('Expected unchanged 100-copy, fourteen-message workflow')
    candidates=[]
    for placement in assignments():
        candidates.append({'placement':placement,'0ms':score(placement,graph,topology,compute,0),'50ms':score(placement,graph,topology,compute,50)})
    if len(candidates)!=22680:raise ValueError('Candidate enumeration count differs')
    tie=lambda c:tuple(c['placement'][r] for r in ROLES)
    actor=min(candidates,key=lambda c:(c['50ms']['cross_actor_envelope_bytes'],tie(c)))
    transport=min(candidates,key=lambda c:(c['50ms']['estimated_private_application_bytes'],tie(c)))
    network=min(candidates,key=lambda c:(c['50ms']['predicted_workflow_ms'],c['50ms']['estimated_cross_site_application_bytes'],tie(c)))
    # Stage groups chosen before inspecting any performance measurements.
    staged=staged_placement()
    random_roles=list(ROLES);random.Random(332418).shuffle(random_roles)
    slots=[n for n,count in CAPACITIES.items() for _ in range(count)]
    random_placement=dict(zip(random_roles,slots))
    def entry(p):
        validate_roles(p,CAPACITIES)
        return {'placement':p,'0ms':score(p,graph,topology,compute,0),'50ms':score(p,graph,topology,compute,50)}
    selected={'staged':entry(staged),'balanced_random':entry(random_placement),'actor_cut':actor,'network_aware':network}
    return {'schema_version':1,'actor_count':9,'fixture_copies':100,'capacities':CAPACITIES,
            'feasible_assignments':len(candidates),'topology':topology,'compute_ms':compute,'graph':profile['graph'],
            'source_run_id':profile.get('source_run_id'),'strategies':selected,'transport_aware_offline':transport,
            'network_layout_policy':'Optimize for 50ms once, hold the same four layouts fixed at both RTT conditions',
            'physical_execution_verified':False,'scope':'Predictive discrete-event model, no TCP/link contention; requires empirical calibration'},candidates


def schedule(seed=332419):
    rng=random.Random(seed);rows=[]
    for block in range(1,4):
        conditions=[(s,rtt) for s in STRATEGIES for rtt in (0,50)];rng.shuffle(conditions)
        rows.extend({'block':block,'strategy':s,'extra_rtt_ms':rtt} for s,rtt in conditions)
    return {'seed':seed,'runs':rows,'model_api_budget':0,'minimum_cleanup_margin_seconds':1800,
            'primary_analysis':'Complete blocks of eight only; no pooling historical experiments; pilot n=3 per cell'}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('profile','topology','compute','output'):p.add_argument('--'+name,type=Path,required=True)
    args=p.parse_args();inputs={n:json.loads(getattr(args,n).read_text()) for n in ('profile','topology','compute')}
    plan,candidates=build(**inputs)
    plan['input_sha256']={n:hashlib.sha256(getattr(args,n).read_bytes()).hexdigest() for n in inputs}
    args.output.mkdir(parents=True,exist_ok=False)
    (args.output/'plan.json').write_text(json.dumps(plan,indent=2)+'\n')
    (args.output/'preregistration.json').write_text(json.dumps(schedule(),indent=2)+'\n')
    with (args.output/'candidates.csv').open('x',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=['candidate','extra_rtt_ms',*ROLES,*candidates[0]['0ms']]);writer.writeheader()
        for i,candidate in enumerate(candidates):
            for rtt in (0,50):writer.writerow({'candidate':i,'extra_rtt_ms':rtt,**candidate['placement'],**candidate[str(rtt)+'ms']})
    print(json.dumps({'candidates':len(candidates),'planned_runs':24,'path_verified':inputs['topology']['path_verified'],'output':str(args.output)}))


if __name__=='__main__':main()
