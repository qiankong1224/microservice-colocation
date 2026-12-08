# 2026-12-08 Task7 实机证据

**最终接受轮仅为 `accepted/`（coloc-74f527db0c88）。** 四角色分别是独立AX沙箱，三题均经过真实Wokey模型调用、SQL/Python工具与独立golden校验。接口地址和请求/返回模型名在summary及逐阶段trace中记录。

- `accepted/`：报告约束修复后的最终原始记录、阶段日志、中文报告、源码SHA256和清理状态。12次模型调用，9804 tokens，仅此接受轮。
- `rejected-first-run/`：首轮结构化金额通过，但自由文本订单数/比例有误，人工复核后不接受。保留原始`valid=true`字段，必须结合`narrative-audit.json`理解，不能把该字段当成整篇报告验收。
- `scripted-baseline/`：明确无模型的传输/工具基线，不是LLM结果；使用的是收紧报告前的实现。
- `protocol/`：最小请求、原生工具调用和JSON格式探针。首个JSON字段断言失败及后续通过均保留；没有把失败藏成成功。
- `infrastructure/`：三节点/版本、跨节点DNS/ping/HTTP、NetworkPolicy测试摘要。没有收录可能包含初始化令牌的原始kubeadm全日志。
- `final-state.json`：最终轮之后的任务、Gateway、worker副本、锁、临时密钥目录和原始网络地址/默认路由核对。
- `validation/`：66项离线Python回归及语法检查，不调用真实模型或操作集群。

`source-sha256.json` 与实际在node0执行的代码逐文件核对，最终接受轮的源码与本次提交对应。`MANIFEST.json` 列出本证据包各文件SHA256，不包含其自身。

数据仅为小型合成销售案例，不是公开数据集正确率、性能基准或Task8优化收益。每个成功样本的统计口径见[验收报告](../../docs/task7-wokey-20261208.md)。
