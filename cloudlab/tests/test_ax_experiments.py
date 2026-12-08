"""Offline regression tests. All Kubernetes, AX, model and SSH calls are mocked."""
import argparse
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'agent-executor'))
import ax_runtime as rt
import run_ax
import analyze4
import agent_llm
import pipeline_demo
import placement


def row(layout, wall=100, **overrides):
    nodes = ('node1', 'node1' if layout == 'local' else 'node2')
    place = {t: {'node': n} for t, n in zip(('a', 'b'), nodes)}
    r = dict(schema_version=2, layout=layout, wall_ms=wall, rounds=2,
             valid=True, status='ok', cleanup_ok=True, mode='mock',
             placement=place, placement_after=place,
             agents=[dict(rounds=2, status='ok', mode='mock') for _ in range(2)])
    r.update(overrides)
    return r


class FakeCluster:
    """Only implement the command surface exercised; unknown calls fail the test."""
    def __init__(self):
        self.calls = []
        self.counts = dict(zip(rt.POOLS, (1, 1)))
        self.foreign = False
        self.fail_patch = None
        self.failed = False
        self.lock_id = None

    def kc(self, *args, **kwargs):
        self.calls.append(('kc', args, kwargs))
        if args == ('get', 'nodes', '-o', 'json'):
            return json.dumps({'items': [dict(metadata={'name': 'node' + str(i)},
                status={'addresses': [{'type': 'InternalIP', 'address': '10.10.1.' + str(i + 1)}]}) for i in range(3)]})
        if args[:3] == ('-n', 'ate-workers', 'get') and args[3] == 'workerpool':
            name = args[4]
            node = 'node1' if name == rt.POOLS[0] else 'node2'
            return json.dumps({'metadata': {'uid': name}, 'spec': {'replicas': self.counts[name],
                'template': {'nodeSelector': {'cloudlab-node': node}}}})
        if args[:4] == ('-n', 'ate-workers', 'patch', 'workerpool'):
            name = args[4]
            self.counts[name] = json.loads(args[-1])['spec']['replicas']
            if name == self.fail_patch and not self.failed:
                self.failed = True
                raise RuntimeError('partial remote patch failure')
            return ''
        if args[:4] == ('-n', 'ate-workers', 'get', 'pods'):
            items = []
            for pool, node in zip(rt.POOLS, ('node1', 'node2')):
                items.extend([{'metadata': {}, 'spec': {'nodeName': node},
                               'status': {'conditions': [{'type': 'Ready', 'status': 'True'}]}}] * self.counts[pool])
            return json.dumps({'items': items})
        if args[:3] == ('create', '-f', '-'):
            obj = json.loads(kwargs['data'])
            if obj['metadata']['name'] == rt.LOCK:
                self.lock_id = obj['data']['run_id']
            return ''
        if args[:4] == ('-n', 'ax-system', 'get', 'configmap'):
            return json.dumps({'data': {'run_id': self.lock_id}})
        if args[:4] == ('-n', 'ax-system', 'delete', 'configmap'):
            return ''
        raise AssertionError('unexpected kubectl: ' + str(args))

    def ax(self, *args, **kwargs):
        self.calls.append(('ax', args, kwargs))
        if args == ('get', 'tasks'):
            return 'NAME ATESPACE STATE ACTOR AGE\n' + ('teammate default RUNNING actor 1m\n' if self.foreign else '')
        if args[:1] == ('apply',) or args[:2] in (('resume', 'task'), ('suspend', 'task'), ('delete', 'task')):
            return ''
        raise AssertionError('unexpected ax: ' + str(args))


