"""Publish the complete E1 API-site ablation independently of later E4 work."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import subprocess
import tarfile

REPO=Path(__file__).resolve().parents[2]


def publish(root,output):
    study=root/'e1-control';summary=json.loads((study/'analysis/summary.json').read_text())
    if summary['primary_runs']!=48 or summary['verified_runs']!=48 or summary['api_calls']!=0 or summary['questions_passed']!=144:raise ValueError('Complete verified E1 required')
    receipt=json.loads((root/'rechecks/e1-reproduction.json').read_text())
    if receipt['status']!='passed':raise ValueError('Independent recomputation required')
    final=json.loads((root/'failure-final-state.json').read_text())
    if not final['original_addresses_and_default_routes_unchanged'] or final['final_state']['active_or_suspended_ax_tasks']!=0:raise ValueError('Post-E1 cleanup audit required')
    output.mkdir(parents=True,exist_ok=False)
    configured=REPO/'cloudlab/.state/task7-api-key';key=configured.read_bytes().strip() if configured.is_file() else b''
    def scan(raw):
        if key and key in raw:raise ValueError('Configured API key in evidence')
        if re.search(rb'-----BEGIN (?:OPENSSH |RSA |EC )?PRIVATE KEY-----',raw):raise ValueError('Private key in evidence')
        if re.search(rb'eyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}',raw):raise ValueError('JWT-like token in evidence')
    for name in ('analysis','figures'):
        shutil.copytree(study/name,output/name)
    for name in ('freeze.json','plan.json','schedule.json','probe-cleanup.json','initial-component-pins.json','api-initial-baseline.json','infrastructure-baseline.json'):
        shutil.copy2(study/name,output/name)
    shutil.copy2(root/'failure-final-state.json',output/'post-e1-cleanup.json')
    shutil.copy2(root/'rechecks/e1-reproduction.json',output/'reproduction-check.json')
    shutil.copy2(root/'pipeline-at-plot-failure.json',output/'plot-failure-state.json')
    shutil.copy2(root/'e1-figures.log',output/'plot-failure.log')
    with tarfile.open(output/'raw-e1-control.tar.gz','w:gz') as archive:
        for path in sorted(study.rglob('*')):
            if path.is_file():scan(path.read_bytes());archive.add(path,arcname='e1-control/'+str(path.relative_to(study)),recursive=False)
        for name in ('e1-prepare.log','e1-validate.log','e1-run.log','e1-cleanup.log','e1-analysis.log','e1-figures-recovery.log'):
            scan((root/name).read_bytes());archive.add(root/name,arcname=name,recursive=False)
    frozen=json.loads((study/'freeze.json').read_text());commit=frozen['source_git'];sources=dict(frozen['sources'])
    extra=['e1_analyze.py','e1_control_analyze.py','round2_present.py','e1_plan.py','task8_scale_repeat.py','task8_scale_analyze.py',
           'research_final_state.py','placement-helper/main.go','placement-helper/go.mod','placement-helper/go.sum','fixtures/task7-golden.json']
    paths=set(sources)|{'cloudlab/agent-executor/'+n for n in extra}|{'cloudlab/scripts/cluster.py'}
    hashes={}
    with tarfile.open(output/'frozen-source.tar.gz','w:gz') as archive:
        for name in sorted(paths):
            raw=subprocess.check_output(['git','show',commit+':'+name],cwd=REPO);digest=hashlib.sha256(raw).hexdigest()
            if name in sources and sources[name]!=digest:raise ValueError('Source blob does not match execution freeze')
            scan(raw);item=tarfile.TarInfo(name);item.size=len(raw);item.mode=0o644;archive.addfile(item,io.BytesIO(raw));hashes[name]=digest
    (output/'source-hashes.json').write_text(json.dumps({'source_git':commit,'files':hashes},indent=2)+'\n')
    text='''# 第二轮E1-C：API站点消融48轮完成

新租约qiankong-332470；3个完整区组、48/48正式轮、144项独立题目检查、0模型API调用。
10轮布局/网络smoke和pre-GO取消清理验证单独保存，未并入正式均值。
四组Agent角色映射固定，只将Substrate API从node5/B移至node3/A；元数据库始终node1/A。
egress=node2、relay=node1、router=node4、AX Server=node3保持固定，正式运行前后其他持久基础设施UID/落点不变。

![API站点与业务耗时](figures/business.png)

每格n=3，均值ms；API同站点不等于同物理机：

|固定角色布局|跨站点API 0ms|同站点API 0ms|跨站点API 50ms|同站点API 50ms|50ms同站点相对变化|
|---|---:|---:|---:|---:|---:|
'''
    for strategy in ('staged','balanced_random','actor_cut','network_aware'):
        values=[next(c['metrics']['workflow_ms']['mean'] for c in summary['cells'] if c['strategy']==strategy and c['api_profile']==p and c['extra_rtt_ms']==rtt) for rtt in (0,50) for p in ('api_cross_site','api_same_site')]
        text+='|'+strategy+'|'+'|'.join(f'{v:.2f}' for v in values)+f'|{(values[3]/values[2]-1)*100:+.2f}%|\n'
    text+='''
50ms下API同站点的业务均值降低约62%–68%；0ms没有一致优势。结果支持进一步研究同步控制依赖，
不构成逐RPC因果分解或普遍加速证明。API重启/缓存、物理共享和沙箱节流仍未完全隔离，每格只有3次。
四个角色布局来自上一轮冻结映射，未根据本批结果重选；未复制旧网络标定或预测值，两个租约不合并统计。
同站点API/50ms时network_aware布局约924.57ms、staged约1043.65ms；该均值差仍须保留小样本边界，不能据此宣布原预测模型已验证。

analysis/runs.csv保存48轮原值、启动/清理/生命周期、节点CPU/内存/私网TX等；paired-api-effect.csv保存同block/布局/RTT配对差。
物理TX包括控制与背景流量，不能直接解释为纯业务载荷减少。API配置迁移成本未独立计时，不计入逐请求业务时间。
四份分析文件在全新目录独立复算后逐字节一致，见reproduction-check.json；未重跑或替换任何正式样本。

post-e1-cleanup.json是2026-12-29 20:11北京时间的历史审计：原地址/默认路由相同、私网mq、临时Task/Gateway/Workspace/Job/凭据无残留、五池各1。
随后已开始独立E4验收，不能将这份历史审计称作整个集群当前空闲状态。旧主机地址也不代表租约到期后仍可访问。
本地绘图曾因venv解释器符号链接被resolve成系统Python停止；修复后仅补图，实验数据保持原样。失败日志和状态随目录保留。

raw-e1-control.tar.gz包含全部正式、smoke、取消、网络、应用路径、基础设施与执行记录；frozen-source.tar.gz从原Git blob逐文件核对SHA。
复算时解压到全新目录，运行e1_control_analyze.py e1-control --output NEW，再以安装matplotlib的venv执行round2_present.py NEW --kind e1 --output NEW_FIGURES。
勿使用已过期的SSH配置直接启动新物理实验；先确认新租约和私网基线。
'''
    (output/'README.md').write_text(text)
    for p in output.rglob('*'):
        if p.is_file() and p.suffix!='.gz':scan(p.read_bytes())
    manifest={str(p.relative_to(output)):hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(output.rglob('*')) if p.is_file()}
    (output/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n');return {'files':len(manifest),'output':str(output)}


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('root',type=Path);p.add_argument('--output',type=Path,required=True);a=p.parse_args();print(json.dumps(publish(a.root,a.output)))
