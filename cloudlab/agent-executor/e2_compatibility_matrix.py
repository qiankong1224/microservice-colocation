"""Measured dependency compatibility vs separate fail-closed reuse eligibility."""
import argparse
import csv
import json
from pathlib import Path

from ax_runtime import IMAGE
from sandbox_compatibility import CHECKS,compatibility_report


def build(core,vision,output):
    data=json.loads((core/'results.json').read_text());mock=json.loads((vision/'results.json').read_text())
    if data['status']!='completed' or mock['status']!='completed' or mock['mock']['correct'] is not True:raise ValueError('Ended verified inputs required')
    descriptors={e:next(r['description'] for r in data['samples'] if r['environment']==e) for e in ('Light','Data')}
    descriptors['Vision']=mock['description']
    requirements={'Light':{},'Data':{'numpy':'2.3.5','pandas':'2.3.3','psycopg':'3.2.13','psycopg-binary':'3.2.13'},'Vision':{'pillow':'12.0.0'}}
    rows=[]
    for available,description in descriptors.items():
        for requested,packages in requirements.items():
            policies={'filesystem_policy':'controlled-owned-workspace','database_policy':'fixed-readonly-tool-or-no-db','network_policy':'fixed-no-task-gateway'}
            req={'image_digest':IMAGE,'python_version':description['python_version'],'packages':packages,
                 'resources':{'cpu_millicores':500,'memory_bytes':512*1024**2,'gpu_count':0},
                 'tenant_id':'controller-owned','security_domain':'controlled-fixed-tools','arbitrary_code':False,
                 'reuse_mode':'clean_reuse','agent_id':'hypothetical-next-agent','logical_task_id':'hypothetical-next-task',**policies}
            cap={k:req[k] for k in ('image_digest','python_version','resources','tenant_id','security_domain',*policies)}
            cap.update(packages=description['packages'],base_image_verified=True,dependency_layer_user_writable=None)
            state={'tenant_id':req['tenant_id'],'security_domain':req['security_domain'],'status':'ready',
                'dependency_integrity_verified':None,'safety_domain_verified':True,'arbitrary_code_executed':False,
                'cleanup_results':{k:True for k in CHECKS},'credentials_rebound_to':None,
                **{p+'_rebound':False for p in policies}}
            result=compatibility_report(req,cap,state)
            dep=all(description['packages'].get(k)==v for k,v in packages.items())
            rows.append({'available_environment':available,'requested_environment':requested,
                'python_version':description['python_version'],'dependency_match':dep,
                'required_packages':json.dumps(packages,sort_keys=True),'observed_packages':json.dumps(description['packages'],sort_keys=True),
                'automatic_reuse_eligible':result['compatible'],'rejection_reasons':';'.join(result['failures']),
                'dependency_integrity':'unverified immutable boundary','identity_and_policy_rebind':'not verified',
                'scope':'Measured package facts; hypothetical next-Agent request; no automatic reuse approval'})
    output.mkdir(parents=True,exist_ok=False)
    with (output/'compatibility-matrix.csv').open('w',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    (output/'README.md').write_text('# 依赖兼容性与安全资格分开判断\n\n九格矩阵的包版本来自Light/Data生命周期记录与Pillow12 Mock实测。\nLight的标准库要求可被三类环境满足；Data需要NumPy/Pandas/psycopg；Vision需要Pillow。\n依赖满足只是必要条件。不可写依赖层、完整性与新Agent身份/策略重新绑定均未得到完整运行时证明，因此这些假想跨Agent请求均不自动放行。\n不把受控同Task基准误称为已完成生产多租户安全复用。\n')
    return rows


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('core',type=Path);p.add_argument('vision',type=Path);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    rows=build(a.core,a.vision,a.output);print(json.dumps({'cells':len(rows),'automatic_reuse_approved':sum(r['automatic_reuse_eligible'] for r in rows)}))
