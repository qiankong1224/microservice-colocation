from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'research'))
import dynamic_dag as d


class DynamicDagTests(unittest.TestCase):
    def test_topology_cardinality_capacity_and_no_launch_for_every_size(self):
        for branches,agents in ((1,5),(2,7),(3,9),(4,11),(6,15)):
            dag=d.generate(branches);capacity=d.capacities(branches)
            self.assertEqual(dag['agent_count'],agents);self.assertFalse(dag['execution_allowed'])
            self.assertEqual(d.validate(dag,capacity),agents<=9)
            with self.assertRaises(ValueError):d.validate(dag,{**capacity,'node1':99})
        self.assertEqual(d.candidate_count(d.capacities(3)),22680)

    def test_search_matches_small_exact_objective_and_preserves_slots(self):
        dag=d.generate(1);capacity=d.capacities(1);ids=[n['id'] for n in dag['nodes']]
        candidates=list(d.assignments(ids,capacity));self.assertEqual(len(candidates),120)
        best=min(d.objective(dag,p) for p in candidates)
        placement,value,_=d.local_search(dag,capacity)
        d.validate(dag,capacity,placement);self.assertAlmostEqual(value,best)
        self.assertEqual(placement,d.local_search(dag,capacity)[0])

    def test_logical_colocation_does_not_erase_proxy_route(self):
        self.assertGreater(d.edge_delay('node4','node4',1000,50),50)
        self.assertEqual(d.edge_delay('node2','node2',1000,50),0)
        dag=d.generate(1);dag['edges'].append({'source':'Quality','target':'Coordinator','bytes':1})
        with self.assertRaises(ValueError):d.validate(dag,d.capacities(1))


if __name__=='__main__':unittest.main()
