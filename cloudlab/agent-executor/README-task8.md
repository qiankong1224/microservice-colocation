# Task 8：原生节点放置与成对通信实验

本目录在固定 AX v0.4.0-rc.1 / Substrate v1.0.0 上增加四角色放置规划和物理节点验证。复用 Task7 的三道合成销售数据题，SQL只读、分析工具和报告事实校验保持不变。历史 kind、Online Boutique pilot、Task7功能验收均不合并进本轮性能样本。

## 原生能力和实验适配

| 范围 | 实现与限制 |
|---|---|
| Kubernetes | WorkerPool 的 Pod 模板固定到带 `cloudlab-node` 标签的物理节点；一个 worker 同时承载一个本轮角色 |
| Substrate | ActorTemplate 的 `worker_selector.match_labels` 匹配 **WorkerPool metadata.labels**；不是 Pod labels。每池临时加 `cloudlab-colocation-node`，测后恢复原值 |
| AX | Task 的 `profile.ate_template` 引用两份本轮独占模板。模板沿用官方 runner、workspace、信任卷、readyz 和 rootfs snapshot 合约 |
| 资源与共置 | 四角色各独立沙箱，500m CPU / 512MiB 限额；每物理 worker 节点两个角色槽位。SQL数据库在SQL角色沙箱内，分析工具在分析角色内；跨沙箱工具服务不在本轮范围 |
| 自研部分 | 通信剖析、六个可行2+2方案的精确枚举、模板适配、逐轮物理映射验证、测量和成对分析。未修改 upstream 调度器 |
| 尚未验证 | 同一运行中任务的跨节点迁移、生产容量预测、公开Text-to-SQL泛化、多租户调度性能、更多节点及默认调度/全共置四方案的完整比较 |

`placement-helper` 使用固定版本官方 Go SDK；模块名位于 `github.com/google/ax/` 下以合法引用其 internal adapter，未改写或复制 upstream 实现。调用使用短期 Job、既有 ax-server SA、600秒投影 token，未提取凭据到本地。

## 放置目标与边界

固定基线预先指定为 coordinator+analysis 在node1、sql+report在node2，是可复现的轮转基线，**不是 AX 默认调度结果**。优化器与基线均使用2+2角色槽位；槽位是实验预算，不代表整台机器的硬件容量。

图的边权是三个题目中实际发送的UTF-8消息 envelope 字节数，包含请求和回复。真实模型另记录请求/响应HTTP body字节数，完全不包含认证头。规划只用独立剖析轮，正式采样前冻结方案。

AX通过共享egress和relay转发，两个角色在同一节点不一定没有私网流量。本轮egress及relay固定node1，router固定node2；每条消息的应用量估计为：

`envelope_bytes × (发送角色不在egress节点 + 接收角色不在egress节点 + 2×relay不在egress节点)`

再加不在egress节点的角色所发送/接收的模型API body字节。枚举六个可行方案，最小化上述应用量，以跨角色消息字节数等作确定性平局判定。

此分数排除了外层JSON编码、HTTP/SSH/TLS协议、控制流量、后台流量及LLM响应变化；它是规划代价，**不是网卡实测值，也不是时延预测模型**。网卡实测另行保留并比较。

在本轮星形角色依赖和2+2预算下，固定基线与选中方案的跨角色消息次数都为12次/三题流程。优化改变的是哪些消息跨节点以及字节量，不是减少消息次数；不能直接套用历史微服务的“RPC次数×额外RTT”去宣称本轮会加速。

## 实验和采样

