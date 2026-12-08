# AX on CloudLab

> 2026-12-08 更新：[Task7 Wokey真实模型四角色验收](../docs/task7-wokey-20261208.md)已完成三题功能验证，包含报告事实约束修复和最终实机证据。[Task8原生放置与测量说明](README-task8.md)：原生放置、通信规划和19对38轮验收已完成；128 KiB固定逻辑条件私网TX均值下降29.66%，尚无工作流加速证据，见[完整结果](../evidence/2026-12-08-task8/README.md)；下文有日期的状态保留为历史快照。

> 2026-12-04 更新：[PR #1 审查修复、当前入口与历史结果订正](../docs/pr1-review-20261204.md)。新增代码经离线回归，尚未实机验收；下文有日期的状态仍是当时快照。

项目身份：用户已明确确认 https://github.com/google/ax 。最初仓库无 Agent Executor 引用，现已无需继续猜测其他候选。本页初版记录Task6部署；Task7工作流及Task8放置实验的最新状态见页首链接。

依赖与架构：AX CLI → ax-server gRPC/healthz → PostgreSQL + Agent Substrate；Substrate 管理 Actor、WorkerPool、gVisor 沙箱、网络代理与快照。AX Task 是 AX API 资源，不是 Kubernetes CRD，不可直接用 kubectl apply Task。AX 并不自行把普通 Pod 多开副本当作 Agent 集群。

版本：官方稳定 latest v0.3.1 无二进制资产；v0.4.0-rc.1 提供 CLI、server/runner image digest、checksum。本目录选择这个固定 RC，与其 go.mod/内置清单匹配的 Substrate v1.0.0，避免 main 与旧镜像混用。官方 `ax install` 针对已有 Substrate，本适配器补齐 CloudLab 的前置条件。

```bash
python3 -u cloudlab/agent-executor/deploy.py tools
python3 -u cloudlab/agent-executor/deploy.py policy
python3 -u cloudlab/agent-executor/deploy.py storage
python3 -u cloudlab/agent-executor/deploy.py deploy
python3 -u cloudlab/agent-executor/deploy.py verify
# 或上述全部：
cloudlab/agent-executor/deploy-agent.sh
```

- tools：官方 SHA256 验证 CLI 与 Go 1.27.4，使用独立路径 `/var/lib/cloudlab-colocation/agent-executor`；外部 Go module 调用固定版本官方 reference Bootstrap，无需修改 upstream checkout、生成代码或安装 Docker/另建 kind。三个 Go 单测检查凭据替换、去除 kind registry 、物理节点约束及空YAML文档过滤。
- policy：Flannel 不执行 NetworkPolicy，所以安装 kube-router policy-only。禁用 router/service proxy，彻底移除 CNI 安装器/配置挂载。必须通过专用跨节点允许→拒绝测试，未通过时拒绝 AX 部署。
- storage：node1 三个新目录，local PV 预绑定 Substrate PostgreSQL、RustFS、AX PostgreSQL PVC。Retain 保留数据，不自动清理；实验到期会丢失本地磁盘，不是 HA。没有格式化、改网卡或改路由操作。对象存储随机密钥只生成一次，保存在 API Secret；适配器把官方 local profile 的固定测试凭据改为 Secret 引用。
- deploy：官方 Bootstrap 顺序处理证书、数据库初始化、Substrate，再由官方 CLI `ax install` 部署 AX。默认 ax-workers 固定 node1，再建相同配置的 cloudlab-node2 WorkerPool 固定 node2。每个物理节点一个 worker，资源按官方示例 250m/1Gi requests、1CPU/1Gi limits。control-plane taint 保留；控制服务/数据库在 worker 上运行。
- verify：健康状态、两个物理 worker、两个并发、无模型调用的 Task、任务描述/SSH执行/挂起、日志与资源快照。通过ax-server的task successfully resumed事件中的workerIP与真实PodIP/Node映射证明物理落点；两个任务分别执行不等同于同一任务跨节点迁移，后者仍需单独验证。

可调配置：SSH/节点 IP、AX_WORKER_NODES（默认node1 node2）、AX_WORKERS_PER_NODE（默认1，可设1–4）来自统一 nodes.env；版本和 digest 固定在 versions.json。增加节点或副本前先审查实际资源并修改这些清单，不依赖隐式默认调度。所有日志输出在唯一 `cloudlab/results/ax-*` 目录；失败不标 SUCCESS。

2026-11-28 恢复时，三台对发布页所列 `ax-task-runner` 的匿名 token 请求均返回403，但 `ax-server` 可正常获取。运行时验证可显式配置 `AX_VERIFY_TASK_IMAGE` 为带 SHA256 digest 的基础镜像；脚本必须先确认实际 ax-server 的 `AX_RUNNER_VOLUME_IMAGE` 与本版本固定值一致，才允许覆盖验证任务的镜像。本次使用集群已经拉取并验证的 BusyBox 1.37.0 digest，仍执行官方 v0.4.0-rc.1 的原版静态 runner，两个物理 worker 的执行与挂起均已通过。该配置仅作用于 `verify`，不改变 AX 服务的默认任务镜像，也不修复原镜像的403；BusyBox 不包含 Python/git 等实际 Agent 依赖，后续任务应显式选择包含所需依赖的镜像。所选镜像与默认镜像分别记录在验证目录的 `task-image.json`。

官方机制见固定版本的 [MountRunnerVolume](https://github.com/google/ax/blob/v0.4.0-rc.1/internal/substrate/client.go)：将同版本 runner 以只读 image volume 挂到任务容器，因此基础镜像本身无需 AX 二进制。没有修改 vendor 或服务端版本，也没有使用私有 registry 凭据。

官方依据（检索日期2026-11-24）：

- [AX 固定发布与镜像](https://github.com/google/ax/releases/tag/v0.4.0-rc.1)
- [固定版本安装指南](https://github.com/google/ax/blob/v0.4.0-rc.1/docs/installation.md)
- [官方 reference Bootstrap](https://github.com/google/ax/blob/v0.4.0-rc.1/internal/install/substrate/bootstrap.go)
- [AX 架构](https://github.com/google/ax/blob/v0.4.0-rc.1/DESIGN.md)
- [Substrate WorkerPool API](https://github.com/agent-substrate/substrate/blob/v1.0.0/docs/reference/api-guide.md)
- [kube-router v2.12.0](https://github.com/cloudnativelabs/kube-router/releases/tag/v2.12.0)
