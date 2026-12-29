"""Archive derived offline evidence, excluding databases, questions and secrets."""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import re
import shutil
import tarfile


def publish(root,output):
    if output.exists():raise ValueError('New archive directory required')
    if json.loads((root/'bird/executor-smoke.json').read_text())['status']!='passed':raise ValueError('Successful executor checks required')
    if json.loads((root/'reproduction-check.json').read_text())['status']!='passed':raise ValueError('Reproduction checks required')
    tests=(root/'python-tests-final.log').read_text()
    if 'Ran 139 tests' not in tests or not tests.rstrip().endswith('OK'):raise ValueError('Final regression must pass')
    output.mkdir(parents=True)
    for directory in ('bird','routing','dynamic-dag'):
        target=output/directory;target.mkdir()
        for file in sorted((root/directory).iterdir()):
            if directory=='dynamic-dag' and file.name.startswith('candidates-'):
                with file.open('rb') as source,gzip.open(target/(file.name+'.gz'),'wb') as destination:shutil.copyfileobj(source,destination)
            else:shutil.copy2(file,target/file.name)
    for name in ('completion.json','cost-catalog.json','e4-future-repeat-plan.json','reproduction-check.json','go-checks.json','python-tests-final.log','reproduction.log'):
        shutil.copy2(root/name,output/name)
    code=Path(__file__).parent;hashes={}
    with tarfile.open(output/'preparation-source.tar.gz','w:gz') as archive:
        for path in sorted(code.iterdir()):
            if path.suffix in ('.py','.json','.md','.txt'):
                relative='cloudlab/research/'+path.name;hashes[relative]=hashlib.sha256(path.read_bytes()).hexdigest();archive.add(path,arcname=relative)
    (output/'source-hashes.json').write_text(json.dumps(hashes,indent=2)+'\n')
    (output/'README.md').write_text('''# P2：数据、路由和动态DAG离线准备

本目录是准备与接口验证，不是模型性能实验。付费API调用、真实模型调用、AX Task创建均为0。

- BIRD Mini-Dev1024：11库、500个问题，SQLite/MySQL/PostgreSQL各500条方言记录；14份文件按固定revision/SHA验证。
- 11份SQLite实际表名与schema一致、文件hash不变；11份PG14.12 custom转储仅校验下载，未恢复执行。
- 官方strict EX口径4组对照通过，13题GT对自身执行覆盖11库；另对官方两道修订题计数做回归。没有模型准确率。
- 每方言难度8 simple/32 moderate/460 challenging；与旧README文案不同，保留当前文件标签。
- 1500条在线特征与标准SQL特征分开，均解析成功。在线接口不接收标准SQL、答案或difficulty。
- 七种路由接口共3500次合成能力决策，能力/IRT参数、成本单位未经真实模型拟合。
- DAG支持5/7/9/11/15角色。5/7/9分别精确枚举120/1260/22680布局，启发式在合成目标达到相同最优值；不证明真实运行最优。
- 11/15仅假设更大容量下离线搜索，未物理扩容，全部execution_allowed=false。
- 14个派生文件在独立一条命令复算时逐字节一致；139项Python测试与两个Go包各3项通过。

`bird/` 保存计数、schema摘要、源文件/数据库hash、EX smoke和在线/离线特征；不包含原问题或标准SQL全文。
`routing/` 保存模拟选择、未来数据库分组划分和独立执行/语义标签格式；不是已训练模型。
`dynamic-dag/` 保存五种DAG、候选CSV压缩包和搜索结果。未来E4 48格顺序仅为冻结计划，尚未执行或接入控制器。
`cost-catalog.json` 导出E1/E2/E4的独立实测成本，不将不同工作负载均值相加冒充联合预测。

复算入口：仓库 `cloudlab/research/README.md`；完整源码和SHA随本目录保存。数据库仅保存在本机忽略目录，按OCI锁定摘要可重取，不执行镜像。
实际数据库和题目全文未发布：逐库上游许可证尚未完整审计。公开派生特征表来源为bird-bench/mini_dev与birdsql/bird_mini_dev，
锁定HF 5b256b5a9c17478f06ed6912612e9a14d17065c8，变换为计数/AST结构特征，按CC BY-SA4.0共享：
https://creativecommons.org/licenses/by-sa/4.0/ ，https://huggingface.co/datasets/birdsql/bird_mini_dev 。

准备异常：公开镜像无latest标签；确认官方逐库标签后锁定digest。一次元数据网络超时后续传已验证文件；没有跳过hash校验。
原六节点租约已结束，P2仅在本机执行，没有连接旧节点。
''')
    # Do not expose the configured key, even if unexpectedly present in a file.
    key=code.parent/'.state/task7-api-key';secret=key.read_bytes().strip() if key.is_file() else b''
    for path in output.rglob('*'):
        if not path.is_file() or path.suffix=='.gz':continue
        data=path.read_bytes()
        if secret and secret in data:raise ValueError('Configured key detected')
        if re.search(rb'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----',data):raise ValueError('Private key detected')
    manifest={str(p.relative_to(output)):hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(output.rglob('*')) if p.is_file()}
    (output/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
    return {'files':len(manifest),'output':str(output)}


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('root',type=Path);p.add_argument('--output',type=Path,required=True);a=p.parse_args();print(json.dumps(publish(a.root,a.output)))
