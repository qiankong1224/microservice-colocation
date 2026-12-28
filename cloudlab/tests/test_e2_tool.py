import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'agent-executor'))
from e2_tool import Tool


class E2ToolTests(unittest.TestCase):
    def test_fixed_sql_matches_independent_integer_reference(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);tool=Tool(root/'work','Light',root/'tmp')
            try:
                result=tool.work()
                expected={str(b):sum((i*37)%10000 for i in range(b,2000,4)) for b in range(4)}
                self.assertEqual(result['totals'],expected)
                self.assertEqual(result['row_count'],2000)
                self.assertEqual(result['mean_revenue'],sum(expected.values())/2000)
                self.assertTrue(tool.check()['all_declared_checks_clean'])
            finally:tool.cleanup()

    @unittest.skipUnless(importlib.util.find_spec('pip'),'requires local offline pip')
    def test_all_ten_controlled_residues_and_cleanup(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);tool=Tool(root/'work','Light',root/'tmp')
            unrelated=root/'keep.txt';unrelated.write_text('owned by another task')
            try:
                tool.dirty('synthetic-test');self.assertTrue(all(tool.check()['previous_marker_visible'].values()))
                child=tool.child
                self.assertTrue(tool.cleanup()['all_declared_checks_clean'])
                self.assertIsNotNone(child.poll());self.assertTrue(unrelated.exists())
                self.assertTrue(tool.database.exists())
                self.assertEqual(tool.work()['row_count'],2000)
            finally:tool.cleanup()

    def test_dirty_nonce_cannot_be_a_path_or_code(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);tool=Tool(root/'work','Light',root/'tmp')
            for nonce in ('../escape','a;echo','x'*65,None):
                with self.assertRaises(ValueError):tool.dirty(nonce)
            self.assertIsNone(tool.nonce)

    def test_mock_rebind_is_an_actual_private_file_and_cleanup_removes_it(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);tool=Tool(root/'work','Light',root/'tmp')
            try:
                first=tool.rebind('first');second=tool.rebind('second')
                self.assertTrue(first['mock_credential_file_verified']);self.assertEqual(second['subject'],'second')
                path=tool.root/'current-request.json'
                self.assertEqual(path.stat().st_mode&0o777,0o600)
                self.assertNotIn('first',path.read_text())
                tool.cleanup();self.assertFalse(path.exists())
            finally:tool.cleanup()


if __name__=='__main__':unittest.main()
