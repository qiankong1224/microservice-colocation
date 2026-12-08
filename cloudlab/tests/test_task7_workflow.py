"""Offline functional, SQL authorization and real-model protocol regressions."""
from collections import Counter
import concurrent.futures
import contextlib
import copy
import io
import json
from pathlib import Path
import queue
import sqlite3
import sys
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'agent-executor'))
import task7_data as data
import task7_tools as tools
import task7_agent as agent
import task7_run as runner
import ax_runtime

GOLDEN = json.loads((ROOT/'agent-executor/fixtures/task7-golden.json').read_text())


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name)/'sales.sqlite'
        data.create_database(self.db)

    def tearDown(self):
        self.temp.cleanup()

    def test_three_answers_from_real_sql_and_python_match_frozen_goldens(self):
        for case in data.CASES:
            context = {'case':case}
            sql = agent.scripted_arguments('sql',context)['sql']
            rows = tools.readonly_query(self.db,sql)
            result = tools.aggregate(rows,{'group_column':'group_key','value_column':'revenue_cents'})
            self.assertEqual(result,GOLDEN[case['id']])

    def test_cancellations_and_date_filter_change_the_answer(self):
        case = data.CASES[0]
        sql = agent.scripted_arguments('sql',{'case':case})['sql']
        for broken in (sql.replace("o.status='completed' AND ",''),sql.replace("'2026-12-03'","'2026-12-05'")):
            result = tools.aggregate(tools.readonly_query(self.db,broken),
                                     {'group_column':'group_key','value_column':'revenue_cents'})
            self.assertNotEqual(result,GOLDEN['region'])

    def test_mutations_attachments_and_file_functions_denied(self):
        for sql in ("DELETE FROM orders", "UPDATE orders SET status='completed'", "DROP TABLE orders",
                    "ATTACH DATABASE '/tmp/should-not-exist.sqlite' AS stolen", "PRAGMA database_list",
                    "SELECT load_extension('/tmp/not-real')", "SELECT readfile('/tmp/dk')"):
            with self.subTest(sql=sql), self.assertRaises((sqlite3.Error,ValueError)):
                tools.readonly_query(self.db,sql)
        self.assertFalse(Path('/tmp/should-not-exist.sqlite').exists())

    def test_schema_row_limit_and_multiple_statements_rejected(self):
        for sql in ("SELECT region,day FROM orders", "SELECT 'g' AS group_key, 1.5 AS revenue_cents",
                    "SELECT 'g' AS group_key, -1 AS revenue_cents",
                    "SELECT 'g' AS group_key,1 AS revenue_cents; SELECT 2",
                    "SELECT 'g' AS group_key,1 AS revenue_cents FROM order_items a CROSS JOIN order_items b"):
            with self.subTest(sql=sql), self.assertRaises((sqlite3.Error,ValueError)):
                tools.readonly_query(self.db,sql)

    def test_report_model_cannot_change_tool_facts(self):
        facts = GOLDEN['region']
        args = {'title':'销售营收分析报告','format':'table',**facts}
        report = tools.execute_tool('report',args,{'analysis':facts,'case':data.CASES[0]})
        self.assertIn('3647.50',report['markdown'])
        wrong = copy.deepcopy(args);wrong['metrics_cents']['north']+=1
        with self.assertRaisesRegex(ValueError,'facts differ'):
            tools.execute_tool('report',wrong,{'analysis':facts,'case':data.CASES[0]})

    def test_unmeasured_narrative_claims_cannot_enter_published_report(self):
        args={'title':'销售营收分析报告','format':'table',**GOLDEN['day']}
        context={'analysis':GOLDEN['day'],'case':data.CASES[2]}
        with self.assertRaises(ValueError):
            tools.execute_tool('report',{**args,'summary':'20 orders and 86.4 percent'},context)
        with self.assertRaises(ValueError):
            tools.execute_tool('report',{**args,'title':'20 completed orders'},context)
        report=tools.execute_tool('report',args,context)['markdown']
        self.assertIn('3797.75',report)
        self.assertNotIn('20 orders',report)

    def test_plan_requires_real_dependency_order(self):
        plan = {'steps':[{'role':r,'instruction':'work'} for r in ('analysis','sql','report')]}
        with self.assertRaisesRegex(ValueError,'dependency'):
            tools.execute_tool('coordinator',plan,{})


