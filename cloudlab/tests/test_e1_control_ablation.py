from collections import Counter
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'agent-executor'))
import e1_control_ablation as a


class ControlAblationTests(unittest.TestCase):
    def test_factorial_blocks_hold_layouts_fixed_across_api_sites(self):
        rows=a.schedule()['runs'];self.assertEqual(len(rows),48)
        expected=Counter((b,p,s,r) for b in (1,2,3) for p in a.PROFILES for s in a.STRATEGIES for r in (0,50))
        self.assertEqual(Counter((x['block'],x['api_profile'],x['strategy'],x['extra_rtt_ms']) for x in rows),expected)
        self.assertNotEqual(rows[0]['api_profile'],rows[16]['api_profile'])
        plan=a.fixed_plan();self.assertNotIn('topology',plan)
        self.assertTrue(all(set(v)=={'placement'} for v in plan['strategies'].values()))
        self.assertEqual(plan['fixture_copies'],100)

    def test_api_move_rejects_unplanned_nodes_before_any_remote_call(self):
        with patch.object(a,'idle') as idle:
            for node in ('node0','node1','node4','155.98.36.102'):
                with self.assertRaises(ValueError):a.api_move({},node)
            idle.assert_not_called()

    def test_only_api_is_exempted_from_cross_profile_uid_check(self):
        def pod(name,node,uid):return {'namespace':'ate-system','name':name,'uid':uid,'node':node,'phase':'Running'}
        one=[pod('ate-api-server-old','node5','api1'),pod('atenet-egress-fixed','node2','egress1')]
        two=[pod('ate-api-server-new','node3','api2'),pod('atenet-egress-fixed','node2','egress1')]
        self.assertEqual(a.other_infrastructure(one),a.other_infrastructure(two))
        two[1]['node']='node4';self.assertNotEqual(a.other_infrastructure(one),a.other_infrastructure(two))


if __name__=='__main__':unittest.main()
