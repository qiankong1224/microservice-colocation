"""Fail-closed compatibility for explicitly controlled same-domain reuse.

Descriptors are controller-verified facts, not promises supplied by an Agent.
This gate does not implement OS cleanup or prove absence of arbitrary writes.
Unknown safety state, writable dependency layers, arbitrary code and tenant or
security-domain changes always require an independent fresh environment.
"""
import math
import re

CHECKS=('workdir','temporary_files','python_state','background_processes','user_packages',
        'package_cache','mock_credentials','database_state','network_connections','task_logs')
POLICIES=('filesystem_policy','database_policy','network_policy')
IDENTITY=('tenant_id','security_domain')


def compatibility_report(requirements,capabilities,state):
    failures=[]
    def require(value,code):
        if value is not True:failures.append(code)
    try:
        require(capabilities['base_image_verified'] is True,'base_image_unverified')
        require(bool(re.fullmatch(r'[^\s]+@sha256:[0-9a-f]{64}',requirements['image_digest'])),'image_not_pinned')
        require(requirements['image_digest']==capabilities['image_digest'],'image_mismatch')
        require(requirements['python_version']==capabilities['python_version'],'python_mismatch')
        require(capabilities['dependency_layer_user_writable'] is False,'writable_dependency_layer')
        require(state['dependency_integrity_verified'] is True,'dependency_integrity_unknown')
        require(requirements['arbitrary_code'] is False and state['arbitrary_code_executed'] is False,'arbitrary_code_requires_fresh')
        require(state['safety_domain_verified'] is True,'unknown_safety_domain')
        for key in IDENTITY:
            require(isinstance(requirements[key],str) and bool(requirements[key]) and requirements[key]==state[key]==capabilities[key],key+'_mismatch')
        for policy in POLICIES:require(requirements[policy]==capabilities[policy],policy+'_mismatch')
        for resource in ('cpu_millicores','memory_bytes','gpu_count'):
            wanted=requirements['resources'][resource];available=capabilities['resources'][resource]
            require(type(wanted) is int and type(available) is int and 0<=wanted<=available,'insufficient_'+resource)
        normalize=lambda name:re.sub('[-_.]+','-',name).lower()
        packages={normalize(n):v for n,v in capabilities['packages'].items()}
        for name,version in requirements['packages'].items():
            require(isinstance(version,str) and bool(version) and packages.get(normalize(name))==version,'package_mismatch_'+normalize(name))
        mode=requirements['reuse_mode']
        require(mode in ('warm_session','suspend_resume','clean_reuse'),'unsupported_reuse_mode')
        if mode=='suspend_resume':
            require(state['status']=='suspended','not_suspended')
            require(requirements['logical_task_id']==state['logical_task_id'],'different_logical_task')
            require(requirements['agent_id']==state['last_agent_id'],'different_session_owner')
        elif mode=='warm_session':
            require(state['status']=='ready','not_ready')
            require(state['session_reuse_authorized'] is True,'session_reuse_not_authorized')
            require(requirements['agent_id']==state['last_agent_id'],'different_session_owner')
        elif mode=='clean_reuse':
            require(state['status']=='ready','not_ready')
            for check in CHECKS:require(state['cleanup_results'][check] is True,'cleanup_unverified_'+check)
            require(state['credentials_rebound_to']==requirements['agent_id'],'credentials_not_rebound')
            for policy in POLICIES:require(state[policy+'_rebound'] is True,policy+'_not_rebound')
    except (KeyError,TypeError,AttributeError,ValueError):failures.append('missing_or_invalid_descriptor')
    return {'compatible':not failures,'failures':sorted(set(failures)),
            'scope':'Controller-verified controlled tools in one tenant/security domain only; not arbitrary-code sanitization'}


def compatible(task_requirements,sandbox_capabilities,sandbox_state):
    return compatibility_report(task_requirements,sandbox_capabilities,sandbox_state)['compatible']


def compare_costs(reuse,fresh,*,compatible_result,data_source):
    if data_source not in ('measured','synthetic'):raise ValueError('Label the cost source')
    def total(values,keys):
        if set(values)!=set(keys):raise ValueError('Exact component measurements required')
        if any(type(v) not in (float,int) or not math.isfinite(v) or v<0 for v in values.values()):
            raise ValueError('Finite nonnegative component costs required')
        return sum(values.values())
    reuse_ms=total(reuse,('cleanup','verify','rebind','adapt','queue'))
    fresh_ms=total(fresh,('create','initialize','queue'))
    return {'data_source':data_source,'reuse_cost_ms':reuse_ms,'fresh_cost_ms':fresh_ms,
            'selected':'reuse' if compatible_result is True and reuse_ms<fresh_ms else 'fresh',
            'compatibility_passed':compatible_result is True}