class OwnershipTests(unittest.TestCase):
    def session(self, temp, layout='local'):
        args = argparse.Namespace(exclusive_pools=True, context='test-only', layout=layout, outdir=Path(temp))
        session = rt.Session(args)
        fake = FakeCluster()
        session.kc, session.ax = fake.kc, fake.ax
        session.start_forward = Mock()
        return session, fake

    def test_exclusive_pool_ack_required(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaisesRegex(ValueError, 'coordina'):
                rt.Session(argparse.Namespace(exclusive_pools=False))

    def test_layout_parser_and_pool_counts(self):
        for name, counts in [('local', (2, 0)), ('split', (1, 1))]:
            args = run_ax.parser().parse_args(['--layout', name, '--context', 'test', '--outdir', '/tmp/test'])
            self.assertEqual(args.layout, name)
            self.assertEqual(rt.pool_counts(args.layout), counts)
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            run_ax.parser().parse_args(['--layout', 'typo', '--context', 'test', '--outdir', '/tmp/test'])

    def test_tasks_owned_and_pools_restored_after_failure(self):
        with tempfile.TemporaryDirectory() as td:
            session, fake = self.session(td)
            with self.assertRaisesRegex(RuntimeError, 'experiment failed'):
                with session:
                    owned = session.task('a')
                    self.assertEqual(fake.counts, {'ax-workers': 2, 'cloudlab-node2': 0})
                    with self.assertRaisesRegex(ValueError, 'unowned'):
                        session.release('teammate')
                    raise RuntimeError('experiment failed')
            self.assertEqual(fake.counts, dict(zip(rt.POOLS, (1, 1))))
            deleted = [args[2] for kind, args, kw in fake.calls if kind == 'ax' and args[:2] == ('delete', 'task')]
            self.assertEqual(deleted, [owned])
            self.assertFalse(any('--all' in args or '--force' in args for _, args, _ in fake.calls))
            self.assertEqual(json.loads((session.out / 'session.json').read_text())['status'], 'failed')

    def test_foreign_tasks_block_before_first_pool_mutation(self):
        with tempfile.TemporaryDirectory() as td:
            session, fake = self.session(td)
            fake.foreign = True
            with self.assertRaisesRegex(RuntimeError, 'Other AX tasks'):
                with session:
                    self.fail('must not enter')
            self.assertFalse(any('patch' in args for _, args, _ in fake.calls))

    def test_partial_pool_patch_failure_restores_both_pools(self):
        with tempfile.TemporaryDirectory() as td:
            session, fake = self.session(td)
            fake.fail_patch = 'cloudlab-node2'
            with self.assertRaisesRegex(RuntimeError, 'partial remote'):
                with session:
                    self.fail('must not enter')
            self.assertEqual(fake.counts, dict(zip(rt.POOLS, (1, 1))))

    def test_new_foreign_task_blocks_resize_and_keeps_recovery_lock(self):
        with tempfile.TemporaryDirectory() as td:
            session, fake = self.session(td)
            with self.assertRaisesRegex(RuntimeError, 'restoration blocked'):
                with session:
                    fake.foreign = True
            self.assertEqual(json.loads((session.out / 'session.json').read_text())['status'], 'cleanup_failed')
            self.assertFalse(any(args[:4] == ('-n', 'ax-system', 'delete', 'configmap') for _, args, _ in fake.calls))

    def test_upload_credential_uses_stdin_never_argv(self):
        with tempfile.TemporaryDirectory() as td:
            session, fake = self.session(td)
            session.ax = Mock()
            session.tasks.append('owned-a')
            session.upload('owned-a', 'dk', 'test-only-credential', private=True)
            args, kw = session.ax.call_args
            self.assertNotIn('test-only-credential', ' '.join(args))
            self.assertEqual(kw['data'], 'test-only-credential')
            self.assertIn('umask 077', args[-1])


class QualityTests(unittest.TestCase):
    def test_incomplete_and_wrong_mode_fail(self):
        good = {'status': 'ok', 'rounds': 2, 'mode': 'mock'}
        self.assertEqual(run_ax.result_from('RESULT ' + json.dumps(good), 2, 'mock'), good)
        for bad in [dict(good, rounds=1), dict(good, error='timeout'), dict(good, mode='llm')]:
            with self.assertRaises(ValueError):
                run_ax.result_from('RESULT ' + json.dumps(bad), 2, 'mock')

    def test_real_missing_key_never_calls_cluster_or_mock(self):
        args = run_ax.parser().parse_args(['--layout', 'split', '--context', 'x', '--outdir', '/tmp/x', '--real'])
        with patch.dict('os.environ', {}, clear=True), patch.object(run_ax, 'Session') as session:
            with self.assertRaisesRegex(ValueError, 'mock fallback'):
                run_ax.run_round(args)
            session.assert_not_called()

    def test_agent_real_missing_key_fails_before_model_or_http(self):
        argv = ['agent_llm.py', '--role', 'analysis', '--name', 'a', '--peer', 'b',
                '--relay', 'http://not-used', '--real', '--rounds', '1']
        with patch.object(sys, 'argv', argv), patch.object(agent_llm, '_load_key', return_value=''), \
             patch.object(agent_llm, 'http_get') as http, contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                agent_llm.main()
            http.assert_not_called()

    def test_responder_finishes_exact_rounds_without_extra_timeout_poll(self):
        with tempfile.TemporaryDirectory() as td:
            argv = ['agent_llm.py', '--role', 'report', '--name', 'b', '--peer', 'a',
                    '--relay', 'http://not-used', '--rounds', '2', '--latency-ms', '0', '--out', td + '/result.json']
            with patch.object(sys, 'argv', argv), patch.object(agent_llm, 'send'), \
                 patch.object(agent_llm, 'poll', side_effect=['RECV one', 'RECV two']) as poll, \
                 contextlib.redirect_stdout(io.StringIO()):
                agent_llm.main()
            self.assertEqual(poll.call_count, 2)
            self.assertEqual(json.loads(Path(td, 'result.json').read_text())['status'], 'ok')

    def test_unready_pod_never_proves_placement(self):
        p = {'metadata': {'name': 'worker'}, 'spec': {'nodeName': 'node1'},
             'status': {'podIP': '10.244.1.1', 'conditions': [{'type': 'Ready', 'status': 'False'}]}}
        with patch.object(placement, '_run', return_value=json.dumps({'items': [p]})):
            self.assertEqual(placement.worker_map(), {})

    def test_pipeline_golden_revenue_without_AX(self):
        with tempfile.TemporaryDirectory() as td:
            source = pipeline_demo.SQL.replace('/tmp/sales.db', td + '/sales.db')
            csv = subprocess.check_output([sys.executable, '-c', source], text=True)
            path = Path(td, 'data.csv'); path.write_text(csv)
            summary = json.loads(subprocess.check_output([sys.executable, '-c', pipeline_demo.ANALYSIS, str(path)], text=True))
            self.assertEqual(summary['total_revenue'], 3437.5)
            self.assertEqual(sum(summary['by_region'].values()), 3437.5)


class OrchestrationTests(unittest.TestCase):
    def execute(self, directory, bad_result=False, mismatch=False):
        args = run_ax.parser().parse_args(['--layout', 'split', '--context', 'test',
                                         '--exclusive-pools', '--outdir', directory])
        session = Mock()
        session.id = 'owned-test'
        session.out = Path(directory)
        session.kubectl = ['mock-kubectl']
        session.axcli = ['mock-ax']
        session.relay.return_value = 'http://mock-relay'
        session.task.side_effect = ['owned-a', 'owned-b']
        manager = contextlib.nullcontext(session)
        place = row('split')['placement']
        if mismatch:
            place = row('local')['placement']
        good = 'RESULT ' + json.dumps({'rounds': 2, 'status': 'ok', 'mode': 'mock'}) + '\n'
        child = Mock(returncode=0)
        def popen(*a, **kw):
            kw['stdout'].write(good)
            kw['stdout'].flush()
            return child
        with patch.object(run_ax, 'Session', return_value=manager), \
             patch.object(placement, 'task_nodes', return_value=place), \
             patch.object(run_ax.subprocess, 'Popen', side_effect=popen) as launch, \
             patch('ax_runtime.command', return_value='RESULT {}' if bad_result else good), \
             patch.object(run_ax.time, 'sleep'), patch.dict('os.environ', {}, clear=True), \
             contextlib.redirect_stdout(io.StringIO()):
            if bad_result or mismatch:
                with self.assertRaises((ValueError, RuntimeError)):
                    run_ax.run_round(args)
                self.assertFalse(json.loads(Path(directory, 'result.json').read_text())['valid'])
                if mismatch:
                    launch.assert_not_called()
            else:
                result = run_ax.run_round(args)
                self.assertTrue(result['valid'])
                self.assertTrue(result['cleanup_ok'])
                self.assertEqual(analyze4.quality_error(result), None)
                self.assertTrue(json.loads(Path(directory, 'result.json').read_text())['cleanup_ok'])
            return session

    def test_success_persists_a_QC_eligible_result(self):
        with tempfile.TemporaryDirectory() as td:
            self.execute(td)

    def test_incomplete_result_is_saved_as_failed(self):
        with tempfile.TemporaryDirectory() as td:
            self.execute(td, bad_result=True)

    def test_layout_mismatch_never_starts_measurement(self):
        with tempfile.TemporaryDirectory() as td:
            self.execute(td, mismatch=True)


class StatisticsTests(unittest.TestCase):
    def analyze(self, rows, *extra):
        with tempfile.TemporaryDirectory() as td:
            for i, r in enumerate(rows):
                Path(td, f'{i}.json').write_text(json.dumps(r))
            with contextlib.redirect_stdout(io.StringIO()) as out:
                analyze4.main([td + '/*.json', *extra])
            return json.loads(out.getvalue())

    def test_invalid_run_excluded_consistently_from_mean_and_difference(self):
        rows = [row('local', v) for v in (99, 100, 101)] + [row('split', v) for v in (200, 201, 202)]
        report = self.analyze(rows + [row('split', 10000, valid=False)], '--welch')
        result = report['groups'][0]
        self.assertEqual(result['summary']['local']['mean_ms'], 100)
        self.assertEqual(result['summary']['split']['mean_ms'], 201)
        self.assertEqual(result['summary']['split_minus_local_ms'], 101)
        self.assertEqual(len(report['qc_rejected']), 1)
        self.assertLess(result['exploratory_welch']['two_sided_p'], .001)

    def test_fast_run_is_retained_and_singleton_is_supported(self):
        result = self.analyze([row('local', 100), *[row('split', v) for v in (200, 201, 20)]])['groups'][0]['summary']
        self.assertEqual(result['split']['n'], 3)
        self.assertIsNone(result['local']['sd_ms'])

    def test_different_rounds_not_pooled(self):
        report = self.analyze([row('local'), row('split', rounds=3,
                    agents=[dict(rounds=3, status='ok', mode='mock') for _ in range(2)])])
        self.assertEqual(len(report['groups']), 2)
        self.assertTrue(all('split_minus_local_ms' not in x['summary'] for x in report['groups']))

    def test_unknown_valid_and_failed_cleanup_are_rejected(self):
        self.assertIsNotNone(analyze4.quality_error(row('local', valid=None)))
        self.assertIsNotNone(analyze4.quality_error(row('local', cleanup_ok=False)))
        self.assertIsNotNone(analyze4.quality_error(row('local', placement_after={})))
        self.assertIsNotNone(analyze4.quality_error(row('local', placement={'a': 'bad'})))
        self.assertIsNotNone(analyze4.quality_error(row('local', agents=[None, None])))

    def test_legacy_is_opt_in_and_never_inferential(self):
        r = row('local'); del r['schema_version']
        self.assertIsNotNone(analyze4.quality_error(r))
        self.assertIsNone(analyze4.quality_error(r, legacy=True))
        report = self.analyze([r], '--legacy-descriptive', '--welch')
        self.assertIn('welch_unavailable', report['groups'][0])

    def test_welch_matches_closed_form_df_two_reference(self):
        import math
        t, p = analyze4.welch([0, 2], [1, 3])
        self.assertAlmostEqual(t, -1 / math.sqrt(2))
        self.assertAlmostEqual(p, 1 - 1 / math.sqrt(5), places=10)

    def test_degenerate_variance_is_not_claimed_significant(self):
        with self.assertRaisesRegex(ValueError, 'Zero variance'):
            analyze4.welch([1, 1], [2, 2])

    def test_explicit_exclusion_has_all_eligible_sensitivity(self):
        with tempfile.TemporaryDirectory() as td:
            for i, r in enumerate([row('local', 100), row('split', 200), row('split', 20)]):
                Path(td, f'run{i}.json').write_text(json.dumps(r))
            manifest = Path(td, 'exclude.json'); manifest.write_text(json.dumps({'run2.json': 'independent transport failure'}))
            with contextlib.redirect_stdout(io.StringIO()) as out:
                analyze4.main([td + '/run*.json', '--exclude', str(manifest)])
            group = json.loads(out.getvalue())['groups'][0]
            self.assertEqual(group['summary']['split']['n'], 1)
            self.assertEqual(group['all_qc_passed_sensitivity']['split']['n'], 2)


class NetemTests(unittest.TestCase):
    def module(self):
        spec = importlib.util.spec_from_file_location('netem_experiment_test', ROOT / 'online-boutique/netem.py')
        m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
        return m

    def test_legacy_on_off_cannot_change_network(self):
        for arg in ('on', 'off', ''):
            p = subprocess.run(['bash', str(ROOT / 'agent-executor/netem-ctl.sh'), arg], capture_output=True, text=True)
            self.assertEqual(p.returncode, 2)

    def test_second_host_failure_restores_both_attempted_hosts(self):
        m = self.module()
        calls = []
        def ssh(c, node, script, **kw):
            calls.append((node, script))
            if node == 'node2' and 'systemd-run' in script:
                raise RuntimeError('simulated second host failure')
            return subprocess.CompletedProcess([], 0, stdout='7e40: flowid 7e10:4')
        targets = {node: {'interface': 'private-test'} for node in ('node1', 'node2')}
        with tempfile.TemporaryDirectory() as td, patch.object(m, 'plan', return_value=(targets, dict.fromkeys(targets, 'APPLY'))), \
             patch.object(m, 'ping_matrix', return_value={}), patch.object(m.cl, 'ssh', side_effect=ssh), \
             patch.object(m.cl, 'network_guard') as guard, patch.object(m.signal, 'signal'):
            with self.assertRaisesRegex(RuntimeError, 'second host'):
                m.execute({'NETWORK_CHANGE_APPROVED': 'yes'}, 10, ['not-executed'], Path(td))
            for node in targets:
                self.assertTrue(any(n == node and 'Only remove the handle' in s for n, s in calls))
            guard.assert_called_once()
            self.assertFalse(any('eno1' in script for _, script in calls))

    def test_child_timeout_terminates_group_and_restores_network(self):
        m = self.module()
        targets = {n: {'interface': 'private-test'} for n in ('node1', 'node2')}
        base = {'target': {'node': 'node2', 'source_node': 'node1', 'ip': '10.244.2.1', 'avg_ms': 1}}
        measured = {'target': dict(base['target'], avg_ms=11)}
        child = Mock(pid=12345)
        child.poll.return_value = None
        child.wait.side_effect = [subprocess.TimeoutExpired(['not-run'], 600), 0]
        with tempfile.TemporaryDirectory() as td, patch.object(m, 'plan', return_value=(targets, dict.fromkeys(targets, 'APPLY'))), \
             patch.object(m, 'ping_matrix', side_effect=[base, measured]), \
             patch.object(m.cl, 'ssh', return_value=subprocess.CompletedProcess([], 0, stdout='7e40: flowid 7e10:4')) as ssh, \
             patch.object(m.cl, 'network_guard') as guard, patch.object(m.signal, 'signal'), \
             patch.object(m.subprocess, 'Popen', return_value=child), patch.object(m.os, 'killpg') as killpg:
            with self.assertRaises(subprocess.TimeoutExpired):
                m.execute({'NETWORK_CHANGE_APPROVED': 'yes'}, 10, ['not-run'], Path(td))
            self.assertEqual(child.wait.call_args_list[0].kwargs, {'timeout': 600})
            killpg.assert_called_once_with(12345, m.signal.SIGTERM)
            self.assertEqual(sum('Only remove the handle' in c.args[2] and 'systemd-run' not in c.args[2] for c in ssh.call_args_list), 2)
            guard.assert_called_once()

    def test_bound_rejected_before_network_access(self):
        m = self.module()
        with patch.object(m, 'plan') as plan, patch.object(m.signal, 'signal'):
            with self.assertRaisesRegex(AssertionError, '600'):
                m.execute({}, 10, [], Path('/tmp/not-used'), max_seconds=901)
            plan.assert_not_called()


if __name__ == '__main__':
    unittest.main()
