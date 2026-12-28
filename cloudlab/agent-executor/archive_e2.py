"""Publish ended E2 evidence after hash, cleanup and secret checks."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import tarfile


def archive(root,output,kind):
    result=json.loads((root/'raw/results/results.json').read_text())
    if result['status']!='completed' or result['paid_model_calls']!=0:raise ValueError('Completed no-model result required')
    prepared=json.loads((root/'prepared.json').read_text())
    for name,digest in prepared['source_sha256'].items():
        if hashlib.sha256((root/'raw/code'/name).read_bytes()).hexdigest()!=digest:raise ValueError('Runtime source drift')
    for path in (root/'raw/results').glob('coloc-*/session.json'):
        session=json.loads(path.read_text())
        if session['status']!='finished' or session['owned_tasks'] or session.get('owned_workspaces') or session.get('cleanup_errors'):raise ValueError('Incomplete cleanup')
    if kind=='core':
        checks=json.loads((root/'analysis/checks.json').read_text())
        if checks['samples']!=40 or checks['status']!='verified':raise ValueError('Full independently verified 40-sample core required')
    elif kind=='snapshot':
        if len(result['samples'])!=10 or any(s['capability_validation']['clean_clone_verified'] is not True for s in result['setup']):raise ValueError('Trusted clones not verified')
    elif kind=='crossmodal':
        if result['mock']['correct'] is not True or result['mock']['pillow']!='12.0.0' or result['next_request_residue_check']['all_declared_checks_clean'] is not True:raise ValueError('Mock verification failed')
    else:raise ValueError('Unknown E2 archive kind')
    keyfile=Path(__file__).resolve().parents[1]/'.state/task7-api-key'
    configured=keyfile.read_bytes().strip() if keyfile.is_file() else b''
    def scan(data):
        if configured and configured in data:raise ValueError('Configured key present; refusing publication')
        if re.search(rb'-----BEGIN (?:OPENSSH |RSA |EC )?PRIVATE KEY-----',data):raise ValueError('Private key present')
        if re.search(rb'eyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}',data):raise ValueError('JWT-like token present')
    for path in (root/'raw').rglob('*'):
        if path.is_file():scan(path.read_bytes())
    output.mkdir(parents=True,exist_ok=False)
    for name in ('prepared.json','plan.json','controller.json','analysis','figures'):
        src=root/name
        if src.is_dir():shutil.copytree(src,output/name)
        elif src.is_file():shutil.copy2(src,output/name)
    shutil.copy2(root/'remote-evidence.tar.gz',output/'raw-runtime-and-results.tar.gz')
    # A readable copy complements the compressed complete runtime archive.
    shutil.copy2(root/'raw/results/results.json',output/'results.json')
    common='所有结果均来自六节点 CloudLab 的独立 E2 批次；Task 固定 node2、500m/512Mi、UID1000。0 次模型调用。\n\n'
    if kind=='core':
        body='''# E2 核心生命周期实验：40/40 校验通过

Light、Data 各四种方式，每种 5 次。采用固定顺序，只作描述性微基准。
图 `figures/lifecycle.png` 计入按五次分摊的共享启动和结束成本；`figures/requests.png` 分列请求阶段。
逐次数据、完整分项、独立检查与兼容性拒绝结果在 `analysis/`。

| 环境 | Fresh-cached | Warm-session | Suspend-resume | Clean-reuse |
|---|---:|---:|---:|---:|
| Light，秒/请求（含共享分摊） | 3.473 | 0.705 | 3.439 | 3.009 |
| Data，秒/请求（含共享分摊） | 72.557 | 14.776 | 25.511 | 17.891 |

此表必须以 CSV 精度为准。Data 的 Fresh 每次从 node0 的固定离线 wheel 传入并安装依赖；
Python 基础镜像已缓存，但未构造完整 Data 预装镜像。不能把全部初始化差距解释成 Task 创建差距。

暂停恢复保留工作目录、用户包、缓存、模拟凭据、数据库文件和日志；Python 状态、后台进程、连接不延续。
受控清理的十类标记均通过检查；清理后重启 Python，并实际改写 mode0600 的模拟请求凭据。
这不构成任意代码、跨租户、AX/mTLS 身份或网络策略重新绑定的安全证明。
未证明依赖层不可写/完整性时，兼容性门禁拒绝自动复用，保留 Fresh 默认决策。

早期两轮 Light 功能验证因恢复后的 UID/文件权限差异失败，均已清理；修复后 Light/Data 单次四方案各通过。
这些工程诊断不进入本目录 40 次统计。完整正式源文件和原始结果见压缩包，原始轮次未覆盖。
'''
        # Never let hand-written table rounding silently diverge from verified CSV.
        import csv
        with (root/'analysis/summary.csv').open() as f:summary=list(csv.DictReader(f))
        expected={'Light':[3.473,.705,3.439,3.009],'Data':[72.557,14.776,25.511,17.891]}
        methods=['Fresh-cached','Warm-session','Suspend-resume','Clean-reuse']
        for env,values in expected.items():
            for method,value in zip(methods,values):
                measured=next(float(r['lifecycle_with_shared_allocation_ms'])/1000 for r in summary if r['environment']==env and r['method']==method)
                if round(measured,3)!=value:raise ValueError('README/CSV mismatch')
    elif kind=='snapshot':
        body='''# E2 可选可信 Workspace 克隆

先验证 Task A 污染并删除后，Task B 从原可信基线创建仍无前一 Task 的十类标记，且两者 Task UID 不同。
同时验证 setup Gateway 不被 Task 继承：无显式 grant 被拒绝，有显式 grant 可访问相同私有制品服务。
能力验证通过后，Light、Data 分别进行五次 Snapshot-restore 采样，共十次。

这是从可信预热 Workspace tag 创建独立新 Task；不是任意脏 Task 跨任务克隆，也不是内存回滚或 REWIND。
所有 prewarm 成本在原始记录中，存储端快照对象大小未暴露，不能用逻辑文件大小替代。
'''
    else:
        body='''# E2 CPU 文本/视觉 Mock 接口兼容性

固定 Pillow12.0.0；同一个 CPU 沙箱和 Python HTTP 程序依次处理文本 JSON 与合成64×64图片 multipart。
验证图片预处理、上传、解析、结果均值及 SHA256；改换模拟请求 subject，清理前后检查十类受控残留。
不调用真实文本/视觉模型，不测模型质量，不加载 GPU 权重，不推广为 GPU 显存或推理引擎复用结论。
'''
    (output/'README.md').write_text(body+'\n'+common)
    for path in output.rglob('*'):
        if path.is_file() and path.suffix!='.gz':scan(path.read_bytes())
    manifest={str(p.relative_to(output)):hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(output.rglob('*')) if p.is_file()}
    (output/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
    return {'kind':kind,'files':len(manifest),'output':str(output)}


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('root',type=Path);p.add_argument('--output',type=Path,required=True);p.add_argument('--kind',choices=('core','snapshot','crossmodal'),required=True);a=p.parse_args()
    print(json.dumps(archive(a.root,a.output,a.kind)))
