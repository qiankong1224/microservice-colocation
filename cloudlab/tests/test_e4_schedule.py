from collections import Counter
import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'agent-executor'))
import e4_schedule as s
import e4_campaign as campaign


class E4ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.plan=json.loads((Path(__file__).resolve().parents[1]/'evidence/2026-12-29-p2-offline/e4-future-repeat-plan.json').read_text())

    def test_three_blocks_preserve_all_cells_and_private_restoration_boundaries(self):
        cells=s.cells(self.plan);self.assertEqual(len(cells),48);self.assertEqual(len({c['cell'] for c in cells}),48)
        self.assertEqual(Counter(c['block'] for c in cells),{1:16,2:16,3:16})
        for i in range(0,48,2):
            first,last=cells[i:i+2]
            self.assertTrue(first['group_first']);self.assertFalse(first['group_last'])
            self.assertFalse(last['group_first']);self.assertTrue(last['group_last'])
            self.assertEqual(first['network_group'],last['network_group'])
            self.assertEqual({first['load'],last['load']},set(s.LOADS))
        self.assertTrue(any(c['group_first'] and c['load']=='row_analysis' for c in cells))

    def test_bad_factorial_or_noncontiguous_groups_rejected(self):
        changed=copy.deepcopy(self.plan);changed['schedule'][0]['load']=changed['schedule'][1]['load']
        with self.assertRaises(ValueError):s.groups(changed)
        changed=copy.deepcopy(self.plan);changed['schedule'][0],changed['schedule'][4]=changed['schedule'][4],changed['schedule'][0]
        for i,r in enumerate(changed['schedule']):r['order']=i+1
        with self.assertRaises(ValueError):s.groups(changed)

    def test_pilot_ids_remain_compatible(self):
        cells=s.cells();self.assertEqual(len(cells),16)
        self.assertEqual(cells[0]['cell'],'direct-0-aggregate');self.assertEqual(cells[-1]['cell'],'tool-remote-50-row-analysis')
        self.assertTrue(all(c['block']==0 for c in cells))

    def test_repeat_requires_current_lease_physical_validation_before_remote_work(self):
        root=Path('/must-not-create');artifact=Path('/must-not-read')
        repo=Path(__file__).resolve().parents[1]
        plan=repo/'evidence/2026-12-29-p2-offline/e4-future-repeat-plan.json'
        with patch.object(campaign.m,'remote') as remote:
            with self.assertRaisesRegex(ValueError,'physical validation required'):
                campaign.prepare({},root,artifact,kind='repeat',repeat_plan=plan)
            with self.assertRaisesRegex(ValueError,'different-lease'):
                campaign.prepare({'EXPIRES_AT':'2099-01-01T00:00:00+00:00'},root,artifact,kind='repeat',repeat_plan=plan,
                    validated_pilot=repo/'evidence/2026-12-29-e4-tool-db')
            remote.assert_not_called()


if __name__=='__main__':unittest.main()
