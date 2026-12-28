# E2：沙箱生命周期与兼容性实验

本实验接续六节点 E1，所有性能请求使用受控固定逻辑，不调用模型 API。
E1 的冻结代码、24 轮数据及负结果保持原样。

## 采样前固定的条件

- 同一 node2 物理 Worker、单 Task 并发；其余 WorkerPool 临时缩至零，结束恢复原副本。
- 资源上限：Task 500m CPU、512Mi；工具进程固定 UID/GID 1000。
- Python 基础镜像使用 `ax_runtime.IMAGE` 的固定 OCI digest。先做不计入采样的缓存预热。
- Light 使用标准库与只读 SQLite；Data 使用 NumPy 2.3.5、Pandas 2.3.3、psycopg/psycopg-binary 3.2.13。
- Data 的九个依赖 wheel 在 node0 缓存并校验哈希；Fresh 每次显式传入并安装，单独记录初始化成本。
  这不是“完整 Data 镜像已缓存”的测量，不能把安装收益全部解释成 Task 创建收益。
- Light、Data 各四种方式，每方式五次，共 40 次。顺序预先固定，作描述性微基准，不推断统计显著性。
- Fresh-cached 每次新 Task；Warm-session 保留同一 Python 进程；Suspend-resume 保留同一逻辑 Task 并重启工具；
  Clean-reuse 清理十类受控标记、关闭旧 Python、启动新进程并改写模拟请求凭据。
- 固定 SQLite 2000 行数据，按独立整数公式校验四组总额、总体均值及只读写入拒绝。
- 单独记录创建、恢复、依赖导入、工具执行、清理、验证、模拟身份改写、暂停和删除。
- 就绪请求成本与分摊共享启动/结束成本分别报告；不将诊断标记构造混入业务成本。
- `/workspace` 的 `du -sb` 是逻辑文件大小，不能当作存储端压缩快照对象大小。

## 已定位的兼容性事实

冻结 AX 版本使用 ROOTFS 快照与新的进程树。实测 `/workspace` 文件在恢复后被赋予 UID1000。
root 写入的 0600 工具源码恢复后无法直接读取，因此受控工具统一降权运行，非敏感源码设为 0644。
实际敏感配置不通过该源码上传接口，仍须专门的受限配置与销毁前移除。

十类标记包括工作目录、临时文件、Python 状态、后台进程、临时安装包、包缓存、模拟凭据、
数据库连接/事务/临时表、网络连接和任务日志。清理范围仅为本程序明确创建和持有的对象。
暂停恢复不是清理，不声称保留 Python 内存，也不声称跨租户安全复用。

`sandbox_compatibility.py` 要求镜像、Python、依赖、资源、租户、安全域和策略一致，并检查清理证据。
用户可写依赖层、任意代码、未知安全状态或跨安全域均默认 Fresh。
本环境不能把 `/workspace` 依赖目录视为不可变安全层，因此性能微基准通过也不会自动授予不可信代码复用资格。
模拟请求凭据改写不等于重新绑定 AX/mTLS 身份或替换 Task 的网络权限。

## 独立可选能力验证

Workspace 可信预热/克隆先通过 Task A 污染后删除、Task B 从原基线创建的检验，以及 setup Gateway 不继承检验；
仅通过后才采样 Snapshot-restore。它不等同于任意脏 Task 的跨任务克隆，更不等同 REWIND。

CPU 跨模态验证仅使用 Pillow 12.0.0、合成 64×64 PNG、loopback 文本/视觉 Mock API。
检查 HTTP、multipart 上传、图片预处理和结果解析；不进行真实视觉模型调用或 GPU 推理。

## 命令

```bash
python3 cloudlab/agent-executor/e2_campaign.py \
  --config cloudlab/.state/six-node-332418/nodes.env \
  --outdir cloudlab/results/e2-UNIQUE \
  --wheels cloudlab/.state/e2-local-preparation/data-wheels \
  --repetitions 5 --environments Light Data

python3 cloudlab/agent-executor/e2_collect.py \
  --config cloudlab/.state/six-node-332418/nodes.env cloudlab/results/e2-UNIQUE
python3 cloudlab/agent-executor/e2_analyze.py cloudlab/results/e2-UNIQUE
```

输出目录必须全新，禁止覆盖旧轮次或在失败记录上重新采样。租约至少预留一小时用于清理。