- 固定逻辑（显式 `scripted`）分别测试原始消息和每题SQL回复附加128KiB上下文；每条件最多8对。上下文为固定种子ASCII，接收方核对字节数与SHA256，不进入后续分析/报告，不改变标准答案。
- 真实Wokey模型只用原始消息，最多3对；加独立剖析轮，全阶段最多90次API请求。绝不在真实请求失败后回退到scripted，合成上下文也不发给模型。
- 每轮三题，统计单位为一对完整运行；每条件AB/BA平衡，固定seed1208，采样前保存顺序。三题不是三个独立重复。
- SQL/分析/报告均READY之后开始采样，直到协调流程和peer进程结束，再采样一次；模板/任务创建、输入上传、剖析、清理、快照均在窗口外。窗口仍包含协调端AX SSH启动和控制流量。
- 本机通过三个已认证的持久SSH连接读计数；没有监听端口的新计数服务。主通信指标为node1+node2私网NIC `tx_bytes` 增量之和。RX另存，不将TX+RX相加重复计数；5秒空窗速率单列，不从结果中扣除。
- 该网卡指标包括worker到控制面等流量，不代表纯Agent消息。窗口时长不同也会改变后台流量累计；尤其真实模型的等待时间可变，网卡差异不能全部归因于放置。表中并列保留窗口时长与空窗速率。
- `/proc/stat` 的节点整体CPU忙碌比例与 `/proc/meminfo` 内存快照作诊断，包含其他基础服务；不冒充角色级资源归因。
- 不做netem，不修改公网地址、默认路由、原有网卡配置。逐对核验原网络快照、私网mq与磁盘余量，租约余量不足1小时停止。
- 每轮验证独立golden、Task→workerIP→Ready Pod→物理节点链路、前后映射稳定、代理Pod身份不变、模板/标签/副本/密钥清理；失败立即停止，保留日志，不按延迟或收益剔除样本。

## 重现入口

先沿用 [Task7说明](README-task7.md) 配置已有空闲、独占的三节点集群、SSH和0600模型Key文件。真实SSH配置、Key及网络原始快照位于忽略的 `.state`，不得提交；新机器使用自己的当前实验配置，不能照抄已到期主机。

```bash
# Go需满足go.mod版本；依赖固定且go.sum受校验
go -C cloudlab/agent-executor/placement-helper test -mod=readonly ./...
CGO_ENABLED=0 go -C cloudlab/agent-executor/placement-helper build -mod=readonly -o /tmp/colocation-placement-helper .
python3 -m unittest discover -s cloudlab/tests -q

# 准备无密钥代码和辅助程序；显式配置当前实验
python3 cloudlab/agent-executor/task8_measure.py prepare \
  --config cloudlab/.state/nodes.env --binary /tmp/colocation-placement-helper

# 一次独立剖析/功能运行（plan需先从已通过的同口径Task7结果生成）
python3 cloudlab/agent-executor/task8_plan.py PATH/task7-result.json --output PATH/plan.json
python3 cloudlab/agent-executor/task8_measure.py run \
  --config cloudlab/.state/nodes.env --plan PATH/plan.json \
  --variant baseline --context-bytes 0 --mode scripted --outdir PATH/pilots

# batch只接受已保存的计划/顺序，拒绝覆盖旧journal；详见正式证据schedule.json
python3 cloudlab/agent-executor/task8_batch.py \
  --config cloudlab/.state/nodes.env --schedule PATH/schedule.json \
  --outdir PATH/formal --key-file cloudlab/.state/task7-api-key \
  --network-baseline PATH/network-before.json --profile PATH/llm-profile/task7-result.json

# 不调用模型的一条命令，重算全部统计与图片；需要matplotlib和中文字体
MPLCONFIGDIR=/tmp/colocation-mpl analysis/.venv/bin/python \
  cloudlab/agent-executor/task8_analyze.py PATH/formal --output PATH/analysis --plots
```

三类正式条件各有自己的剖析轮和冻结plan。`task8_batch.make_schedule()` 接受条件→plan路径及SHA256映射，生成固定顺序；启动前须将剖析、计划、schedule、源码哈希单独归档。重复执行应新建结果目录、重新登记预算；不重用旧journal偷偷补样。

清理由Session仅针对本轮UUID资源执行；发现其他任务或并发标签/副本改变会拒绝接管，并保留恢复记录。不要清空namespace、删除别人的Task或重置worker来解除锁。

批量运行曾在计时前遇到一次明确的 `no worker has room for the actor`，当时Pod Ready，清理成功、注册表无残留分配。启动逻辑现在仅对这一错误等待最多30秒；等待仍在测量窗口外，权限/未知错误立即失败，不重试模型或工具。首次中断批次封存；修复后用新目录重跑完整固定顺序，不把不同启动版本的样本混成主结果。调度器内部错误的进一步根因仍需专门排查，不能仅据Pod Ready判定。
