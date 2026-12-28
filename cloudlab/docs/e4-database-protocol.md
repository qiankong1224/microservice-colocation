# E4：工具沙箱与独立业务数据库的位置短测

这是六节点新研究路线的功能/性能先导验收，固定逻辑选取 SQL，不调用模型 API。
先完成 E2 采样、可信基线和 CPU 跨模态兼容性检查，再开展本批次。

## 部署与权限

- SQL Agent 固定 node4，独立 PostgreSQL 固定 node1；不更改 AX/Substrate 的数据库实例。
- 业务 PostgreSQL 使用当前已安装官方 PostgreSQL17 Alpine 镜像的实际 digest，独立 Namespace、Pod、存储及5433端口。
- Service 仅为 ClusterIP，无 NodePort、LoadBalancer、hostNetwork 或公网监听。
- NetworkPolicy 仅允许 ate-system 内真正的 atenet-egress Pod 进入数据库；先以未授权 Pod 测试 TCP 拒绝。
- 工具用专用非超级用户 `e4_ro`，仅 CONNECT、sales Schema USAGE 和三张业务表 SELECT；撤销公共 TEMP、公共 Schema 创建权限。
- 连接与权限校验包括拒绝 INSERT、临时表、公有表创建及验证两秒语句超时。
- 应用只接受 `aggregate`、`row_analysis` 两个固定查询 ID，不能传入任意 SQL、Python、URL 或模型参数。
- 私有 CA + TLS `verify-full`，libpq17 `sslnegotiation=direct`，Gateway 限定数据库主机名和5433端口。
  PostgreSQL17 的直接 TLS 与 SNI 可通过不终止 TLS 的代理，见 [官方 libpq 参数](https://www.postgresql.org/docs/17/libpq-connect.html#LIBPQ-CONNECT-SSLNEGOTIATION)。
- 私钥和密码仅保存在受限主机目录及 Kubernetes Secret；Task 仅获得所需只读账号，文件 UID1000/mode0600，使用 SSH stdin 传输。
  间接访问方案的 SQL Agent 没有数据库凭据，只有 relay 访问权限；工具另有精确数据库 Gateway。
- Task 销毁前先移除凭据，再 Suspend/Delete，防止凭据进入新的 Task 快照。
- DB Namespace 与本批证书目录清理失败时保留实验锁，禁止静默进入下一批。

## 固定矩阵

四种方案：Direct；Tool-near-agent（node4 独立沙箱）；Tool-near-db（node1）；Tool-remote（node3）。
后面三种均有独立 Task/actor UID，核验 AX 实际 workerIP → Worker Pod → nodeName 的证据链。
资源不超过 E1 验证过的容量：node1≤1、node3≤1、node4≤2；每 Actor500m/512Mi。

两种实际负载：

1. 服务端 GROUP BY/SUM/COUNT，返回四个区域的小结果。
2. 返回原销售数据500份扩展后的10000条已完成订单明细，用 NumPy/Pandas 计算区域营收、均值、中位数、P95及高价值明细数量。
   原始行来自真实关联查询，无无意义填充，所有方案返回同一最终业务结果。

每种方案依次测试额外跨站点 RTT0、50ms；每档依次执行上述两种负载。共16个单次组合。
仅作描述性先导验收，完整重复实验须另行冻结方案，不能凭单次结果宣称显著性。

SQL 模式由独立整数参考算法校验。预期：10000条已完成明细，总营收189887500分，明细营收中位数4150分，P95为54800分。

## 路径、计时及边界

Agent/Tool 通过私有 relay 通信，实际路径仍经过 AX atenet-egress；不能将逻辑共置直接解释成绕过代理。
即使工具与 DB 位于同一物理节点，数据库连接仍受透明 TLS 代理路径影响。

每种布局先准备好依赖与进程，再执行受限私网 netem0/50ms；每个条件校验五 Worker 的主机/Pod RTT。
每组两种负载结束立即恢复 qdisc，再进入下一条件。每次设置15分钟远端恢复定时器。
只匹配对侧站点的 Worker/Pod 私网地址，公网 IP、eno1、默认路由始终不修改。

指标包括 Agent 进程内端到端耗时、发送确认与响应等待、连接/TLS 校验、SQL执行与网络接收的合并耗时、
fetch 数据物化、工具分析、数据缩减、启动准备、独立数据库的 Kubelet CPU/内存快照以及五台私网 NIC 计数。
libpq 缓冲模式下 execute 含查询和传输，不伪造不可观测的精确拆分。
原始/最终 JSON 大小是应用表示大小，不称作 PostgreSQL 线缆字节；另列尺寸统计的额外开销。
NIC 计数含背景和控制通信，保存背景窗口但不直接相减当作纯 SQL 流量。

```bash
python3 cloudlab/agent-executor/e4_campaign.py \
  --config cloudlab/.state/six-node-332418/nodes.env \
  --outdir cloudlab/results/e4-UNIQUE \
  --artifact-prepared cloudlab/results/e2-six-332418-smoke-20261228/prepared.json
```

输出目录必须全新；源文件哈希、条件顺序、错误和清理证据全部保留，不覆盖历史实验。
