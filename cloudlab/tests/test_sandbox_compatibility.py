import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'agent-executor'))
from sandbox_compatibility import CHECKS,compatible,compare_costs


def descriptors():
    image='docker.io/library/python@sha256:'+'a'*64
    r={'image_digest':image,'python_version':'3.12.12','packages':{'NumPy':'2.3.5'},
       'resources':{'cpu_millicores':500,'memory_bytes':512*1024**2,'gpu_count':0},
       'filesystem_policy':'controlled-v1','database_policy':'readonly-v1','network_policy':'mock-only-v1',
       'tenant_id':'synthetic-tenant','security_domain':'trusted-tools','agent_id':'next-agent',
       'logical_task_id':'next-task','reuse_mode':'clean_reuse','arbitrary_code':False}
    c={**r,'base_image_verified':True,'dependency_layer_user_writable':False,'packages':{'numpy':'2.3.5','pandas':'2.3.3'}}
    s={'tenant_id':r['tenant_id'],'security_domain':r['security_domain'],'last_agent_id':'previous-agent',
       'logical_task_id':'previous-task','status':'ready','dependency_integrity_verified':True,
       'arbitrary_code_executed':False,'safety_domain_verified':True,'session_reuse_authorized':True,
       'cleanup_results':dict.fromkeys(CHECKS,True),'credentials_rebound_to':r['agent_id'],
       'filesystem_policy_rebound':True,'database_policy_rebound':True,'network_policy_rebound':True}
    return r,c,s


class CompatibilityTests(unittest.TestCase):
    def test_complete_controlled_cleanup_and_rebind_can_reuse(self):
        self.assertTrue(compatible(*descriptors()))

    def test_each_marker_category_and_unknown_state_fail_closed(self):
        r,c,s=descriptors()
        for check in CHECKS:
            changed=copy.deepcopy(s);changed['cleanup_results'][check]=False
            self.assertFalse(compatible(r,c,changed),check)
        self.assertFalse(compatible(r,c,{}))

    def test_security_and_dependency_boundaries_override_fast_reuse(self):
        r,c,s=descriptors()
        for key,value in [('tenant_id','other'),('security_domain','other'),('arbitrary_code',True)]:
            self.assertFalse(compatible({**r,key:value},c,s))
        self.assertFalse(compatible(r,{**c,'dependency_layer_user_writable':True},s))
        self.assertFalse(compatible(r,{**c,'packages':{'numpy':'1.0'}},s))
        self.assertFalse(compatible(r,c,{**s,'credentials_rebound_to':'previous-agent'}))
        self.assertFalse(compatible({**r,'resources':{**r['resources'],'gpu_count':1}},c,s))

    def test_suspend_resume_is_continuation_not_cleaning(self):
        r,c,s=descriptors();r.update(reuse_mode='suspend_resume',logical_task_id=s['logical_task_id'],agent_id=s['last_agent_id'])
        s.update(status='suspended',cleanup_results=dict.fromkeys(CHECKS,False))
        self.assertTrue(compatible(r,c,s))
        self.assertFalse(compatible({**r,'logical_task_id':'different-task'},c,s))

    def test_costs_never_override_incompatibility(self):
        reuse=dict.fromkeys(('cleanup','verify','rebind','adapt','queue'),1)
        fresh={'create':100,'initialize':100,'queue':1}
        self.assertEqual(compare_costs(reuse,fresh,compatible_result=False,data_source='synthetic')['selected'],'fresh')
        self.assertEqual(compare_costs(reuse,fresh,compatible_result=True,data_source='synthetic')['selected'],'reuse')
        with self.assertRaises(ValueError):compare_costs({**reuse,'queue':float('nan')},fresh,compatible_result=True,data_source='measured')


if __name__=='__main__':unittest.main()
