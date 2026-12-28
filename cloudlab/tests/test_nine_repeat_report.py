from collections import Counter
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'agent-executor'))
from nine_repeat_report import analyze, bootstrap_interval
from task8_scale_repeat import STRATEGIES, schedule


class NineRepeatTests(unittest.TestCase):
    def test_fixed_schedule_balances_positions_and_predecessors(self):
        orders = schedule(81209)
        self.assertEqual(orders, schedule(81209))
        self.assertEqual(len(orders), 12)
        self.assertTrue(all(set(row) == set(STRATEGIES) for row in orders))
        for position in range(4):
            self.assertEqual(Counter(row[position] for row in orders), dict.fromkeys(STRATEGIES, 3))
        self.assertEqual(Counter((a, b) for row in orders for a, b in zip(row, row[1:])),
                         {(a, b): 3 for a in STRATEGIES for b in STRATEGIES if a != b})

    def test_preflight_failure_does_not_create_formal_samples(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root/'journal.jsonl').write_text('{"event":"campaign_failed","error_type":"RuntimeError"}\n')
            (root/'preregistration.json').write_text(json.dumps({'orders': schedule(81209)}))
            analyze(root, root/'analysis')
            report = json.loads((root/'analysis/report.json').read_text())
            self.assertEqual(report['primary_runs'], 0)
            self.assertEqual(report['complete_blocks'], [])
            self.assertEqual(len(report['failures']), 1)
            self.assertFalse((root/'analysis/runs.csv').exists())

    def test_bootstrap_handles_small_and_constant_samples(self):
        self.assertIsNone(bootstrap_interval([1, 2, 3]))
        self.assertEqual(bootstrap_interval([-2] * 4), [-2, -2])