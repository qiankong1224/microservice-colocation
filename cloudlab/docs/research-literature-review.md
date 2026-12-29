# 六节点研究的文献与能力边界

本报告区分原始论文、预印本、软件文档和实验记录。论文机制不代表当前 AX 已实现同样能力。本轮不调用付费模型。原始页面与正文在本轮核查，下面不照搬论文的加速数字作为本系统结论。

## 模型路由

| 原始来源 | 机制及成立条件 | 对本项目的用途与边界 |
|---|---|---|
| [RouteLLM，arXiv v4](https://arxiv.org/html/2406.18665v4) | 用偏好数据训练强弱模型路由，学习质量与成本取舍。此处引用其 arXiv 版本。 | 偏好胜率不是 SQL 执行准确率；需要重新采集同任务、多模型结果。 |
| [Towards Optimizing SQL Generation via LLM Routing，NeurIPS 2024 TRL workshop](https://arxiv.org/html/2411.04319v1) | 比较分数式和分类式多模型路由；训练标签依赖历史查询在各模型上的正确性，包含全模型失败情况。 | 保留执行与语义正确性两个标签；不能假设模型能力是严格全序。 |
| [EllieSQL，COLM 2025 正文](https://arxiv.org/pdf/2503.22402) | 复杂度感知路由选择不同 SQL 生成管线；比较性能相对 token 开销。 | 路由对象可为管线而非单模型；标准 SQL 特征只用于离线标注，不能泄漏到在线输入。 |
| [IRT-Router，ACL 2025 正文](https://aclanthology.org/2025.acl-long.761.pdf) | 以 IRT 显式建模模型能力与题目属性，结合语义相似度处理新问题冷启动。 | 需要可靠能力矩阵和独立划分；合成能力参数仅用于接口测试，不称为训练完成。 |
| [MasRouter，arXiv 预印本](https://arxiv.org/html/2502.11133v1) | 级联决定协作模式、角色与模型分配。 | 可启发工作流层决策；不能把其基准结果外推为沙箱位置或网络优化收益。 |

## 沙箱生命周期

| 来源 | 原文机制 | 当前应验证的边界 |
|---|---|---|
| [Pagurus，USENIX ATC 2022](https://www.usenix.org/system/files/atc22-li-zijun-help.pdf) | 借助函数间可用容器、zygote 派生、依赖与权限域安排降低冷启动。 | 依赖重组、隔离和调度机制需要运行时实现；删几个目录不等于其安全模型。 |
| [REWIND，USENIX ATC 2024](https://www.usenix.org/system/files/atc24-song.pdf) | 内核内存快照及回退、文件系统与进程状态恢复，消除请求间残留。 | 当前 AX 的状态保存不能代替可信初态恢复；本轮不修改主机内核实现 REWIND。 |
| [SOCK，USENIX ATC 2018](https://www.usenix.org/system/files/conference/atc18/atc18-oakes.pdf) | 优化容器创建路径，并用预导入依赖的 zygote 派生新隔离执行环境。 | 导入缓存、镜像缓存、新实例创建应分别计时；warm Python 进程不能称为 zygote 克隆。 |
| [Kubernetes Agent Sandbox 官方说明](https://raw.githubusercontent.com/kubernetes-sigs/agent-sandbox/main/README.md) | Sandbox/Template/Claim/WarmPool 管理；底层隔离委托给 RuntimeClass 对应运行时。 | 这是另一套编排器，不能视作 AX 已支持 WarmPool 或安全重置；不要在 E1 中替换运行时。 |

冻结 AX 源码具有 Create/Suspend/Resume/Delete Task 入口，见 `agent-executor/vendor/ax-rc/internal/server/server.go`。E2现已实测可信ROOTFS Workspace克隆、Task UID隔离及setup Gateway不继承，见[完整记录](../evidence/2026-12-28-e2-lifecycle/README.md)。这些能力不等于Python内存快照、任意脏任务安全恢复或完整权限重绑定；任意代码、用户可写依赖完整性未知或跨安全域任务仍默认新建独立环境。

## 数据位置与 ACN

[Cloudburst，PVLDB 2020](https://arxiv.org/abs/2001.04592) 使用 Anna 状态服务及执行器旁的可变缓存，并处理分布式会话一致性。它支持研究状态位置的重要性，但不是“所有工具靠近数据库都更快”的依据；E4 必须分别测量服务端聚合与真实大结果缩减负载。

[CATS Reference Model for ACN -00](https://datatracker.ietf.org/doc/html/draft-jiang-cats-reference-acn-00) 是 Internet-Draft，页面标注到期日为 2026-01-01，应作为历史技术草案引用，不能称为正式标准或已验证系统。其参考点与消息路径可用于组织本项目路径分析；50ms 是本实验指定条件，不是草案证明的普遍网络特征。

## BIRD 数据准备边界

[Mini-Dev 官方 README](https://raw.githubusercontent.com/bird-bench/mini_dev/main/README.md) 同时描述原始 500 题/11 库、后续 V2 和 2026 更新；版本不能混用。README 的 V2 总数与分项相加也不能直接作为实际数据计数，应在锁定版本下载后逐文件清点。官方推荐 Hugging Face 为规范数据来源，提供 SQLite/MySQL/PostgreSQL split 和 EX 评测入口。

准备阶段应冻结数据 revision、文件 SHA、数据库清单、题目数和难度字段覆盖率，再运行只读执行核查。README 许可证标为 CC BY-SA 4.0；数据库上游许可仍需逐项检查。E1 使用合成销售数据，与 BIRD 无关。未获得模型测试授权前，不运行仓库中调用 API 的示例脚本。

本轮已完成上述离线准备，锁定Mini-Dev1024：三方言各500题/11库，实际难度8/32/460；13题SQLite执行smoke通过，PG14.12转储仅校验未恢复。七路由接口以合成参数验证，未训练。详见[准备代码与边界](../research/README.md)。

## 首选研究问题

优先研究“在固定代理和并行依赖下，为什么最小逻辑割边布局不一定最小化跨域完成时间”。E1 应将字节、同步发送确认、长轮询和分支汇合分开建模，再用两种网络条件下的同一布局检验。生命周期与数据位置实验完成后，才将可测成本组合成联合优化器；当前不需要复杂强化学习。
