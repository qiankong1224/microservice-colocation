# 六节点 E1：新的 ACN 高延迟共置实验入口

本入口遵循新的 E1→E2→E4→E3/E5 研究路线。E1 保留用户指定的九角色和 100 份合成销售 fixture；不运行旧四角色/九角色 campaign，不追加历史结果。只能 scripted，不读取或传递 API Key。

## 使用前提

先完成本次六节点只读盘点、网络基线、Kubernetes/AX 部署与五物理 worker 验证。复制 `cloudlab/config/nodes.six.example.env` 到新的忽略目录，填真实 SSH/私网地址、严格 known_hosts、带时区租约和独立 `NETWORK_BASELINE`。不能使用旧租约配置。公网地址、管理网卡、默认路由不得修改。

旧版脚本通过 `NODE_COUNT` 显式选择三/六节点；默认三节点保持兼容。五 worker 原生模板、WorkerPool、Task 都记录独立 UID，并逐项清理；不删除其他用户资源。模板 adapter 会显式 EnsureAtespace，避免依赖历史 smoke 任务。

## 阶段命令

在仓库根目录运行，`NEW_E1_DIR` 必须是全新且 basename 匹配 `e1-...` 的结果目录，`CURRENT_CONFIG` 是当前有效租约配置。环境变量不包含 Key。

```bash
python3 cloudlab/agent-executor/e1_campaign.py prepare --config "$CURRENT_CONFIG" --output "$NEW_E1_DIR"
python3 cloudlab/agent-executor/e1_campaign.py profile --config "$CURRENT_CONFIG" --output "$NEW_E1_DIR"
python3 cloudlab/agent-executor/e1_campaign.py path --config "$CURRENT_CONFIG" --output "$NEW_E1_DIR"
python3 cloudlab/agent-executor/e1_campaign.py calibrate --config "$CURRENT_CONFIG" --output "$NEW_E1_DIR"
```

检查真实物理位置、服务 Endpoint、worker 网络命名空间连接，以及 0/50ms 主机/Pod/AX HTTP 数据后，创建 `topology.json`。只能在证据齐备时设 `path_verified=true`。五 worker 基准容量固定 1+2+2+2+2，站点 A=node1–3，B=node4–5。node0 不注入延迟。

```bash
python3 cloudlab/agent-executor/e1_campaign.py freeze --config "$CURRENT_CONFIG" --output "$NEW_E1_DIR"
python3 cloudlab/agent-executor/e1_campaign.py validate --config "$CURRENT_CONFIG" --output "$NEW_E1_DIR"
python3 cloudlab/agent-executor/e1_campaign.py run --config "$CURRENT_CONFIG" --output "$NEW_E1_DIR"
python3 cloudlab/agent-executor/e1_analyze.py "$NEW_E1_DIR" --output "$NEW_E1_DIR/analysis" --plots
```

freeze 保存 22680 个候选的两档评分、四个选中布局、离线 transport_aware、源码哈希、输入哈希及 24 轮顺序。network_aware 只在 50ms 选一次，0/50ms 保持同布局。源码或冻结文件改变后拒绝继续；旧 journal 不自动续跑。validate 先做 pre-GO 中止清理，再做四布局 0ms smoke 与 network_aware 的 50ms smoke；成功才放行正式批次。

## 路径与预测口径

这是带阻塞 send ACK、长轮询排队、三分支并行和 Report/Quality 汇合的离散事件预测。它区分到 relay 的消息可用时间与发送端 ACK 返回，不把所有 RPC 串行相加。首个 peer poll 在 GO 前已建立；后续 poll 显式计入请求成本。

业务 envelope 的路径分数只包含 actor→egress→relay→egress→actor，不冒充全部 wire bytes。实际 Linux 私网 TX/RX 包含控制、存储、认证、协议与背景流量。请求成本可用正式采样前的同 Task 0/50ms HTTP 诊断标定，按站点取预定中位数，统一纳入同步控制依赖；不使用正式业务完成时间拟合参数。所有请求的非传播成本目前放在请求到达 relay 前，是近似而非逐 RPC 因果证明。链路速率为 sysfs 标称值，序列化估计是理想下界，尚未测量有效吞吐或链路竞争。

新集群的首次诊断发现：egress=node2、relay=node1、Substrate API=node5、基础设施 PostgreSQL=node1。CONNECT 会同步 GetActor，API 又访问元数据库。因此 A 站点 Agent 的 HTTP 请求也可能经过跨域控制依赖；不能仅看逻辑 Agent 的两个端点。该元数据库与 E4 的业务 PostgreSQL 不同。

## 网络与统计

只有配置明确授权后才启用 tc；0/50ms 都用相同 prio/netem 队列。只匹配对侧 worker /32 和 PodCIDR；同站点、node0、互联网和公网 SSH 不匹配。每次修改前核实私网 IP 与默认路由设备不同，设置带 owner token 的 15 分钟远端回滚；恢复后才开始下一轮。完整退出还需执行终态快照和删除本次自有探针 namespace。

主机和 Pod RTT 使用固定一次预热、五次采样的均值；每源 Pod 串行探测目的节点，探针 CPU 限额为 1，避免限流导致的伪 RTT。AX HTTP 每 worker 先两次预热、五次计时，保留原始样本。业务性能仍使用原始单次 workflow 耗时，不能用这些校准中位数替代正式业务指标。

正式设计为 3 个区组，每区组四布局×两条件。仅完整区组进入主统计，失败及残缺轮次保留。每格 n=3 是先导实验，不作普遍规律或显著性声明。三题在 Quality 后一起交付；各报告生成时间仅作中间里程碑。启动、业务阶段、清理、完整控制生命周期分别输出；生命周期包含屏障与采集开销，不称为纯业务时间。
