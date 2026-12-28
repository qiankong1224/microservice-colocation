import argparse
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'agent-executor'))
from bounded_runtime import BoundedSession,MAXIMUM
from e2_run import grade


class BoundedRuntimeTests(unittest.TestCase):
    def test_only_explicit_smaller_six_node_capacity(self):
        with tempfile.TemporaryDirectory() as directory:
            args=argparse.Namespace(exclusive_pools=True,context='test',outdir=Path(directory))
            for slots,count in (({**MAXIMUM,'node1':2},1),({**MAXIMUM,'node2':-1},1),({'node2':1},1),(MAXIMUM,10)):
                with self.assertRaises(ValueError):BoundedSession(args,slots,max_tasks=count,purpose='E2')
            session=BoundedSession(args,{n:int(n=='node2') for n in MAXIMUM},max_tasks=1,purpose='E2')
            self.assertEqual(session.desired_counts['cloudlab-node2'],1)
            self.assertEqual(sum(session.desired_counts.values()),1)
            self.assertEqual(len(session.expected_nodes),6)
            with self.assertRaises(ValueError):session.create_task('../escape')
            with self.assertRaises(ValueError):session.upload_text('foreign','e2_tool.py','x')
            with self.assertRaises(ValueError):session.register_secret('foreign','/workspace/e4-credentials.json')

    def test_grade_rejects_tampered_arithmetic(self):
        totals={str(b):sum((i*37)%10000 for i in range(b,2000,4)) for b in range(4)}
        data={'row_count':2000,'totals':totals,'mean_revenue':sum(totals.values())/2000,'read_only_enforced':True}
        self.assertTrue(grade(data))
        data['totals']['0']+=1
        with self.assertRaises(ValueError):grade(data)


if __name__=='__main__':unittest.main()
