"""Archive independently verified six-node E1 pilot and exact frozen sources."""
import argparse
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile

from e1_analyze import analyze


def archive(root,output):
    if output.exists():raise ValueError('Never overwrite an evidence archive')
    stage=Path(tempfile.mkdtemp(prefix='e1-archive-',dir=Path(__file__).resolve().parents[1]/'.state'))
    review=stage/'verified';summary,_=analyze(root,review)
    if summary!=json.loads((root/'analysis/summary.json').read_text()):raise ValueError('Independent summary mismatch')
    if (summary['primary_runs'],summary['questions_passed'],summary['api_calls'])!=(24,72,0):raise ValueError('Full pilot not complete')
    final=json.loads((root/'final-state.json').read_text())
    if not final['original_addresses_and_default_routes_unchanged'] or final['final_state']['active_or_suspended_ax_tasks'] or final['final_state']['remaining_gateways'] or not final['final_state']['credential_directory_empty']:
        raise ValueError('Final safety check failed')
    public=stage/'public';public.mkdir()
    for name in ('summary.json','runs.csv','timelines.json'):shutil.copyfile(review/name,public/name)
    for name in ('plan.json','preregistration.json','source-hashes.json','input-hashes.json','freeze-manifest.json'):
        shutil.copyfile(root/'frozen'/name,public/name)
    for name in ('topology.json','final-state.json','supervisor-provenance.json','probe-cleanup.json','native-rtt.json','link-speeds.json'):
        shutil.copyfile(root/name,public/name)
    shutil.copytree(root/'presentation',public/'figures')
    with (root/'frozen/candidates.csv').open('rb') as src,gzip.open(public/'candidates.csv.gz','wb') as dst:shutil.copyfileobj(src,dst)
    keyfile=Path(__file__).resolve().parents[1]/'.state/task7-api-key';key=keyfile.read_bytes().strip() if keyfile.is_file() else b''
    def safe(data):
        if key and key in data:raise ValueError('Configured API Key present')
        if re.search(rb'-----BEGIN (?:OPENSSH |RSA |EC )?PRIVATE KEY-----',data):raise ValueError('Private key block present')
        if re.search(rb'eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}',data):raise ValueError('Token-like value requires review')
    def anonymous(info):info.uid=info.gid=0;info.uname=info.gname='';return info
    with tarfile.open(public/'raw-e1.tar.gz','w:gz') as bundle:
        for source in sorted(root.rglob('*')):
            if source.is_symlink():raise ValueError('Unexpected symlink in evidence')
            if source.is_file():
                safe(source.read_bytes());bundle.add(source,arcname=str(source.relative_to(root)),recursive=False,filter=anonymous)
    plan=json.loads((public/'plan.json').read_text());commit=plan['source_git']
    sources=json.loads((public/'source-hashes.json').read_text())
    supervisor=json.loads((public/'supervisor-provenance.json').read_text())
    sources['cloudlab/agent-executor/e1_supervisor.py']=supervisor['sha256']
    with tarfile.open(public/'runtime-source.tar.gz','w:gz') as bundle:
        for name,wanted in sources.items():
            revision=supervisor['source_git'] if name.endswith('/e1_supervisor.py') else commit
            content=subprocess.check_output(['git','show',revision+':'+name])
            if hashlib.sha256(content).hexdigest()!=wanted:raise ValueError('Git source does not match frozen hash: '+name)
            safe(content);info=tarfile.TarInfo(name);info.size=len(content);info.mode=0o644;bundle.addfile(info,io.BytesIO(content))
    cells={(c['strategy'],c['extra_rtt_ms']):c for c in summary['cells']}
    strategies=('staged','balanced_random','actor_cut','network_aware')
    lines=[]
    for rtt in (0,50):
        baseline=cells['staged',rtt]['metrics']['workflow_ms']['mean']
        for strategy in strategies:
            m=cells[strategy,rtt]['metrics'];elapsed=m['workflow_ms']['mean'];tx=m['private_nic_tx_bytes']['mean']/1e6
            lines.append(f'| {rtt} | `{strategy}` | {elapsed:.2f} | {(elapsed/baseline-1)*100:+.2f}% | {tx:.3f} |')
    roles=tuple(plan['strategies']['staged']['placement'])
    placement='\n'.join('| '+r+' | '+' | '.join(plan['strategies'][s]['placement'][r] for s in strategies)+' |' for r in roles)
    startup_waits=sum(len(json.loads(p.read_text()).get('startup_capacity_waits',[])) for p in (root/'formal').glob('coloc-*/session.json'))
    readme=f'''# 六节点 E1：ACN 高延迟共置先导实验

24/24 轮正式运行、3 个完整区组、72 项题目检查通过、0 模型 API 调用。核心代码冻结于 `{commit}`，额外只读基础设施监督器的版本与哈希见 supervisor-provenance。每组合仅 3 次，这是先导实验。

## 主要结果

**本批未支持“50ms 条件下共置优化稳定加速”的假设。** 50ms 下 staged 平均最快；当前 network_aware 比 staged 平均慢约 6.9%，actor_cut 慢约 9.8%。不改变冻结布局或剔除不利轮次。network_aware 与 actor_cut 采用不同布局，但不能据 3 次重复断言两者有可靠优劣。

| 额外跨域 RTT（ms） | 布局 | 业务耗时均值（ms） | 相对同条件 staged 增加 | 私网 TX 均值（MB） |
|---|---|---:|---:|---:|
{chr(10).join(lines)}

业务时间从 Coordinator 内部计时至 Quality 完成；三题一起释放。启动与清理另记，完整控制生命周期包含屏障、校准和采集，不能替代业务时间。物理 TX 是五台 worker 合计，包含控制、协议与背景流量；不扣空窗、不当成纯 RPC payload。

## 拓扑与冻结布局

node0 控制平面；node1–5 是物理 worker。A=node1/2/3，B=node4/5，固定 Agent 槽位 1+2+2+2+2。每轮九个角色运行在九个不同 worker Pod，真实落点在角色日志→worker IP→Pod→物理节点证据中核验。

| 角色 | staged | balanced_random | actor_cut | network_aware |
|---|---|---|---|---|
{placement}

22680 种候选仅离线评分，实机正式测试四个布局，不能称为测量了全部候选。network_aware 在 50ms 选择一次，两档条件固定同布局。全量评分保存为 candidates.csv.gz。

## 路径与诊断

实际 egress=node2、relay=node1、AX Server=node3、router=node4、Substrate API=node5，元数据库与对象存储在 node1。九个 worker 的网络命名空间均观测到通往 egress Service 的连接。SDK 的 CONNECT 验证会同步 GetActor，API 又读取元数据库；该依赖横跨 A/B，因此逻辑端点同在 A 也不能推断没有跨域等待。

主机和 Pod 的跨域 RTT 校准约增加 50ms，同域保持基线。HTTP 诊断在相同 Task 上先预热，再采 5 次，额外保留全部样本；A/B 站点的请求成本均值之外预定中位数用于采样前的近似模型。这里观察到的控制链路关联不等于分离出了每个 RPC 的严格因果贡献，尚缺独立基础设施位置消融。

冻结模型在 50ms 下低估了实际业务时间，且布局排序没有得到本批支持。模型用小 HTTP 请求标定并采用标称 10Gbps 理想序列化时间，没有充分描述大 SQL 结果的协议流控、轮询/缓存状态和竞争。不得用本批正式数据重新拟合后宣称原模型预测成功。

同步依赖与字节量都可能影响耗时，本批不能独立确定谁更重要。节点 CPU/可用内存保留在 runs.csv 和原始计数器中；没有逐沙箱节流指标，不能仅凭节点空闲排除资源限额影响。相同布局 50−0ms 的配对增量见 summary.json。

## 安全、完整性与重建

0/50ms 使用同一 prio/netem 队列，仅匹配对侧私网 worker /32 与 PodCIDR；50ms 双向各 25ms。每轮有 owner token、15 分钟远端恢复定时器、校准及恢复检查。记录确认公网原地址、默认路由未变，私网恢复 mq，AX Task/Gateway/锁/临时模板标签及凭据无残留，五个 WorkerPool 恢复各 1，本次探针 namespace 已删除。

raw-e1.tar.gz 保存完整本次结果目录，包含正式、smoke、中止、profile、失败记录、原始 SQL 行、报告、全部计数器及网络/基础设施证据。runtime-source.tar.gz 从原 Git blob 逐文件校验冻结哈希后保存；不包含密钥或 SSH 配置。独立报告器重新核验 24 轮，并与原汇总逐值一致。figures 是只调整标签位置的演示版，原冻结图仍在原始归档内。

首次前置问题（BusyBox ping 汇总格式、probe CPU 限额抖动、全新 Substrate 默认 atespace、distroless worker 无诊断命令）均保留记录并在正式冻结前解决；正式 24 轮没有失败轮重跑。启动阶段记录了 {startup_waits} 次有界容量等待重试，发生在业务计时前，未重放工具或模型调用。历史 kind、三节点 v3/v5 与本批独立存储和分析。

后续应检验同步控制依赖、真实大消息成本与工具生命周期，继续按 E2/E4 推进；不因本批结果临时挑选有利放置或网络条件。
'''
    (public/'README.md').write_text(readme.replace('请求成本均值之外预定中位数','请求成本的预定中位数'))
    for source in public.rglob('*'):
        if source.is_file() and source.suffix not in ('.gz','.png','.pdf'):safe(source.read_bytes())
    manifest={str(p.relative_to(public)):hashlib.sha256(p.read_bytes()).hexdigest() for p in public.rglob('*') if p.is_file()}
    (public/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
    output.parent.mkdir(parents=True,exist_ok=True);public.rename(output)
    print(json.dumps({'output':str(output),'formal_runs':24,'questions_passed':72,'api_calls':0,'files':len(manifest)}))


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('root',type=Path);p.add_argument('--output',type=Path,required=True);a=p.parse_args();archive(a.root,a.output)
