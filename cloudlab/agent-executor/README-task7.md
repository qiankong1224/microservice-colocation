# Task 7：四角色 AX 数据分析工作流

2026-12-08 已在专用 CloudLab 三节点环境完成 Wokey 真实模型功能验收。结果与限制见[验收报告](../docs/task7-wokey-20261208.md)。本入口用于小规模功能验证，不启动 netem 或性能批量测试。

## 实际执行方式

四个角色各是一个独立 AX Task/gVisor 沙箱，不是四个普通 Kubernetes Pod：

- Coordinator：通过模型原生 `plan_workflow` 工具调用生成并验证 SQL→分析→报告计划。
- SQL：模型生成 `query_sales` 参数，在沙箱中的固定 SQLite 测试数据库执行只读查询，最多一次 SQL 修正重试。
- Analysis：模型选择 `aggregate_rows` 参数，调用受限 Python 汇总工具，不执行模型生成的 Python/shell。
- Report：模型生成 `publish_report` 的标题、格式和结构化事实；工具核对事实后渲染中文报告，不发布未验证的自由文本数值、订单数或比例。

逻辑顺序是 SQL→分析→报告，实际请求/结果由 Coordinator 经私有 relay 分发与汇集。不能把它画成 agent 直接互连，也不能把角色跨节点消息字节当作实际线上流量。所有角色都真实调用模型；`scripted` 是单独标注的无模型功能基线，任何真实调用失败都不会自动退回该模式。

## 测试数据与正确性

`task7_data.py` 定义可重建的三表数据：15 个订单、4 个产品、22 条订单明细，含取消订单和日期边界。三题分别按区域、产品、日期汇总完成订单营收。金额使用整数分，展示时转元。

独立标准答案在 `fixtures/task7-golden.json`，仅供控制端评分，不上传到角色沙箱。`task7_run.py` 检查每个分组、合计、最高分组，保留模型调用、工具执行、阶段耗时、实际落点和清理状态。验证报告并不把明细行数当订单数。

SQL 防护为 SQLite `mode=ro`、`query_only`、authorizer 白名单、单语句、200 行上限和执行时间限制。只允许指定三表和受限函数，拒绝 DML/DDL、ATTACH、PRAGMA、加载扩展和文件读取。Python 工具只支持明确的整数分分组汇总，不提供 `eval`、`exec` 或任意命令工具。

## 复现入口

前置条件：协调独占的 CloudLab 环境、固定版本 AX v0.4.0-rc.1/Substrate v1.0.0、两池固定 node1/node2、预留四个 actor 槽位。运行用户需能读取 node0 的 `/etc/kubernetes/admin.conf`。真实调用经 Gateway 仅放行 `api.wokey.ai`，relay 为本轮专用 ClusterIP。

先在本机测试：

```bash
python3 -m unittest discover -s cloudlab/tests -p test_task7_workflow.py -v
```

将本目录代码与 `fixtures/` 放到 node0 的专用代码目录。**本机 `.state/task7-api-key` 不属于代码包**。密钥应通过 SSH 标准输入传递，在 node0 私有0700目录创建0600文件；不要放入 argv、环境示例、Task YAML 或 Git。结束删除控制端临时文件，角色内的0600密钥在挂起/删除任务之前移除。本次实机执行与收尾已验证这些状态。

在 node0 上用实际 context 运行（三题最多15次模型调用，正常路径12次）：

```bash
sudo -n python3 /var/lib/cloudlab-colocation/task7-code/task7_run.py \
  --mode llm --api-base-url https://api.wokey.ai/v1 \
  --model deepseek-v4.1-flash \
  --key-file /var/lib/cloudlab-colocation/credentials/task7-api-key \
  --context kubernetes-admin@kubernetes --exclusive-pools \
  --layout split --cases region product day \
  --outdir /var/lib/cloudlab-colocation/task7-results
```

此命令调用付费API。操作者须在外层用退出清理删除 node0 临时密钥；本次执行使用 root shell EXIT trap，并独立核对文件已删除。密钥读取不会写入结果；模型响应/错误中的完整密钥回显会脱敏。支持的 HTTPS 主机仅为显式适配的 Wokey/DeepSeek，禁止带凭据的 URL。

只验证传输/工具功能时将 `--mode llm` 改为 `--mode scripted`，无需密钥；记录不能作为真实模型结果。

`--layout split` 暂时把两池各扩到2副本；`local` 为 node1四副本。并发四任务的实际落点须符合所选布局，每个角色关联到不同 worker；结束恢复原副本。布局标志不是任务级硬亲和或优化器，不能据此声称 Task8 已完成。发现外来任务/恢复冲突会停下并保留本轮恢复记录和锁。

## 输出与失败处理

每轮唯一 `coloc-*` 目录包含 `task7-result.json`、`session.json`、四角色日志和每题 `*-report.md`。记录 API地址、请求/返回模型名、usage、函数参数、工具结果、单调时钟耗时与运行前后物理落点。控制端总时长包含AX SSH控制开销；角色阶段时长包含relay请求/返回；这些单次观测不是性能基准。

真实API失败、截断、工具参数不合法、结果不符或角色退出都会失败并保留日志。角色密钥及 owned Task/Gateway/relay按本轮ID清理；不是全局删除。SIGKILL/断电仍需根据 `session.json` 人工核对恢复，不能绕过保留的锁。

最终验收仅是三道合成数据题，尚未做公开Text-to-SQL评测、泛化正确率、性能重复实验或Task8收益验证。
