import sys
from pathlib import Path
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'agent-executor'))
import task8_plan as planner


class PlacementPlannerTests(unittest.TestCase):
    def record(self):
        return {'run_id':'unit-profile','mode':'scripted','status':'ok','valid':True,'cleanup_ok':True,
                'messages':[{'source':a,'destination':b,'message_bytes':size} for a,b,size in [
                    ('coordinator','sql',100),('sql','coordinator',10000),
                    ('coordinator','analysis',3000),('analysis','coordinator',200),
                    ('coordinator','report',400),('report','coordinator',300)]]}

    def test_optimizer_co_places_heavy_neighbor_under_same_budget(self):
        plan=planner.plan(self.record())
        place=plan['recommended']['placement']
        self.assertEqual(place['coordinator'],place['sql'])
        self.assertEqual(plan['feasible_assignments'],6)
        self.assertLess(plan['recommended']['cross_actor_envelope_bytes'],plan['baseline']['cross_actor_envelope_bytes'])
        self.assertFalse(plan['latency_benefit_verified'])
        self.assertFalse(plan['physical_execution_verified'])

    def test_minimum_matches_all_feasible_candidates(self):
        plan=planner.plan(self.record())
        self.assertEqual(plan['recommended']['cross_actor_envelope_bytes'],min(c['cross_actor_envelope_bytes'] for c in plan['candidates']))
        for candidate in plan['candidates']:
            nodes=list(candidate['placement'].values())
            self.assertEqual(nodes.count('node1'),2)
            self.assertEqual(nodes.count('node2'),2)

    def test_failed_or_unclean_profiles_rejected(self):
        for field in ('valid','cleanup_ok'):
            row=self.record();row[field]=False
            with self.assertRaises(ValueError):planner.plan(row)

    def test_transport_includes_same_node_roles_behind_remote_egress(self):
        graph={('sql','coordinator'):{'envelope_bytes':100,'messages':1}}
        place={'coordinator':'node2','sql':'node2','analysis':'node1','report':'node1'}
        self.assertEqual(planner.score(graph,place)['cross_actor_envelope_bytes'],0)
        self.assertEqual(planner.transport_score(graph,place,{},'node1','node1')['estimated_private_application_bytes'],200)
        self.assertEqual(planner.transport_score(graph,place,{},'node1','node2')['estimated_private_application_bytes'],400)

    def test_measured_api_body_bytes_affect_transport_objective(self):
        row=self.record()
        row['workflow']={'cases':[{'coordinator_traces':[], 'stages':{'report':{'traces':[
            {'model':{'api_call':True,'http_request_body_bytes':100000,'http_response_body_bytes':2000}}]}}}]}
        plan=planner.plan(row)
        self.assertEqual(plan['transport']['model_api_body_bytes_by_role']['report'],102000)
        self.assertEqual(plan['recommended']['placement']['report'],'node1')
        row['workflow']['cases'][0]['stages']['report']['traces'][0]['model'].pop('http_response_body_bytes')
        with self.assertRaises(ValueError):planner.plan(row)

    def test_insufficient_slots_and_unmeasured_edges_rejected(self):
        graph=planner.graph_from_record(self.record())
        with self.assertRaises(ValueError):planner.optimize(graph,{'node1':1,'node2':2})
        row=self.record();row['messages'][0]['message_bytes']=0
        with self.assertRaises(ValueError):planner.plan(row)


if __name__=='__main__':unittest.main()
