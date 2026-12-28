from pathlib import Path
import sys
import unittest
import argparse
import tempfile
import os
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'agent-executor'))
import e4_data
import e4_tool
from e4_campaign import cells
from e4_runtime import E4Session


class E4PilotTests(unittest.TestCase):
    def test_two_whitelisted_loads_match_actual_tool_sql(self):
        self.assertEqual(e4_data.QUERIES,e4_tool.QUERIES)
        tool=e4_tool.Tool.__new__(e4_tool.Tool)
        tool.connect=lambda *a,**kw:self.fail('Unrecognised request reached DB')
        for load in ('SELECT * FROM pg_authid','aggregate;DROP TABLE x','arbitrary'):
            with self.assertRaises(ValueError):tool.query(load)

    def test_independent_large_fixture_has_real_rows_and_known_totals(self):
        aggregate=e4_data.reference('aggregate');large=e4_data.reference('row_analysis')
        self.assertEqual(aggregate['regions'],large['regions'])
        self.assertEqual(large['line_count'],10000)
        self.assertEqual(large['total_revenue_cents'],189887500)
        self.assertEqual(large['median_revenue_cents'],4150.0)
        self.assertEqual(large['p95_revenue_cents'],54800.0)
        self.assertEqual(large['high_value_line_count'],500)
        self.assertEqual(sum(x['line_count'] for x in aggregate['regions'].values()),10000)
        self.assertIn('generate_series(0,499)',e4_data.seed_sql())

    def test_frozen_sixteen_cells_and_network_restoration_boundaries(self):
        plan=cells();self.assertEqual(len(plan),16);self.assertEqual(len({x['cell'] for x in plan}),16)
        for i in range(0,16,2):
            first,last=plan[i:i+2]
            self.assertTrue(first['group_first']);self.assertFalse(first['group_last'])
            self.assertFalse(last['group_first']);self.assertTrue(last['group_last'])
            self.assertEqual((first['scheme'],first['rtt']),(last['scheme'],last['rtt']))
            self.assertEqual((first['load'],last['load']),('aggregate','row_analysis'))

    def test_unremoved_business_db_keeps_the_experiment_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            args=argparse.Namespace(exclusive_pools=True,context='test',outdir=Path(directory),layout='split')
            session=E4Session(args);session.locked=True;session.audit['business_database_namespace']=session.id+'-db'
            observed=[]
            with patch('bounded_runtime.BoundedSession.__exit__',side_effect=lambda *a:observed.append(session.locked)):
                with self.assertRaisesRegex(RuntimeError,'database cleanup incomplete'):session.__exit__(None,None,None)
            self.assertEqual(observed,[False]);self.assertTrue(session.locked)
            self.assertEqual(session.audit['status'],'cleanup_failed')

    def test_connection_diagnostics_do_not_export_dsn_or_password(self):
        fake='SYNTHETIC-PRIVATE-DO-NOT-EXPORT'
        error=RuntimeError('connection postgresql://user:'+fake+'@db failed: no pg_hba.conf entry for host "10.10.1.3", password='+fake)
        output=e4_tool.connection_diagnostic(error)
        self.assertEqual(output,{'category':'pg_hba_rejected','private_peer_ip':'10.10.1.3'})
        self.assertNotIn(fake,str(output))
        self.assertEqual(e4_tool.connection_diagnostic(RuntimeError('password='+fake)),{'category':'unclassified_connection_failure'})
        redacted=e4_tool.connection_diagnostic(error,password=fake)
        self.assertNotIn(fake,str(redacted));self.assertIn('[REDACTED]',redacted['redacted_message'])

    @unittest.skipIf(os.getuid()==0,'non-root ownership test')
    def test_private_home_replaces_inherited_root_without_changing_root(self):
        with tempfile.TemporaryDirectory() as directory,patch.dict(os.environ,{'HOME':'/root'}):
            private=Path(directory)/'private'
            self.assertEqual(e4_tool.configure_home(private),str(private))
            self.assertEqual(os.environ['HOME'],str(private));self.assertEqual(private.stat().st_mode&0o777,0o700)
            unsafe=Path(directory)/'unsafe';unsafe.mkdir(mode=0o755)
            with self.assertRaises(ValueError):e4_tool.configure_home(unsafe)


if __name__=='__main__':unittest.main()