class ModelProtocolTests(unittest.TestCase):
    def model(self, directory):
        key = Path(directory)/'key';key.write_text('offline-test-secret');key.chmod(0o600)
        return agent.Model('llm','deepseek-flash',key)

    def test_native_function_call_and_actual_model_identity_are_recorded(self):
        payload={'id':'offline-response','model':'deepseek-flash','usage':{'prompt_tokens':10,'completion_tokens':5},
                 'choices':[{'finish_reason':'tool_calls','message':{'tool_calls':[{'type':'function',
                    'function':{'name':'aggregate_rows','arguments':json.dumps({'group_column':'group_key','value_column':'revenue_cents'})}}]}}]}
        with tempfile.TemporaryDirectory() as td, patch.object(agent.urllib.request,'urlopen',return_value=io.BytesIO(json.dumps(payload).encode())) as call, contextlib.redirect_stdout(io.StringIO()) as log:
            args, meta = self.model(td).choose('analysis',{'case':data.CASES[0],'rows':[]})
            self.assertEqual(args,{'group_column':'group_key','value_column':'revenue_cents'})
            self.assertEqual(meta['model'],'deepseek-flash')
            body=json.loads(call.call_args.args[0].data)
            self.assertEqual(body['thinking'],{'type':'disabled'})
            self.assertEqual(body['tool_choice']['function']['name'],'aggregate_rows')
            self.assertNotIn('offline-test-secret',log.getvalue())

    def test_http_failure_never_falls_back_to_scripted(self):
        with tempfile.TemporaryDirectory() as td, patch.object(agent.urllib.request,'urlopen',side_effect=urllib.error.HTTPError('offline',401,'unauthorized',{},None)), patch.object(agent,'scripted_arguments') as fallback, contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(urllib.error.HTTPError):
                self.model(td).choose('analysis',{'case':data.CASES[0]})
            fallback.assert_not_called()

    def test_truncated_or_wrong_function_response_fails(self):
        for choice in [{'finish_reason':'length','message':{}},
                       {'finish_reason':'stop','message':{'content':'pretend done'}},
                       {'finish_reason':'tool_calls','message':{'tool_calls':[{'type':'function','function':{'name':'other','arguments':'{}'}}]}}]:
            payload={'choices':[choice]}
            with tempfile.TemporaryDirectory() as td, patch.object(agent.urllib.request,'urlopen',return_value=io.BytesIO(json.dumps(payload).encode())), self.assertRaises(ValueError):
                self.model(td).choose('sql',{'case':data.CASES[0]})

    def test_wokey_base_url_and_error_redaction(self):
        error=urllib.error.HTTPError('https://api.wokey.ai/v1/chat/completions',401,'unauthorized',{},
                                    io.BytesIO(b'{"error":"invalid offline-test-secret"}'))
        with tempfile.TemporaryDirectory() as td:
            key=Path(td)/'key';key.write_text('offline-test-secret');key.chmod(0o600)
            model=agent.Model('llm','deepseek-v4.1-flash',key,base_url='https://api.wokey.ai/v1/')
            with patch.object(agent.urllib.request,'urlopen',side_effect=error) as call, contextlib.redirect_stdout(io.StringIO()) as output:
                with self.assertRaises(urllib.error.HTTPError):model.choose('analysis',{'case':data.CASES[0]})
            self.assertEqual(call.call_args.args[0].full_url,'https://api.wokey.ai/v1/chat/completions')
            self.assertNotIn('offline-test-secret',output.getvalue())
            self.assertIn('[REDACTED]',output.getvalue())
            self.assertIn('401',output.getvalue())

    def test_credential_bearing_and_unapproved_endpoints_rejected(self):
        for base in ('http://api.wokey.ai/v1','https://user:secret@api.wokey.ai/v1','https://other.invalid/v1'):
            with self.assertRaises(ValueError):agent.Model('scripted','none',base_url=base)

    def test_scripted_mode_does_not_read_key_or_contact_api(self):
        with patch.object(Path,'read_text',side_effect=AssertionError('must not read')), patch.object(agent.urllib.request,'urlopen') as api:
            model=agent.Model('scripted','not-a-model')
            with contextlib.redirect_stdout(io.StringIO()):
                args,meta=model.choose('analysis',{'case':data.CASES[0]})
            self.assertFalse(meta['api_call']);api.assert_not_called()


class SSHTransportTests(unittest.TestCase):
    def test_proxy_workaround_uses_fresh_ssh_without_changing_server_network(self):
        sys.path.insert(0,str(ROOT/'scripts'))
        import cluster
        with tempfile.TemporaryDirectory() as td, patch.object(cluster,'ROOT',Path(td)), patch.object(cluster,'run') as run:
            c={'SSH_KEY':'/not-read/key','NODE0_SSH':'user@official-host','SSH_KNOWN_HOSTS':'/not-read/known','SSH_MULTIPLEX':'no'}
            cluster.ssh(c,'node0','hostname',capture=True)
            args=run.call_args.args[0]
            self.assertIn('ControlMaster=no',args)
            self.assertIn('ControlPath=none',args)
            self.assertEqual(run.call_args.kwargs['input'],'set -euo pipefail\nhostname')
            self.assertNotIn('ControlMaster=auto',args)


