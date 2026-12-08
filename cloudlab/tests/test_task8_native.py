import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'agent-executor'))
import task8_native as native
import task8_measure as measure
import ax_runtime
import argparse
import tempfile


def spec():
    return {'serviceAccountName':'ax-server','volumes':[
        {'name':'ate-token','projected':{'sources':[{'serviceAccountToken':{'audience':'api.ate-system.svc','expirationSeconds':7200,'path':'token'}}]}},
        {'name':'servicedns-ca','projected':{'sources':[{'clusterTrustBundle':{'path':'trust-bundle.pem'}}]}}]}


class NativePlacementTests(unittest.TestCase):
    def test_job_uses_projected_identity_not_extracted_secrets(self):
        original=spec();job=native.helper_job('coloc-123456789abc','create',original)
        self.assertEqual(original,spec())
        pod=job['spec']['template']['spec']
        self.assertEqual(pod['serviceAccountName'],'ax-server')
        self.assertFalse(pod['automountServiceAccountToken'])
        self.assertEqual(pod['volumes'][0]['projected']['sources'][0]['serviceAccountToken']['expirationSeconds'],600)
        self.assertEqual(pod['nodeSelector'],{'cloudlab-node':'node1'})
        self.assertTrue(all(v['readOnly'] for v in pod['containers'][0]['volumeMounts']))
        self.assertNotIn('stringData',json.dumps(job))
        with self.assertRaises(ValueError):native.helper_job('foreign-task','delete',original)
        with self.assertRaises(ValueError):native.helper_job('coloc-123456789abc','delete-all',original)

    def manager(self, foreign=False):
        s=Mock();s.id='coloc-123456789abc';s.audit={};s.allowed_templates=set()
        s.snapshots={p:{'uid':p} for p in native.POOL_NAMES.values()}
        pools={p:{'metadata':{'uid':p,'labels':{}}} for p in native.POOL_NAMES.values()}
        if foreign:pools['cloudlab-node2']['metadata']['labels'][native.POOL_LABEL]='someone-else'
        def kc(*args):
            if args[2]=='get':return json.dumps(pools[args[4]])
            self.assertEqual(args[2],'label');pool=args[4];label=args[5]
            if label.endswith('-'):pools[pool]['metadata']['labels'].pop(native.POOL_LABEL,None)
            else:pools[pool]['metadata']['labels'][native.POOL_LABEL]=label.split('=',1)[1]
            return ''
        s.kc.side_effect=kc
        manager=native.NativeTemplates(s)
        manager._job=Mock(return_value=[{'name':s.id+'-node1'},{'name':s.id+'-node2'}])
        return manager,s,pools

    def test_only_own_label_added_and_original_state_restored(self):
        manager,s,pools=self.manager();manager.start()
        self.assertEqual(pools['ax-workers']['metadata']['labels'][native.POOL_LABEL],'node1')
        manager.close()
        self.assertTrue(all(not p['metadata']['labels'] for p in pools.values()))
        self.assertTrue(s.audit['native_pool_labels_restored'])
        self.assertEqual(len(s.audit['native_pool_label_snapshots']),2)
        self.assertEqual(manager._job.call_args_list[-1].args,('delete',))

    def test_partial_template_create_failure_still_restores_labels(self):
        manager,s,pools=self.manager();manager._job.side_effect=[RuntimeError('partial API failure'),[]]
        with self.assertRaises(RuntimeError):manager.start()
        manager.close()
        self.assertTrue(all(not p['metadata']['labels'] for p in pools.values()))

    def test_foreign_label_not_overwritten_and_prior_mutation_rolled_back(self):
        manager,s,pools=self.manager(foreign=True)
        with self.assertRaises(ValueError):manager.start()
        manager.close()
        self.assertEqual(pools['cloudlab-node2']['metadata']['labels'][native.POOL_LABEL],'someone-else')
        self.assertEqual(pools['ax-workers']['metadata']['labels'],{})

    def test_concurrent_label_change_is_preserved_and_reported(self):
        manager,s,pools=self.manager();manager.start()
        pools['ax-workers']['metadata']['labels'][native.POOL_LABEL]='changed-by-other'
        with self.assertRaisesRegex(RuntimeError,'restore failed'):manager.close()
        self.assertEqual(pools['ax-workers']['metadata']['labels'][native.POOL_LABEL],'changed-by-other')


class MeasurementSafetyTests(unittest.TestCase):
    def test_only_explicit_capacity_error_retried_before_measurement(self):
        with tempfile.TemporaryDirectory() as td:
            args=argparse.Namespace(exclusive_pools=True,context='test',layout='split',outdir=Path(td))
            s=ax_runtime.Session(args);s.tasks.append('owned')
            s.ax=Mock(side_effect=[ax_runtime.CommandFailed(['ax'],'rpc ResourceExhausted: no worker has room for the actor'), 'ok'])
            with patch.object(ax_runtime.time,'sleep') as sleep:s.resume_owned('owned')
            self.assertEqual(s.ax.call_count,2);sleep.assert_called_once_with(1)
            self.assertEqual(len(s.audit['startup_capacity_waits']),1)
            s.ax=Mock(side_effect=ax_runtime.CommandFailed(['ax'],'permission denied sensitive-fixture'))
            with self.assertRaises(ax_runtime.CommandFailed) as error:s.resume_owned('owned')
            self.assertNotIn('sensitive-fixture',str(error.exception));self.assertEqual(s.ax.call_count,1)
            s.ax=Mock(side_effect=ax_runtime.CommandFailed(['ax'],'no worker has room for the actor'))
            with patch.object(ax_runtime.time,'monotonic',side_effect=[0,31]):
                with self.assertRaises(ax_runtime.CommandFailed):s.resume_owned('owned')
            self.assertEqual(s.ax.call_count,1)
            with self.assertRaises(ValueError):s.resume_owned('foreign')

    def test_counter_delta_rejects_resets_and_interface_drift(self):
        before={n:{'interface':'private','tx_bytes':100,'rx_bytes':200,'tx_packets':5,'rx_packets':8,'monotonic_ns':1000000000} for n in ('node1','node2')}
        after=copy.deepcopy(before)
        for v in after.values():
            v.update(tx_bytes=150,rx_bytes=250,tx_packets=6,rx_packets=9,monotonic_ns=2000000000)
        self.assertEqual(measure.counter_delta(before,after)['node1']['tx_bytes'],50)
        after['node1']['tx_bytes']=1
        with self.assertRaisesRegex(ValueError,'reset'):measure.counter_delta(before,after)
        after['node1']['interface']='management'
        with self.assertRaisesRegex(ValueError,'interface'):measure.counter_delta(before,after)

    def test_no_credential_cleanup_ssh_for_task_that_never_received_key(self):
        with tempfile.TemporaryDirectory() as td:
            args=argparse.Namespace(exclusive_pools=True,context='test',layout='split',outdir=Path(td),real=True)
            session=ax_runtime.Session(args);session.ax=Mock();session.tasks.append('owned')
            session.release('owned')
            self.assertEqual([c.args[:2] for c in session.ax.call_args_list],[('suspend','task'),('delete','task')])
            session.tasks.append('owned-key')
            session.upload('owned-key','dk','dummy-test-value',private=True)
            session.ax.reset_mock();session.release('owned-key')
            self.assertEqual(session.ax.call_args_list[0].args,('ssh','owned-key','--','rm','-f','/tmp/dk'))
            with self.assertRaises(ValueError):session.upload('foreign','dk','dummy')


if __name__=='__main__':unittest.main()
