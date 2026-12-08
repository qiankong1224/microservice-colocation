import contextlib
import copy
from concurrent.futures import ThreadPoolExecutor
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'agent-executor'))
import relay
from task7_agent import Model,Relay,scripted_arguments
import task7_agent
from task7_data import CASES
import task8_scale as scale
import task8_scale_agent as agent
import task8_scale_run as runner
import task8_scale_control as control
import ax_runtime
import argparse
from unittest.mock import Mock
from task8_scale_reference import golden
from ax_runtime import pool_counts


class ScaleWorkflowTests(unittest.TestCase):
    def test_interruption_signals_controller_only_once_and_keeps_forward(self):
        import signal
        run='coloc-000000000000';label='scale-unit';pidfile='/tmp/owned-unit.pid'
        expected=(control.CODE+'/task8_scale_run.py').encode()
        for ready in (True,False):
            files={pidfile:'300','/proc/300/task/300/children':'400 401',
                   '/proc/400/cmdline':b'python3\0'+expected+b'\0--experiment-label\0'+label.encode()+b'\0',
                   '/proc/401/cmdline':b'kubectl\0port-forward\0'+label.encode()+b'\0'}
            if ready:files[control.RESULTS+'/'+run+'/MEASUREMENT_READY']=json.dumps({'controller_pid':400})
            class FakePath:
                def __init__(self,value):self.value=str(value)
                def __truediv__(self,value):return FakePath(self.value+'/'+str(value))
                def exists(self):return self.value in files
                def read_text(self):return files[self.value]
                def read_bytes(self):return files[self.value]
                def open(self,mode):
                    if self.value in files:raise FileExistsError(self.value)
                    files[self.value]='created';return io.StringIO()
            with patch('pathlib.Path',FakePath),patch('os.kill') as kill:
                code=control.stop_controller_script(pidfile,label,run)
                exec(compile(code,'owned-stop','exec'),{})
                exec(compile(code,'owned-stop','exec'),{})
                kill.assert_called_once_with(400,signal.SIGTERM)

    def test_failed_actor_cleanup_keeps_native_templates_for_recovery(self):
        with tempfile.TemporaryDirectory() as td:
            args=argparse.Namespace(exclusive_pools=True,context='unit',layout='split',outdir=Path(td))
            session=ax_runtime.Session(args);session.tasks.append('owned')
            session.release=Mock(side_effect=RuntimeError('temporary client failure'))
            session.native_manager=Mock()
            with self.assertRaises(RuntimeError):session.__exit__(None,None,None)
            session.native_manager.close.assert_not_called()
            self.assertTrue(any('template cleanup blocked' in e for e in session.audit['cleanup_errors']))

    def test_readonly_queries_and_independent_large_fixture_answers(self):
        with tempfile.TemporaryDirectory() as td:
            db=Path(td)/'sales.db';scale.create_database(db,100)
            for case in CASES:
                rows=scale.query(db,scripted_arguments('sql',{'case':case})['sql'])
                expected=golden(100)[case['id']]
                self.assertEqual(len(rows),expected['row_count'])
                self.assertEqual(scale.analyze(rows),{k:v for k,v in expected.items() if k!='row_count'})
            for attack in ('DELETE FROM orders','PRAGMA database_list',"ATTACH DATABASE '/tmp/forbidden' AS bad",'SELECT name,0 FROM sqlite_master'):
                with self.assertRaises((sqlite3.Error,ValueError)):scale.query(db,attack)

    def test_nine_roles_126_candidates_all_same_five_four_budget(self):
        roles=scale.ROLES;self.assertEqual(len(roles),9);self.assertEqual(pool_counts('split',9),(5,4))
        messages=[{'source':'sql_'+b,'destination':'analysis_'+b,'message_bytes':10000+i*1000} for i,b in enumerate(scale.BRANCHES)]
        messages += [{'source':'sql_'+b,'destination':'validator','message_bytes':10000+i*1000} for i,b in enumerate(scale.BRANCHES)]
        plan=scale.build_plan(messages,'fixture',100)
        self.assertEqual(plan['feasible_assignments'],126)
        self.assertEqual(len(plan['strategies']),4)
        for candidate in plan['candidates']:scale.validate_roles(candidate['placement'])
        self.assertEqual(plan['strategies']['actor_cut']['cross_actor_envelope_bytes'],min(c['cross_actor_envelope_bytes'] for c in plan['candidates']))
        self.assertEqual(plan['strategies']['transport_aware']['estimated_private_application_bytes'],min(c['estimated_private_application_bytes'] for c in plan['candidates']))

    def test_full_parallel_dag_large_rows_and_independent_auditor(self):
        server=relay.ThreadingHTTPServer(('127.0.0.1',0),relay.H)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        events=[];guard=threading.Lock()
        def emit(event,**fields):
            with guard:events.append({'event':event,**fields})
        request={'run_id':'unit-nine','fixture_copies':100,'mode':'scripted','model':'unused',
                 'api_base_url':'https://api.wokey.ai/v1','relay':'http://127.0.0.1:'+str(server.server_port),
                 'tasks':{r:'unit-nine-'+r for r in scale.ROLES}}
        output=io.StringIO()
        class FastRelay(Relay):
            def receive(self,role,request_id=None,timeout=5):
                return super().receive(role,request_id,timeout=min(timeout,5))
        try:
            with tempfile.TemporaryDirectory() as td,patch.object(task7_agent,'emit',emit),patch.object(agent,'emit',emit),contextlib.redirect_stdout(output):
                def execute(role):
                    model=Model('scripted','unused',base_url=request['api_base_url'])
                    transport=FastRelay(request['relay'],request['run_id'],request['tasks'])
                    agent.run(role,request,model,transport,Path(td))
                with ThreadPoolExecutor(max_workers=9) as pool:
                    futures=[pool.submit(execute,r) for r in scale.ROLES]
                    errors=[]
                    for f in futures:
                        try:f.result(timeout=20)
                        except Exception as exc:errors.append(exc)
                    if errors:raise ExceptionGroup('Parallel role failures',errors)
                artifacts={b:(Path(td)/('sql_'+b+'-rows.json')).read_bytes() for b in scale.BRANCHES}
            line=next(l.removeprefix('SCALE_WORKFLOW_RESULT ') for l in output.getvalue().splitlines() if l.startswith('SCALE_WORKFLOW_RESULT '))
            result=json.loads(line)
            self.assertEqual(result['actor_count'],9)
            for branch,expected in golden(100).items():
                self.assertEqual(result['audit'][branch]['row_count'],expected['row_count'])
                self.assertEqual(result['audit'][branch]['facts'],{k:v for k,v in expected.items() if k!='row_count'})
            self.assertEqual(sum(e['event']=='finished' for e in events),9)
            self.assertEqual(sum(e['event']=='message_sent' for e in events),14)
            actions=[e for e in events if e['event']=='model_action']
            self.assertEqual(len(actions),11);self.assertFalse(any(e['api_call'] for e in actions))
            with tempfile.TemporaryDirectory() as check:
                for branch,raw in artifacts.items():(Path(check)/('sql_'+branch+'-rows.json')).write_bytes(raw)
                self.assertEqual(runner.grade(result,Path(check),100,'scripted')['questions_passed'],3)
                fake=copy.deepcopy(result);fake['mode']='llm'
                traces=fake['coordinator_traces']+fake['validator_traces']
                for report in fake['reports'].values():traces+=report['sql_traces']+report['analysis_traces']+report['report_traces']
                for t in traces:t['model'].update(mode='llm',api_call=True)
                with self.assertRaisesRegex(ValueError,'model identifier'):runner.grade(fake,Path(check),100,'llm')
        finally:
            server.shutdown();server.server_close();thread.join(timeout=3)


if __name__=='__main__':unittest.main()
