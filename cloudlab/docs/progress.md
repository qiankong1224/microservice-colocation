# 实验进度（最新：2026-12-29）

> **第二轮全部完成（qiankong-332470）**：[11项完整报告](six-node-round2-report-20261229.md)；[原始数据/冻结源码/图表](../evidence/2026-12-29-round2-control-db/README.md)。E1-C 48/48轮、144项题目检查；E4同租约验收16格及独立正式48/48格、三完整区组，全部正确、本轮0模型调用。50ms下API同站点的业务均值低约62%–68%；E4没有支持工具–数据库同机必然加速，明细Direct/near-db/remote均值约1.520/1.540/1.394s，n=3且波动真实保留。冻结源码在新目录独立复算10份CSV/JSON逐字节一致；151项Python回归通过。最终审计2026-12-29 22:58:58北京时间：公网地址/默认路由哈希不变、私网mq、临时Task/Gateway/Workspace/数据库/凭据无残留、五池各1。本轮部署与上一租约独立，数据不合并平均；原绘图失败和修复后续跑均留档，未重跑E1。租期按页面至12-30 08:32，审计为历史快照；未来访问先确认节点归属。最新发布以开发分支HEAD和上传回执为准。

> 上一轮六节点研究已收尾：[完整11项阶段报告](six-node-research-report-20261229.md)。E1 24轮/72题、E2 50次生命周期+兼容/CPU跨模态、[E4 16/16组合](../evidence/2026-12-29-e4-tool-db/README.md)已完成，均0模型调用。50ms共置没有稳定加速证据。P2完成BIRD 11库/500题（三方言）、13项只读执行smoke、七路由接口及5/7/9/11/15角色离线DAG；真实模型训练和11/15实机扩容未做。最后清理审计2026-12-29 00:31北京时间：地址/默认路由不变、mq、临时Task/凭据等无残留。该轮旧租约09:26已结束，不重连旧配置。下文保留带日期的历史记录。

> 六节点新路线：1 控制面 + 5 worker 已部署并验证。E1 已完成24轮；[E2 已完成50次生命周期测量和CPU跨模态Mock验收](../evidence/2026-12-28-e2-lifecycle/README.md)，全部独立计算检查通过、0模型调用。可信Workspace克隆与setup Gateway不继承已实测通过；受控清理不等同跨租户安全复用。[E4独立数据库16组合短测](e4-database-protocol.md)已启动，当前不能称为完成；状态见本机 `results/e4-six-332418-pilot2-homefix-20261229/supervisor.json`。E2归档提交 `dd88c18` 已普通推送开发分支；E4首批在采样前因降权后HOME继承/root失败并已清理，独立TLS诊断定位并验证修复 `7b0aa96`。新批继续原5433私网端口与严格证书校验，不计入此前零样本诊断。

> E1 已完成并归档：[六节点 24 轮先导结果](../evidence/2026-12-28-e1-six-node/README.md)，72 项题目检查通过、0 API 调用；原地址/默认路由不变，私网 mq、临时 AX 资源与凭据已清理，五 WorkerPool 各恢复 1。50ms 下 staged / network_aware / actor_cut 平均约 2.89 / 3.09 / 3.17 秒，未支持稳定加速；原始数据、全部候选评分与原 Git blob 校验的冻结源码均保留。后续按优先级开展 E2/E4，不用正式数据回头改布局或拟合后冒称预测成功。

> 历史扩大重复已补齐归档：[campaign-v5-r3，40 轮 / 10 完整区组](../evidence/2026-12-09-task8-nine-repeat/README.md)，120 项题目检查通过、0 API 调用，包含完整正式原始记录压缩包。两种优化平均私网 TX 分别低约 12.3% / 9.1%，业务时间没有下降；与六节点 E1 独立分析。

> 2026-12-08 更新：[Task7 Wokey真实模型四角色验收](task7-wokey-20261208.md)已完成三题功能验证，包含报告事实约束修复和最终实机证据。[Task8原生放置与测量说明](../agent-executor/README-task8.md)：原生放置、通信规划和19对38轮验收已完成；128 KiB固定逻辑条件私网TX均值下降29.66%，尚无工作流加速证据，见[完整结果](../evidence/2026-12-08-task8/README.md)；下文有日期的状态保留为历史快照。

