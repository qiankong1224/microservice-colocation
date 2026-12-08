import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'agent-executor'))
from task8_verify import paired_stats


class Task8VerificationTests(unittest.TestCase):
    def test_mixed_directions_and_paired_interval(self):
        result = paired_stats([5, 7, 9], [4, 7, 10])
        self.assertEqual((result['negative'], result['zero'], result['positive']), (1, 1, 1))
        self.assertEqual(result['difference_median'], 0)
        self.assertEqual(result['difference_sd'], 1)
        for actual, expected in zip(result['difference_ci95_t'], (-2.4841377, 2.4841377)):
            self.assertAlmostEqual(actual, expected)

    def test_constant_differences_and_mismatched_lengths(self):
        self.assertEqual(paired_stats([8] * 8, [6] * 8)['difference_ci95_t'], [-2, -2])
        with self.assertRaises(ValueError):
            paired_stats([8] * 8, [6] * 7)