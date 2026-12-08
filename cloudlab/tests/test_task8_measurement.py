import copy
import subprocess
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'agent-executor'))
import task8_measure as measure
import task8_batch as batch
import task8_analyze as analyze


class MeasurementProtocolTests(unittest.TestCase):
    def test_persistent_binary_stdin_error_redaction_and_reuse(self):
        p=subprocess.Popen([sys.executable,'-u','-c',measure.RPC_SERVER],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        client=measure.Connections({});client.processes={'test':p};client.locks={'test':threading.Lock()}
        try:
            payload=bytes(range(256))
            self.assertEqual(client.call('test',"import sys,hashlib;print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest())",payload).decode().strip(),batch.hashlib.sha256(payload).hexdigest())
            with self.assertRaises(RuntimeError) as caught:client.call('test',"raise ValueError('sensitive-fixture')")
            self.assertNotIn('sensitive-fixture',str(caught.exception))
            self.assertEqual(client.call('test',"print('continued')"),b'continued\n')
        finally:
            client.__exit__();p.stdout.close()
        self.assertEqual(p.stderr.read(),b'');p.stderr.close()

    def test_fixed_orders_balanced_and_budget_bounded(self):
        plans={k:{'path':'fixture','sha256':'digest'} for k in ('scripted-0','scripted-131072','llm-0')}
        a=batch.make_schedule(plans);b=batch.make_schedule(plans)
        self.assertEqual(a['pairs'],b['pairs']);self.assertEqual(len(a['pairs']),19)
        for context in (0,131072):
            groups=[p for p in a['pairs'] if p['mode']=='scripted' and p['context_bytes']==context]
            self.assertEqual(len(groups),8)
            self.assertEqual(sum(p['order'][0]=='baseline' for p in groups),4)
        self.assertEqual(a['api_calls_cap_including_profile'],90)

    def row(self,variant):
        return {'pair_id':'pair-1','variant':variant,'mode':'scripted','sql_context_bytes':0,'plan_sha256':'same',
                'run_id':variant,**{k:(10 if variant=='baseline' else 8) for k in ('case_mean_ms','private_nic_tx_bytes','controller_wall_ms','estimated_private_application_bytes')}}

    def test_pairs_preserve_order_and_negative_and_positive_differences(self):
        a,b=self.row('baseline'),self.row('recommended')
        b['case_mean_ms']=12
        result=analyze.paired([b,a])[0]
        self.assertEqual(result['first_variant'],'recommended')
        self.assertEqual(result['case_mean_ms_difference'],2)
        self.assertEqual(result['private_nic_tx_bytes_difference'],-2)
        self.assertEqual(result['case_mean_ms_reduction_percent'],-20)

    def test_incomplete_duplicate_or_mixed_pairs_are_not_silently_excluded(self):
        a,b=self.row('baseline'),self.row('recommended')
        with self.assertRaises(ValueError):analyze.paired([a])
        with self.assertRaises(ValueError):analyze.paired([a,a,b])
        b['plan_sha256']='changed'
        with self.assertRaises(ValueError):analyze.paired([a,b])


if __name__=='__main__':unittest.main()
