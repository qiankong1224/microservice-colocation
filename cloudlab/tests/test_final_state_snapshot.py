import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'agent-executor'))
import task8_batch as batch


class SnapshotInjectionTests(unittest.TestCase):
    def test_snapshot_injects_config_and_baseline(self):
        from task8_scale_repeat import snapshot
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            script = root / 'snap.py'
            script.write_text(
                "report={'config_seen':'CONFIG' in globals(),'baseline_seen':'BASELINE' in globals()}\n"
                "out=repo/'x'\n")
            out = root / 'out.json'
            snapshot(script, out, c={'k': 1}, baseline={'n': 2})
            self.assertEqual(json.loads(out.read_text()),
                             {'config_seen': True, 'baseline_seen': True})

    def test_guard_discovers_private_nic_instead_of_hardcoding(self):
        baseline = {
            'node0': {'addresses': {'eno1': [['inet', '128.105.144.1', 22]]}, 'default': []},
            'node1': {'addresses': {'enp1s0': [['inet', '10.10.1.2', 24]]}, 'default': []},
            'node2': {'addresses': {'enp1s0': [['inet', '10.10.1.3', 24]]}, 'default': []},
        }
        c = {'NODE0_IP': '10.10.1.1', 'NODE1_IP': '10.10.1.2', 'NODE2_IP': '10.10.1.3'}
        codes = []

        def fake_remote(_c, node, code):
            codes.append((node, code))
            return json.dumps({'network': baseline[node], 'free_disk_bytes': 10 ** 11}).encode()

        with mock.patch.object(batch.m, 'remote', fake_remote), \
                mock.patch.object(batch.m.cl, 'NODES', ('node0', 'node1', 'node2')):
            result = batch.guard(c, baseline)
        joined = '\n'.join(code for _, code in codes)
        self.assertNotIn('enp94s0f0np0', joined)
        self.assertIn("'route','get'", joined)
        self.assertIn('private_interface', joined)
        self.assertEqual(set(result['nodes']), {'node0', 'node1', 'node2'})


class FinalStateSnapshotTests(unittest.TestCase):
    def test_snapshot_script_builds_report_from_injected_inputs(self):
        script_path = Path(__file__).resolve().parents[1] / 'agent-executor' / 'final_state_snapshot.py'
        source = script_path.read_text()
        head, separator, _ = source.partition('out=repo/')
        self.assertTrue(separator, 'snapshot script must carry the partition marker')
        self.assertEqual(source.count('out=repo/'), 1, 'partition marker must be unique')

        fake_cluster = types.ModuleType('cluster')
        fake_cluster.NODES = ('node0', 'node1', 'node2')
        fake_cluster.ROOT = Path('/tmp')
        fake_cluster.config = lambda *a, **k: {}

        def ssh(c, node, cmd, args=(), capture=False, sudo=False):
            out = types.SimpleNamespace()
            public_ip = {'node0': '128.105.144.1', 'node1': '128.105.144.2', 'node2': '128.105.144.3'}[node]
            if 'ip -j address; ip -j route show default' in cmd:
                if node == 'node0':
                    out.stdout = json.dumps([{'ifname': 'eno1', 'addr_info': [{'family': 'inet', 'local': '128.105.144.1', 'prefixlen': 22}]}]) + '\n' + json.dumps([{'dst': 'default', 'gateway': '128.105.144.1', 'dev': 'eno1', 'prefsrc': public_ip}])
                else:
                    ip = '10.10.1.2' if node == 'node1' else '10.10.1.3'
                    out.stdout = json.dumps([{'ifname': 'enp1s0', 'addr_info': [{'family': 'inet', 'local': ip, 'prefixlen': 24}]}, {'ifname': 'eno1', 'addr_info': []}]) + '\n' + json.dumps([{'dst': 'default', 'gateway': '128.105.144.1', 'dev': 'eno1', 'prefsrc': public_ip}])
            elif 'route=json.loads' in cmd:
                out.stdout = json.dumps({'dev': 'enp1s0'})
            elif 'tc -j qdisc show dev' in cmd:
                out.stdout = json.dumps([{'kind': 'mq', 'root': True}])
            else:
                out.stdout = json.dumps({'active_or_suspended_ax_tasks': 0})
            return out

        fake_cluster.ssh = ssh

        baseline = {
            'node0': {'addresses': {'eno1': [['inet', '128.105.144.1', 22]]}, 'default': [{'dst': 'default', 'gateway': '128.105.144.1', 'dev': 'eno1', 'prefsrc': '128.105.144.1'}]},
            'node1': {'addresses': {'enp1s0': [['inet', '10.10.1.2', 24]]}, 'default': [{'dst': 'default', 'gateway': '128.105.144.1', 'dev': 'eno1', 'prefsrc': '128.105.144.2'}]},
            'node2': {'addresses': {'enp1s0': [['inet', '10.10.1.3', 24]]}, 'default': [{'dst': 'default', 'gateway': '128.105.144.1', 'dev': 'eno1', 'prefsrc': '128.105.144.3'}]},
        }
        config = {'NODE0_IP': '10.10.1.1', 'NODE1_IP': '10.10.1.2', 'NODE2_IP': '10.10.1.3'}

        with mock.patch.dict(sys.modules, {'cluster': fake_cluster}):
            ns = {'__file__': str(script_path), 'CONFIG': config, 'BASELINE': baseline}
            exec(compile(head, str(script_path), 'exec'), ns)
        report = ns['report']
        self.assertTrue(report['original_addresses_and_default_routes_unchanged'])
        self.assertEqual(report['private_qdisc_roots'], {'node1': ['mq'], 'node2': ['mq']})
        self.assertEqual(report['private_interfaces'], {'node1': 'enp1s0', 'node2': 'enp1s0'})
        self.assertEqual(report['final_state'], {'active_or_suspended_ax_tasks': 0})


if __name__ == '__main__':
    unittest.main()