class MemoryRelay:
    def __init__(self):
        self.queues={r:queue.Queue() for r in tools.ROLES}
        self.messages=[]
    def send(self, role, envelope):
        self.messages.append({'source':envelope['source'],'destination':role,
            'request_id':envelope['request_id'],'kind':envelope['kind'],
            'message_bytes':len(json.dumps(envelope).encode())})
        self.queues[role].put(copy.deepcopy(envelope))
    def receive(self, role, request_id=None, timeout=5):
        r=self.queues[role].get(timeout=5)
        if request_id and r['request_id']!=request_id:raise ValueError('request ID differs')
        return r


class WorkflowTests(unittest.TestCase):
    def workflow(self, context_bytes=0):
        request={'run_id':'offline-test','cases':data.CASES,'mode':'scripted','sql_context_bytes':context_bytes}
        relay=MemoryRelay()
        with tempfile.TemporaryDirectory() as td, contextlib.redirect_stdout(io.StringIO()):
            db=Path(td)/'sales.sqlite';data.create_database(db)
            with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
                peers=[pool.submit(agent.serve,r,request,agent.Model('scripted','none'),relay,db if r=='sql' else None) for r in tools.ROLES[1:]]
                record=agent.coordinate(request,agent.Model('scripted','none'),relay)
                for peer in peers:peer.result(timeout=5)
        return record

    def test_four_roles_exchange_real_payloads_and_all_goldens_pass(self):
        record=self.workflow()
        self.assertEqual(len(runner.grade(record,data.CASES,GOLDEN,'scripted')),3)
        self.assertEqual(len(record['messages']),18)
        self.assertEqual(Counter((m['source'],m['destination']) for m in record['messages']),
                         Counter({(a,b):3 for a,b in [('coordinator','sql'),('sql','coordinator'),('coordinator','analysis'),('analysis','coordinator'),('coordinator','report'),('report','coordinator')]}))
        self.assertTrue(all(m['message_bytes']>0 for m in record['messages']))

    def test_synthetic_context_is_transferred_verified_and_not_published(self):
        record=self.workflow(32768)
        self.assertEqual(len(runner.grade(record,data.CASES,GOLDEN,'scripted')),3)
        for case in record['cases']:
            self.assertEqual(case['stages']['sql']['verified_context_bytes'],32768)
        large=[m for m in record['messages'] if m['source']=='sql']
        self.assertTrue(all(m['message_bytes']>32768 for m in large))
        self.assertNotIn('context_blob',json.dumps(record))
        self.assertEqual(agent.context_blob('day',32768),agent.context_blob('day',32768))
        self.assertNotEqual(agent.context_blob('day',32768),agent.context_blob('region',32768))

    def test_wrong_facts_and_missing_case_cannot_pass(self):
        record=self.workflow()
        wrong=copy.deepcopy(record);wrong['cases'][0]['stages']['analysis']['result']['total_cents']+=1
        with self.assertRaisesRegex(ValueError,'Golden facts'):
            runner.grade(wrong,data.CASES,GOLDEN,'scripted')
        with self.assertRaises(ValueError):
            runner.grade(record,data.CASES,GOLDEN,'llm')
        record['cases'].pop()
        with self.assertRaises(ValueError):
            runner.grade(record,data.CASES,GOLDEN,'scripted')

    def test_four_actor_layout_is_proved_not_inferred_from_flag(self):
        actual={str(i):{'node':'node1' if i<2 else 'node2','worker_ip':'10.244.1.'+str(i)} for i in range(4)}
        runner.validate_placement(actual,'split')
        with self.assertRaises(ValueError):runner.validate_placement(actual,'local')
        actual['0']['worker_ip']=actual['1']['worker_ip']
        with self.assertRaisesRegex(ValueError,'independent actor'):runner.validate_placement(actual,'split')
        self.assertEqual(ax_runtime.pool_counts('local',4),(4,0))
        self.assertEqual(ax_runtime.pool_counts('split',4),(2,2))

    def test_parser_requires_complete_workflow_record(self):
        with self.assertRaises(ValueError):runner.parse_workflow('partial log only')


if __name__=='__main__':
    unittest.main()
