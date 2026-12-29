"""Publish one verified complete E4 pilot with all raw windows and source pins."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import re
import shutil
import tarfile


def archive(root,output,figures=None):
    checks=json.loads((root/'analysis/checks.json').read_text())
    if checks['status']!='verified' or checks['cells']!=16 or checks['n_per_cell']!=1:raise ValueError('Verified full pilot required')
    result=json.loads((root/'raw/results/results.json').read_text())
    if result['status']!='completed' or result['database_private_files_removed'] is not True:raise ValueError('Ended, cleaned database required')
    infra=json.loads((root/'infrastructure-check.json').read_text())
    if infra['same_infrastructure'] is not True:raise ValueError('Infrastructure drift must be reported before publication')
    keyfile=Path(__file__).resolve().parents[1]/'.state/task7-api-key';configured=keyfile.read_bytes().strip() if keyfile.is_file() else b''
    def scan(data):
        if configured and configured in data:raise ValueError('Configured API Key in evidence')
        if re.search(rb'-----BEGIN (?:OPENSSH |RSA |EC )?PRIVATE KEY-----',data):raise ValueError('Private key in evidence')
        if re.search(rb'eyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}',data):raise ValueError('JWT-like token in evidence')
    for path in (root/'raw').rglob('*'):
        if path.is_file():scan(path.read_bytes())
    output.mkdir(parents=True,exist_ok=False)
    for name in ('analysis','prepared.json','supervisor.json','infrastructure-before.json','infrastructure-after.json','infrastructure-check.json'):
        source=root/name
        if source.is_dir():shutil.copytree(source,output/name)
        else:shutil.copy2(source,output/name)
    shutil.copytree(figures or root/'figures',output/'figures')
    for name in ('final-state-after-p1.json','deployment-probe-cleanup.json','reproduction-check.json'):
        if (root/name).is_file():shutil.copy2(root/name,output/name)
    shutil.copy2(root/'remote-evidence.tar.gz',output/'raw-runtime-and-results.tar.gz')
    shutil.copy2(root/'raw/results/results.json',output/'results.json')
    with tarfile.open(output/'raw-controller-measurements.tar.gz','w:gz') as t:
        for name in ('prepared.json','supervisor.json','rtt-baseline.json','private-targets.json','infrastructure-before.json','infrastructure-after.json','infrastructure-check.json'):
            scan((root/name).read_bytes());t.add(root/name,arcname=name)
        for path in sorted(root.iterdir()):
            if path.name.endswith('-measurement.json') or path.name.startswith('netem-'):
                if path.is_file():scan(path.read_bytes())
                else:
                    for child in path.rglob('*'):
                        if child.is_file():scan(child.read_bytes())
                t.add(path,arcname=path.name)
    with (root/'analysis/samples.csv').open() as f:rows=list(csv.DictReader(f))
    text='''# E4 独立数据库与工具位置：16/16短测通过

固定SQL Agent在node4，独立PostgreSQL在node1。Direct无独立Tool；另三种Tool位置为node4、node1、node3。
每种方案×两类负载×额外跨域RTT0/50ms，每组合一次。所有最终业务结果与独立整数参考一致，完整SQL结果SHA256跨方案一致。
这是单次先导验收，不推断统计显著性或普遍加速，不追加到E1/E2数据中。

![就绪后业务耗时](figures/business.png)

单次实测业务耗时（秒），不含沙箱创建与依赖准备：

|方案|聚合0ms|聚合50ms|明细分析0ms|明细分析50ms|
|---|---:|---:|---:|---:|
'''
    for scheme in ('Direct','Tool-near-agent','Tool-near-db','Tool-remote'):
        values=[next(float(r['agent_end_to_end_ms'])/1000 for r in rows if r['scheme']==scheme and r['load']==load and int(r['extra_rtt_ms'])==rtt) for load in ('aggregate','row_analysis') for rtt in (0,50)]
        text+='|'+scheme+'|'+'|'.join(f'{v:.3f}' for v in values)+'|\n'
    text+='''
两种负载分别返回4行数据库端聚合、10000行实际销售关联明细；后者在工具计算分组营收、均值、中位数、P95和高价值明细计数。
原始与最终JSON大小、查询/传输合并时间、fetch物化、分析、发送确认、响应等待和五Worker实测NIC计数均保留在CSV/压缩原始记录中。
JSON大小是应用表示大小，不能称为PostgreSQL线缆字节；小结果再包装后可能更大，不裁剪真实比例。

所有方案每次新建数据库连接，计入TLS、认证与只读校验；没有测试数据库连接池。
Agent与Tool仍通过AX出口/relay通信，工具与数据库同节点也不等于绕过透明代理。实际入口仍为私网5433，未降低TLS。
启动/依赖准备在results.json的setup另列；近Agent方案使用两个独立Task/actor而非同一进程。

私网RTT主机与Pod矩阵均校验，所有组恢复mq；数据库/Task/Gateway/临时模板/证书清理完成；稳定基础设施UID与位置前后一致。
只读权限、写入/临时表/建表拒绝、SQL选择白名单与超时均实测通过。此前HOME=/root兼容性故障及恢复另见诊断目录，不纳入本批统计。
执行源码按Git blob哈希核验；数据、网络条件和单元顺序在采样前冻结。0次付费模型调用。

复算：将两个raw压缩包分别解压到新目录及其raw子目录，运行e4_analyze.py和e4_present.py。
不要覆盖原始analysis/figures；如需重算，应在全新目录解包。
'''
    (output/'README.md').write_text(text)
    for path in output.rglob('*'):
        if path.is_file() and path.suffix!='.gz':scan(path.read_bytes())
    manifest={str(p.relative_to(output)):hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(output.rglob('*')) if p.is_file()}
    (output/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n');return {'files':len(manifest),'output':str(output)}


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('root',type=Path);p.add_argument('--output',type=Path,required=True);p.add_argument('--figures',type=Path);a=p.parse_args();print(json.dumps(archive(a.root,a.output,a.figures)))
