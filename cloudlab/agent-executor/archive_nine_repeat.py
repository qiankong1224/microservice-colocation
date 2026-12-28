"""Publish a verified scripted nine-role repeat batch without SSH/config/keys."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import tarfile
import tempfile

from nine_repeat_report import analyze


def archive(root,output):
    if output.exists():raise ValueError('Do not overwrite an existing evidence archive')
    state=Path(__file__).resolve().parents[1]/'.state'
    state.mkdir(mode=0o700,exist_ok=True)
    stage=Path(tempfile.mkdtemp(prefix='nine-repeat-archive-',dir=state))
    review=stage/'verified';analyze(root,review)
    report=json.loads((review/'report.json').read_text())
    if report['terminal_event']!='campaign_finished' or report['failures'] or report['model_calls_in_completed_formal_runs']:
        raise ValueError('Only a successfully finished zero-model-call batch may be archived here')
    if report['completed_formal_runs']!=report['primary_runs'] or report['primary_runs']!=4*len(report['complete_blocks']):
        raise ValueError('This archive requires complete blocks without orphaned formal runs')
    destination=stage/'public';destination.mkdir()
    for name in ('report.json','runs.csv','edges.csv'):shutil.copyfile(review/name,destination/name)
    for name in ('preregistration.json','plan.json','prepared.json','final-state.json','journal.jsonl'):
        shutil.copyfile(root/name,destination/name)
    key_file=state/'task7-api-key';key=key_file.read_bytes().strip() if key_file.is_file() else b''
    def safe(data):
        if key and key in data:raise ValueError('Configured API Key present; publication blocked')
        if re.search(rb'-----BEGIN (?:OPENSSH |RSA |EC )?PRIVATE KEY-----',data):raise ValueError('Private key block present')
        if re.search(rb'eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}',data):raise ValueError('Token-like value present; review manually')
    for source in destination.iterdir():safe(source.read_bytes())
    with tarfile.open(destination/'formal-raw.tar.gz','w:gz') as bundle:
        for source in sorted((root/'formal').rglob('*')):
            if source.is_symlink():raise ValueError('Symlink in raw evidence')
            if source.is_file():
                safe(source.read_bytes());bundle.add(source,arcname=str(Path('formal')/source.relative_to(root/'formal')),recursive=False)
    baseline=report['strategies']['staged'];lines=[]
    names={'staged':'分阶段','balanced_random':'均衡随机','actor_cut':'逻辑图优化','transport_aware':'传输路径优化'}
    for name,metrics in report['strategies'].items():
        tx=metrics['private_nic_tx_bytes']['mean'];elapsed=metrics['workflow_ms']['mean']
        reduction=100*(1-tx/baseline['private_nic_tx_bytes']['mean'])
        lines.append(f'| {names[name]} `{name}` | {tx/1e6:.3f} | {reduction:+.2f}% | {elapsed:.2f} |')
    count=report['primary_runs'];blocks=len(report['complete_blocks'])
    readme=f'''# 历史九角色扩大重复：{root.name}

本目录独立归档三节点旧租约的九角色实验，与六节点 E1、kind 及 campaign-v3 数据分开。离线重新核验全部原始 SQL 行、报告、时间线、物理落点、计数器与清理记录。

- {blocks} 个完整区组，{count} 轮正式运行，每种策略 {blocks} 次，{count*3} 项题目检查通过。
- 正式运行全部 scripted，模型 API 调用为 0；4 轮 smoke 不进入主统计。
- 原计划最多 48 轮；在完整区组边界达到时间预算后停止，不是运行故障；没有孤立正式轮。
- 旧终态快照记录原地址/默认路由不变、私网 mq、AX Task/Gateway/锁/临时标签和凭据无残留、worker 副本恢复 1+1。它只证明旧租约的当时状态。

| 策略 | 实测私网 TX 均值（MB） | 相对分阶段减少 | 业务时间均值（ms） |
|---|---:|---:|---:|
{chr(10).join(lines)}

这里的物理 TX 包含控制和背景流量。两种优化平均流量较低，但业务时间未下降，不能声称工作流加速。`report.json` 的区组自助区间仅为探索性描述，不外推到其他网络、硬件或工作负载。

`formal-raw.tar.gz` 保存完整正式运行目录（角色日志、原始 SQL 行、报告、物理落点、barrier 与计数器），不包含 SSH 配置、密钥或其他租约数据。根目录 journal、冻结计划与输入哈希、最终快照单独保存；所有文件由 manifest 校验。

原采样记录的基础 Git 版本为 `7f6dc457146bfcb4c0d56a18bec27c38db84595b`，部分扩大重复控制器当时尚未提交。原始源码哈希保存在 preregistration/prepared 中；本目录不把当前六节点代码冒称为当时完整源码快照。复核使用仓库中的独立报告器，不重跑实机、不改变历史统计口径。

重建复核表（仓库根目录）：

```bash
python3 cloudlab/agent-executor/nine_repeat_report.py \\
  cloudlab/results/task8-scale-20261209/{root.name} \\
  --output /tmp/nine-repeat-new-review
```
'''
    (destination/'README.md').write_text(readme)
    manifest={str(p.relative_to(destination)):hashlib.sha256(p.read_bytes()).hexdigest() for p in destination.rglob('*') if p.is_file()}
    (destination/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
    output.parent.mkdir(parents=True,exist_ok=True);destination.rename(output)
    print(json.dumps({'archive':str(output),'formal_runs':count,'complete_blocks':blocks,'api_calls':0,'raw_compressed_bytes':(output/'formal-raw.tar.gz').stat().st_size}))


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('root',type=Path);p.add_argument('--output',type=Path,required=True);a=p.parse_args();archive(a.root,a.output)