> 2026-12-04 更新：[PR #1 审查修复、当前入口与历史结果订正](pr1-review-20261204.md)。新增代码经离线回归，尚未实机验收；下文有日期的状态仍是当时快照。

## 2026-11-28 恢复记录（以下为历史快照）

当时是新实验 `qiankong-328471`，三台物理节点均为全新 Ubuntu 环境，并非旧集群磁盘上的普通重启。旧配置、网络基线和策略验证记录已归档，新节点重新预检与部署；所有实验通信使用 `10.10.1.1/2/3`。

| 范围 | 当前状态 | 本次验证 |
|---|---|---|
| Kubernetes | 已恢复 | 三节点 Ready；1.37.1/containerd 2.2.6/Flannel v0.28.10 host-gw；跨 worker DNS、ping、HTTP 双向通过 |
| Online Boutique | 已恢复 | colocate 布局的12个Pod Ready，原loadgenerator为0；三种行为各1用户/5秒预热/20秒采样，共50个主请求/流程样本，0失败 |
| AX/Substrate | 服务与两节点运行时验证通过 | AX v0.4.0-rc.1/Substrate v1.0.0；任务 cloudlab-smoke-cc896053→node2，cloudlab-smoke-ecc932b3→node1，均执行runtime-ok并挂起 |
| 私网与空闲状态 | 已复核 | 原有网卡地址和默认路由与新实验部署前基线一致；私网网卡mq、无netem；Locust为0用户；4条任务记录均Suspended（2条首次镜像失败、2条成功执行） |

本次恢复证据：[`evidence/2026-11-28-restore/summary.json`](../evidence/2026-11-28-restore/summary.json)，附节点/Pod/PVC、双向网络、业务健康样本数、任务与物理节点关联、registry响应、源码哈希和20项Python测试记录；Go适配器3项测试通过。完整原始记录仍在独立 `results/` 目录，不覆盖旧结果。

限制：官方发布的默认 `ax-task-runner` 在三台上匿名拉取均返回403。本次明确使用已验证 BusyBox 1.37.0 digest作为验证容器，挂载同版本官方runner volume；没有修改AX服务的默认任务镜像或版本。BusyBox只证明运行时可用，实际Agent需选择包含Python/git等依赖的镜像；默认镜像访问问题仍未解决。未接入LLM、未验证同一任务迁移，未运行Task7/8。

业务三轮仅用于恢复健康检查，AX安装与其采样重叠，不作为性能基线或放置对照。三轮新元数据标记为 `purpose=health-check`，分析器自动排除；requests/raw/summary CSV未改动。自动性能采集仍仅包含11月24日的15轮历史pilot，未混入本次数据或kind数据。恢复阶段无netem、无长测。组员交接与发布入口见 [HANDOFF.md](HANDOFF.md)，远端版本以开发分支实际HEAD为准。

恢复时发现并修复：Flannel下载的同官方地址备用路径、随机后缀下划线导致无效探针namespace、健康检查自动混入性能分析的风险。首次失败记录保留，不当作成功验证。

## 2026-11-24 归档（旧实验 qiankong-327603）

| 任务 | 状态 | 已完成内容 | 验证证据 | 待解决问题 |
|---|---|---|---|---|
| Task 4 | 已部署并验证 | kubeadm + containerd + Flannel，1控制面+2worker，私网通信，自动脚本00–06 | results/verify-20261124T072221Z-t7fju3yt/SUCCESS；三节点Ready；Pod DNS/ping/HTTP双向通过 | 完整一键重跑通过；公网地址/默认路由快照一致；单控制面非HA |
| Task 5 | 迁移与pilot验证完成 | 四种布局均实际核验；15轮短测/278主样本，全部零失败；0/5/10ms校准、四图与kind对比 | evidence/2026-11-24-pilot/；results/pilot-12-20261124T074008Z-adf4exta/SUCCESS；fixed-controls-*/SUCCESS | 用户已明确不跑长测；部分单元未测量；以现有pilot和部署证据完成答辩材料 |
| Task 6 | 已部署并验证 | AX RC+Substrate1.0.0；两个物理worker；两任务分别执行并挂起；HTTP/存储/日志通过 | evidence/2026-11-24-ax/；results/ax-verify-20261124T080924Z-48su6rdk/SUCCESS | 未接LLM/Task7；未验证同一任务迁移；单节点持久化非HA，RC版本限制 |

原 kind 脚本、108轮历史CSV和图表、microservices-demo本地内容均保留；没有push。

最终状态：Kubernetes/业务/AX健康；Locust无用户；4条运行时验证任务均Suspended。没有删除实验/节点/PVC，未运行完整108轮，未push。用户已明确不再安排长测。
