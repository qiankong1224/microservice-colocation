# Task8 扩展：九个独立 Agent，126 种候选分配

用户选定九角色。此工作负载独立于[历史四角色实验](../evidence/2026-12-08-task8/README.md)，不覆盖或混合历史19对数据。历史运行代码仍以归档中的 `d7ee3b4` 和冻结哈希为准。

## 九个角色与真实数据流

协调Agent一个；SQL Agent三个，分别处理区域、产品、日期问题；分析Agent三个；报告Agent一个；质量校验Agent一个。每个角色创建单独的 AX Task、gVisor 沙箱和 worker，并从真实 Task→worker IP→Ready Pod→物理节点映射验证九个独立落点。

```mermaid
flowchart LR
 C[协调 Agent] --> SR[区域 SQL]
 C --> SP[产品 SQL]
 C --> SD[日期 SQL]
 SR --> AR[区域分析]
 SP --> AP[产品分析]
 SD --> AD[日期分析]
 AR --> R[报告 Agent]
 AP --> R
 AD --> R
 SR --> V[质量校验 Agent]
 SP --> V
 SD --> V
 R --> V
 V --> C
```

SQL→分析与SQL→校验传递真实查询行，不填充无用字符串。质量校验独立重算全部行的营收与排名，比较SQL行哈希、分析结果、报告字段和重新渲染的报告。最终标准答案另由node0基于原始fixture做独立算术计算，参考代码不上传沙箱。

每次完整工作流有14条逻辑消息。逻辑边通过固定在node1的egress/relay传输，并不表示沙箱能开放入站端口或绕过代理。三条SQL/分析分支并行，报告汇总后必须经过校验才能完成。

数据为原有合成销售fixture的确定性扩展，支持1/10/100份；100份包含1500条订单、2200条订单明细（含取消订单），三个问题实际查询1200/2000/2000行。各SQL沙箱持有自己的相同数据库副本；本阶段未研究独立数据库服务的放置。SQL保持只读、表白名单、行数上限2200、两秒执行预算；分析只执行限定聚合工具，不执行模型生成的Python。

大体量SQL行写入沙箱取证文件，在网卡测量窗口结束后才经AX SSH下载。运行中只输出行数、哈希和有界轨迹，避免大量stdout日志改变通信比较。私网NIC计数仍包含AX控制、少量轨迹和后台流量，不能当作纯应用字节。

## 放置空间与四种策略

固定node1五个槽位、node2四个槽位，可行分配是 `C(9,5)=126`。这是实验预算，非硬件容量结论。固定哪台节点放五个，保证代理位置与资源预算在策略间一致。若同时允许另一方向4+5，总数为252，本轮没有把两种预算混合。

| 策略 | 含义 |
|---|---|
| staged | 人工阶段隔离：node1放协调、三个SQL、校验；node2放三个分析和报告 |
| balanced_random | seed1208固定随机分配，维持5+4；不是AX默认调度 |
| actor_cut | 枚举126种，最小化物理节点之间的角色消息envelope字节 |
| transport_aware | 枚举126种，最小化经过固定egress/relay的估算私网应用字节 |

每个优化方案只用独立剖析轮生成，保存全部126候选分数后冻结。不同策略如选中同一布局须如实标记，不能将名称数量当作不同物理布局数量。应用代价不含封装、控制流量与后台流量，也不预测端到端时延。实际NIC TX/RX和工作流总耗时独立测量，RX不与TX相加重复计数。

## 执行与边界

- 使用现有两个物理worker节点，AX worker池在单轮内临时扩至5+4；每角色500m CPU/512MiB，结束恢复原副本、原标签并删除本轮Task、模板、网关、relay和辅助Job。
- 全过程不修改公网IP、原网卡地址、默认路由，不做netem；按原网络快照和私网mq检查。拒绝外来AX任务、并发副本/标签变更、租约不足一小时或磁盘余量不足15GiB。
- 先做scripted确定性功能验收。`scripted`没有模型请求，不可称为真实模型验收。真实模型模式复用已授权的Wokey/DeepSeek配置；每次九角色功能运行通常11次、SQL纠错后最多14次模型请求。模型只接收有界元数据/样本，完整SQL行由本地工具处理。
- 真实模型没有失败回退到scripted。密钥由控制端0600文件经SSH stdin传递，角色结束后在挂起快照前删除；不出现在命令参数、Git和日志中。
- 九角色与四角色的并行度、资源预算和流图不同，不直接用两轮耗时宣称“扩容加速”。本阶段仍是合成任务；没有完成公开Text-to-SQL泛化、多租户性能或运行中迁移评测。

```bash
# 当前实验的SSH与网络基线必须自行配置，不能复用过期主机
python3 cloudlab/agent-executor/task8_scale_control.py prepare \
  --config PATH/nodes.env --outdir PATH/nine-results
python3 cloudlab/agent-executor/task8_scale_control.py run \
  --config PATH/nodes.env --outdir PATH/nine-results --copies 1 --mode scripted

# 在100份数据独立剖析后，用task8_scale.build_plan生成冻结方案；
# 再用 --plan PATH/plan.json --strategy staged|balanced_random|actor_cut|transport_aware 比较。
```

代码入口：`task8_scale.py`（fixture/工具/枚举）、`task8_scale_agent.py`（九角色DAG）、`task8_scale_reference.py`（仅控制端参考答案）、`task8_scale_run.py`（原生任务/验收/清理）、`task8_scale_control.py`（SSH同步/计数窗口）。验证状态与实测结论以新证据目录为准，代码存在不等于已完成实机或真实模型验收。
