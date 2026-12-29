"""Validated E4 schedules and shared private-network restoration boundaries."""
from collections import Counter
import json

SCHEMES={'Direct':None,'Tool-near-agent':'node4','Tool-near-db':'node1','Tool-remote':'node3'}
LOADS=('aggregate','row_analysis')


def groups(document=None):
    if document is None:
        rows=[{'block':0,'scheme':scheme,'extra_rtt_ms':rtt,'load':load}
              for scheme in SCHEMES for rtt in (0,50) for load in LOADS]
    else:
        rows=document.get('schedule',[])
        if document.get('status')!='future_protocol_frozen_not_executed' or document.get('blocks')!=3 or len(rows)!=48:raise ValueError('Frozen complete three-block schedule required')
        if [r.get('order') for r in rows]!=list(range(1,49)):raise ValueError('Schedule order mismatch')
        expected=Counter((b,s,r,l) for b in (1,2,3) for s in SCHEMES for r in (0,50) for l in LOADS)
        if Counter((x.get('block'),x.get('scheme'),x.get('extra_rtt_ms'),x.get('load')) for x in rows)!=expected:raise ValueError('Missing/duplicate E4 factorial cell')
        if [x['block'] for x in rows]!=sorted(x['block'] for x in rows):raise ValueError('Blocks must be contiguous')
    output=[]
    for offset in range(0,len(rows),4):
        chunk=rows[offset:offset+4];block=chunk[0]['block'];scheme=chunk[0]['scheme']
        if any(r['block']!=block or r['scheme']!=scheme for r in chunk):raise ValueError('Task preparation group must be contiguous')
        group_id=(f'b{block}-' if block else '')+scheme.lower();rtt_groups=[]
        for index in (0,2):
            pair=chunk[index:index+2];rtt=pair[0]['extra_rtt_ms'];network_group=group_id+'-'+str(rtt)
            if pair[1]['extra_rtt_ms']!=rtt or {p['load'] for p in pair}!=set(LOADS):raise ValueError('Two loads must share one bounded network window')
            cells=[{'cell':network_group+'-'+p['load'].replace('_','-'),'block':block,'setup_group':group_id,
                    'network_group':network_group,'scheme':scheme,'rtt':rtt,'load':p['load'],
                    'group_first':i==0,'group_last':i==1} for i,p in enumerate(pair)]
            rtt_groups.append({'rtt':rtt,'network_group':network_group,'cells':cells})
        if {x['rtt'] for x in rtt_groups}!={0,50}:raise ValueError('Each setup must measure both RTT conditions')
        output.append({'block':block,'scheme':scheme,'setup_group':group_id,'rtt_groups':rtt_groups})
    return output


def cells(document=None):return [cell for group in groups(document) for network in group['rtt_groups'] for cell in network['cells']]
