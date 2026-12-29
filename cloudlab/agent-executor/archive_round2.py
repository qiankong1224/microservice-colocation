"""Publish verified second-round evidence, frozen sources and all raw records.

No SSH, cluster changes, model credentials, dependency wheels or local configs.
Read-only offline verification must finish before this publisher is invoked.
"""
import argparse
import csv
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import subprocess
import tarfile

REPO=Path(__file__).resolve().parents[2]


def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()


def archive(root,output,deployment,state):
    pipeline=json.loads((root/'pipeline.json').read_text());final=json.loads((root/'final-state.json').read_text())
    one=json.loads((root/'e1-control/analysis/summary.json').read_text());four=json.loads((root/'e4-repeat/analysis/checks.json').read_text())
    if pipeline['status']!='completed' or one['primary_runs']!=48 or one['api_calls']!=0 or four['cells']!=48 or four['n_per_cell']!=3 or four['status']!='verified':raise ValueError('Full independently verified studies required; partial evidence needs a separate explicit archive')
    if not final['original_addresses_and_default_routes_unchanged'] or final['final_state']['active_or_suspended_ax_tasks'] or final['final_state']['remaining_workspaces']:raise ValueError('Final cleanup audit failed')
    output.mkdir(parents=True,exist_ok=False)
    keyfile=REPO/'cloudlab/.state/task7-api-key';secret=keyfile.read_bytes().strip() if keyfile.is_file() else b''
    def scan(raw):
        if secret and secret in raw:raise ValueError('Configured model key detected')
        if re.search(rb'-----BEGIN (?:OPENSSH |RSA |EC )?PRIVATE KEY-----',raw):raise ValueError('Private key detected')
        if re.search(rb'eyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}',raw):raise ValueError('JWT-like credential detected')
    def copy(source,target):
        if source.is_dir():shutil.copytree(source,target)
        else:shutil.copy2(source,target)
    for name in ('pipeline.json','final-state.json','e4-frozen-repeat-plan.json','e4-infrastructure-baseline.json',
                 'e4-pilot-infrastructure-after.json','e4-repeat-infrastructure-after.json'):
        copy(root/name,output/name)
    for name in ('e1-control','e4-pilot','e4-repeat'):
        destination=output/name;destination.mkdir()
        for part in ('analysis','figures','freeze.json','plan.json','schedule.json','prepared.json','supervisor.json','runtime-prepared.json','probe-cleanup.json'):
            if (root/name/part).exists():copy(root/name/part,destination/part)
        if (root/name/'raw/results/results.json').exists():copy(root/name/'raw/results/results.json',destination/'results.json')
    with tarfile.open(output/'raw-complete-campaign.tar.gz','w:gz') as package:
        for path in sorted(root.rglob('*')):
            relative=path.relative_to(root)
            if 'matplotlib-cache' in relative.parts or not path.is_file():continue
            raw=path.read_bytes()
            if path.name.endswith('.tar.gz'):
                with tarfile.open(path) as nested:
                    for member in nested.getmembers():
                        if member.isfile():scan(nested.extractfile(member).read())
            else:scan(raw)
            package.add(path,arcname=str(relative),recursive=False)
    # Save exact executed source blobs, not a working-tree approximation.
    source_manifest={};code_commit=pipeline['source_git']
    paths=set(json.loads((root/'e1-control/freeze.json').read_text())['sources'])
    for part in ('e4-pilot','e4-repeat'):
        prepared=json.loads((root/part/'prepared.json').read_text())
        for name,digest in prepared['sources'].items():
            path='cloudlab/agent-executor/'+name;raw=subprocess.check_output(['git','show',code_commit+':'+path],cwd=REPO)
            if hashlib.sha256(raw).hexdigest()!=digest:raise ValueError('Executed E4 runtime differs from campaign source commit')
            paths.add(path)
    paths|={'cloudlab/agent-executor/'+n for n in ('e1_analyze.py','e1_plan.py','e1_control_analyze.py','e4_analyze.py','e4_campaign.py','e4_collect.py','e4_schedule.py',
        'round2_campaign.py','round2_present.py','research_final_state.py','task8_scale_repeat.py','task8_scale_analyze.py','fixtures/task7-golden.json',
        'placement-helper/main.go','placement-helper/main_test.go','placement-helper/go.mod','placement-helper/go.sum','deploy.py','bootstrap.go','versions.json')}
    paths.add('cloudlab/scripts/cluster.py')
    e1_hashes=json.loads((root/'e1-control/freeze.json').read_text())['sources']
    with tarfile.open(output/'frozen-runtime-source.tar.gz','w:gz') as package:
        for path in sorted(paths):
            raw=subprocess.check_output(['git','show',code_commit+':'+path],cwd=REPO);digest=hashlib.sha256(raw).hexdigest()
            if path in e1_hashes and e1_hashes[path]!=digest:raise ValueError('Executed E1 source differs from campaign source commit')
            scan(raw);entry=tarfile.TarInfo(path);entry.size=len(raw);entry.mode=0o644;package.addfile(entry,io.BytesIO(raw));source_manifest[path]=digest
    (output/'frozen-source-hashes.json').write_text(json.dumps({'source_git':code_commit,'files':source_manifest},indent=2)+'\n')
    if pipeline.get('continuation_source_git'):
        commit=pipeline['continuation_source_git'];continuation=output/'continuation';continuation.mkdir()
        name='cloudlab/agent-executor/round2_campaign.py';raw=subprocess.check_output(['git','show',commit+':'+name],cwd=REPO);scan(raw)
        (continuation/'round2_campaign.py').write_bytes(raw)
        (continuation/'source.json').write_text(json.dumps({'source_git':commit,'sha256':hashlib.sha256(raw).hexdigest(),
            'scope':'Local venv interpreter preservation and guarded continuation; completed E1 runs not replayed; E4 frozen runtime sources unchanged'},indent=2)+'\n')
    evidence=output/'deployment';evidence.mkdir()
    for name in ('nodes.txt','pods.txt','pod-network.txt','flannel-source.json','probe-cleaned.txt'):
        if (deployment/name).is_file():copy(deployment/name,evidence/name)
    for name in ('network-before.json','inventory-summary.json','deployment-probe-cleanup.json','round2-freeze-tests.log','round2-continuation-tests.log'):
        if (state/name).is_file():copy(state/name,evidence/name)
    runtime_path=Path((state/'ax-runtime-evidence-path').read_text().strip())
    for name in ('verification-task-identities.json','task-node-evidence.json','scope.txt','task-image.json','previous-verifier-compatibility.json','SUCCESS'):
        if (runtime_path/name).is_file():copy(runtime_path/name,evidence/name)
    with tarfile.open(output/'raw-deployment-validation.tar.gz','w:gz') as package:
        directories={'cluster':deployment,'ax-runtime':runtime_path}
        for label,marker in (('ax-tools','ax-tools-evidence-path'),('ax-deploy','ax-deploy-evidence-path')):
            directories[label]=Path((state/marker).read_text().strip())
        for label,directory in directories.items():
            for path in sorted(directory.rglob('*')):
                if path.is_file():scan(path.read_bytes());package.add(path,arcname=label+'/'+str(path.relative_to(directory)),recursive=False)
        # Deliberately exclude SSH configuration, agents, keys, environment files.
        files=[*state.glob('node*-inventory.json'),*state.glob('node*-install.log')]
        files += [state/n for n in ('network-before.json','inventory-summary.json','installed.json','deployment-probe-cleanup.json')]
        for path in files:
            scan(path.read_bytes());package.add(path,arcname='initial-state/'+path.name,recursive=False)
    text='''# 第二轮六节点：控制路径消融与E4重复

新租约qiankong-332470；与上一轮独立分析，不混合重复或网络标定。完整数据、冻结代码、图表和清理证据见本目录。
E1-C：2个API站点×4组固定角色布局×0/50ms×3完整区组，48轮、144项题目校验。
E4-R：4种方案×2负载×0/50ms×3完整区组，48格；同租约另有16格实机验收，未计入重复统计。
所有运行使用scripted固定逻辑；本轮模型API调用为0。

## API站点干预

固定egress=node2、relay=node1、router=node4、AX Server=node3、元数据库=node1。
API跨站点配置为node5/B，同站点配置为node3/A；同站点不等于同机。
四组角色布局从前一轮冻结映射复制，未引入旧标定值，也未根据本批结果重选布局。

|固定角色布局|跨站点API 0ms(ms)|同站点API 0ms(ms)|跨站点API 50ms(ms)|同站点API 50ms(ms)|
|---|---:|---:|---:|---:|
'''
    for strategy in ('staged','balanced_random','actor_cut','network_aware'):
        values=[next(c['metrics']['workflow_ms']['mean'] for c in one['cells'] if c['strategy']==strategy and c['api_profile']==profile and c['extra_rtt_ms']==rtt) for rtt in (0,50) for profile in ('api_cross_site','api_same_site')]
        text+='|'+strategy+'|'+'|'.join(f'{v:.2f}' for v in values)+'|\n'
    text+='''
![API站点与业务耗时](e1-control/figures/business.png)

## E4重复

SQL Agent=node4，独立PostgreSQL=node1；Tool在node4/node1/node3或Direct。
每次新建TLS连接；两负载分别是4行服务端聚合和10000行真实明细统计缩减。完整SQL结果hash与独立算术检查一致。
48格顺序严格使用上一轮16格通过后冻结的计划；当前租约16格smoke和同版本校验通过后才放行。
21个独立Task/actor UID、12个准备组，准备与就绪后业务分开；最多同时2个实验Task。
完整表见[e4-repeat/analysis/summary.csv](e4-repeat/analysis/summary.csv)、[逐区组与Direct的配对差](e4-repeat/analysis/paired-direct.csv)。

每格三次的就绪后业务均值，单位ms：

|方案|聚合0ms|聚合50ms|明细分析0ms|明细分析50ms|
|---|---:|---:|---:|---:|
'''
    with (root/'e4-repeat/analysis/summary.csv').open() as file:
        rows=list(csv.DictReader(file))
    for scheme in ('Direct','Tool-near-agent','Tool-near-db','Tool-remote'):
        values=[next(float(r['agent_end_to_end_ms_mean']) for r in rows if r['scheme']==scheme and r['load']==load and int(r['extra_rtt_ms'])==rtt)
                for load in ('aggregate','row_analysis') for rtt in (0,50)]
        text+='|'+scheme+'|'+'|'.join(f'{v:.2f}' for v in values)+'|\n'
    text+='''
![E4三次重复](e4-repeat/figures/business.png)

每格3次仍是描述性先导。API重启/缓存、实际共享代理、同机竞争和逐沙箱节流未完全隔离；没有逐RPC因果证明或普遍加速声明。
物理NIC TX含背景与控制，JSON大小不是线缆字节。完整区组主统计，失败与所有smoke保留于raw，未挑选有利轮次。
原地址/默认路由哈希一致，私网mq、临时Task/Workspace/Gateway/Job/凭据与数据库已清理，五池各恢复1。

## 复算与来源

raw-complete-campaign.tar.gz保存本轮完整控制/运行数据，仅排除无关matplotlib字体缓存；不含wheel缓存或本机SSH/模型配置。
raw-deployment-validation.tar.gz保存新租约部署、初始网络/硬件和五worker验收，包括旧两worker检查的独立诊断，未计入业务采样。
frozen-runtime-source.tar.gz从原Git blob核验每个执行文件SHA后生成；来源和哈希另列。
解压到全新目录，运行e1_control_analyze.py、e4_analyze.py --repeat-plan，再用round2_present.py绘图；不能覆盖原始analysis目录。
本地绘图曾因虚拟环境解释器符号链接被resolve为系统Python而停止，E1采样及清理已先完成；修复后仅重做绘图并继续未启动的E4。原失败状态、日志与后续控制器源码均保留，未重跑E1或替换样本。
数据库和Task通过Gateway/egress访问；最终审计是有时间戳的租期内快照，不能把旧主机地址当作未来访问授权。
'''
    (output/'README.md').write_text(text)
    for path in output.rglob('*'):
        if path.is_file() and not path.name.endswith('.gz'):scan(path.read_bytes())
    manifest={str(p.relative_to(output)):sha(p) for p in sorted(output.rglob('*')) if p.is_file()}
    (output/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
    return {'files':len(manifest),'output':str(output)}


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('root',type=Path);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--deployment',type=Path,required=True);p.add_argument('--state',type=Path,required=True);a=p.parse_args()
    print(json.dumps(archive(a.root,a.output,a.deployment,a.state)))
