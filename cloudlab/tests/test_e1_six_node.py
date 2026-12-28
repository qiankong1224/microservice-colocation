import argparse
from collections import Counter
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import re
import ast
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'agent-executor'))
import ax_runtime
import e1_plan as p
import e1_netem as netem
import e1_campaign as campaign
from e1_supervisor import infrastructure_key
import task8_scale as scale


def graph():
    edges=[]
    for b in scale.BRANCHES:
        edges.extend([('coordinator','sql_'+b),('sql_'+b,'analysis_'+b),
                      ('sql_'+b,'validator'),('analysis_'+b,'report')])
    edges.extend([('report','validator'),('validator','coordinator')])
    return {e:{'messages':1,'envelope_bytes':100} for e in edges}


def topology():
    return {'sites':{f'node{i}':('B' if i>=4 else 'A') for i in range(6)},
            'request_path':['$actor','node1'],'path_verified':False,
            'same_site_rtt_ms':0,'base_cross_site_rtt_ms':0,'bandwidth_mbps':1e12}


class SixNodePlanningTests(unittest.TestCase):
    def test_infrastructure_guard_detects_uid_or_location_drift(self):
        rows=[{'namespace':'ate-system','name':'ate-api-server-a','phase':'Running','uid':'api-1','node':'node5'},
              {'namespace':'ate-workers','name':'worker-new','phase':'Running','uid':'worker-1','node':'node2'}]
        first=infrastructure_key(rows)
        rows[1]['uid']='worker-2';self.assertEqual(first,infrastructure_key(rows))
        rows[0]['node']='node3';self.assertNotEqual(first,infrastructure_key(rows))
        rows[0]['node']='node5';rows[0]['uid']='api-2';self.assertNotEqual(first,infrastructure_key(rows))

    def test_remote_probe_programs_compile_including_nested_actor_script(self):
        scripts=[]
        def remote(c,node,code,*args,**kwargs):
            tree=ast.parse(code);scripts.append(code)
            for item in ast.walk(tree):
                if isinstance(item,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='probe' for t in item.targets):
                    compile(ast.literal_eval(item.value),'<actor probe>','exec')
            return b'{}'
        ready={'run_id':'coloc-123456789abc','metadata':{'roles':p.staged_placement()}}
        with patch.object(campaign.m,'remote',side_effect=remote):
            campaign.application_probe({},ready)
            campaign.pod_path_evidence({},ready['run_id'])
        self.assertGreaterEqual(len(scripts),2)

    def test_ping_summary_parses_linux_and_busybox(self):
        for text in ('rtt min/avg/max/mdev = 0.100/0.200/0.300/0.040 ms',
                     'round-trip min/avg/max = 50.100/50.200/50.300 ms'):
            match=re.search(campaign.PING_PATTERN,text)
            self.assertIsNotNone(match)
            self.assertIn(float(match.group(2)),(.2,50.2))

    def test_exact_capacity_space_and_no_duplicate_assignments(self):
        seen=set()
        for layout in p.assignments():
            self.assertEqual(Counter(layout.values()),Counter(p.CAPACITIES))
            seen.add(tuple(layout[r] for r in scale.ROLES))
        self.assertEqual(len(seen),22680)
        with self.assertRaises(ValueError):list(p.assignments(capacities={'node1':8}))

    def test_parallel_execution_and_central_relay_detour(self):
        compute=dict.fromkeys(scale.ROLES,10)
        close=dict.fromkeys(scale.ROLES,'node1')
        far=dict.fromkeys(scale.ROLES,'node4')
        self.assertAlmostEqual(p.simulate(close,graph(),topology(),compute,0)['predicted_workflow_ms'],50,places=5)
        a=p.score(close,graph(),topology(),compute,50)
        b=p.score(far,graph(),topology(),compute,50)
        self.assertEqual(b['cross_actor_envelope_bytes'],0)
        self.assertGreater(b['estimated_cross_site_application_bytes'],0)
        self.assertGreater(b['predicted_workflow_ms'],a['predicted_workflow_ms'])

    def test_calibrated_control_dependency_can_delay_same_site_requests(self):
        t=topology();t['request_roundtrip_ms_by_site']={'0':{'A':10,'B':10},'50':{'A':110,'B':260}}
        layout=dict.fromkeys(scale.ROLES,'node1');compute=dict.fromkeys(scale.ROLES,1)
        low=p.score(layout,graph(),t,compute,0);high=p.score(layout,graph(),t,compute,50)
        self.assertEqual(high['cross_actor_envelope_bytes'],0)
        self.assertGreater(high['predicted_workflow_ms'],low['predicted_workflow_ms'])

    def test_schedule_pairs_all_cells_in_each_complete_block(self):
        planned=p.schedule();self.assertEqual(len(planned['runs']),24)
        for block in range(1,4):
            self.assertEqual({(r['strategy'],r['extra_rtt_ms']) for r in planned['runs'] if r['block']==block},
                             {(s,d) for s in p.STRATEGIES for d in (0,50)})
        self.assertEqual(planned['model_api_budget'],0)

    def test_owned_shaping_has_matching_queue_control_and_watchdog(self):
        t={'interface':'enp4s0f1np1','private_ip':'10.10.1.2','destinations':['10.10.1.5/32','10.244.4.0/24']}
        zero,restore=netem.scripts(t,0,'a'*16)
        fifty,other=netem.scripts(t,50,'a'*16)
        self.assertEqual(zero.replace('delay 0ms','delay 25ms'),fifty)
        self.assertEqual(restore,other)
        self.assertIn('"$(cat /run/',restore)
        self.assertIn('--on-active=15m',fifty)
        for script in (zero,fifty,restore):
            r=subprocess.run(['bash','-n'],input=script,text=True,capture_output=True)
            self.assertEqual(r.returncode,0,r.stderr)
            for bad in ('eno1','ip addr add','ip route replace','iptables'):self.assertNotIn(bad,script)
        with self.assertRaises(ValueError):netem.scripts({**t,'destinations':['8.8.8.8/32']},50,'a'*16)
        with self.assertRaises(ValueError):netem.scripts(t,100,'a'*16)

    def test_session_uses_five_pools_only_when_explicit(self):
        with tempfile.TemporaryDirectory() as td:
            args=argparse.Namespace(exclusive_pools=True,context='unit',layout='split',outdir=Path(td),actor_count=9,node_slots=p.CAPACITIES)
            session=ax_runtime.Session(args)
            self.assertEqual(len(session.expected_nodes),6)
            self.assertEqual(sum(session.desired_counts.values()),9)
            self.assertEqual(len(session.pool_nodes),5)
            args.node_slots={**p.CAPACITIES,'node5':3}
            with self.assertRaises(ValueError):ax_runtime.Session(args)


if __name__=='__main__':unittest.main()
