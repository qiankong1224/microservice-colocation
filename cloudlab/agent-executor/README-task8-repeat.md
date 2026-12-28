# 九角色扩大重复：campaign-v4

独立于四角色 Task 8 和九角色 `campaign-v3`。使用已归档九角色计划的原始文件及 SHA-256；100 份 SQLite fixture，所有执行强制 `scripted`，不提供密钥参数。新的时间线只记录边界，不更改 SQL、校验逻辑、消息结构或放置评分。历史结果仍按原版本复核。

`task8_scale_repeat.py` 需要显式 `--config`、`--baseline`、`--plan`、`--snapshot` 和新的 `--output` 目录。`--snapshot` 使用现有只读实机终态检查脚本，入口不执行该脚本的历史输出写入部分。`--seed` 默认 81209；三个随机化的四阶 Williams 方阵使每个策略在每个位置及每种有向相邻关系各出现三次。计划、输入摘要和顺序在首个短测前保存。原始运行和诊断只保存在 Git 忽略目录。不要复用旧租约或未经核实的节点配置。

预检后先验证一次 pre-GO 受控中止，再独立短测四种布局。全部通过才开始正式采样。时间预算取八小时和租约剩余的较小值，并为清理保留至少一小时；不启动没有安全余量的区组。任何质量、运行或清理错误均停止，不自动重放；只有完整区组可以纳入主统计。终态快照验证实际集群，不依据进程退出推断清理成功。

批次退出后运行 `nine_repeat_report.py CAMPAIGN --output NEW_DIRECTORY`，离线复核全部已完成正式轮次，报告完整区组相对 `staged` 的块内差值、离散程度，以及至少四个区组时的探索性区组自助区间。每轮的 `timeline.json` 保存边、各角色工具耗时和完成时间。分支报告时间是中间里程碑；最终校验后三题一道释放。依赖路径沿实际最后到达的前驱回溯，不把并行阶段相加；跨节点报告就绪偏移受时钟差影响，接收等待不是链路时延。应用层 envelope、固定代理路径估计和 Linux 物理私网 TX/RX 分开统计；空窗用于诊断、不从主指标中扣除。

## 2026-12-09 接续记录：`campaign-v4-r2`

- 受控中止和四种布局的短测全部通过。正式轮完成 13 轮，前 3 个完整区组的 12 轮纳入主统计；第 4 区组只有 `actor_cut` 完成，该轮仅保留作诊断。已完成正式轮均为 scripted，模型调用为 0。重新生成的离线报告与原报告逐文件一致。
- 第 4 区组的 `staged` 轮进入测量阶段后，运行控制 SSH 连接超时，控制端在等待进程退出后、取回正式证据前报错。不能据此断定工作流是否完成，也不能将该轮计为成功。随后独立实机快照确认 Task、Gateway、实验锁、辅助 Job、临时标签与凭据无残留，WorkerPool 恢复 1+1，原地址、默认路由及私网 qdisc 检查通过。该快照只证明旧实验的终态，不是新租约的基线。
- 仅就 3 个完整区组而言，相比 `staged`，`actor_cut` 的平均实测私网 TX 低约 11.8%，`transport_aware` 低约 11.1%；两者的区组差值均正负互见。端到端业务时间平均约 920–938 ms（四种策略），样本不足以断言稳定的实机流量收益或加速，不报告自助区间。

原 CloudLab 租约已于 **2026-12-09 04:10（UTC+8）** 到期。下一次实机执行从新 campaign 的完整区组开始，不向旧 journal 追加，也不在不同租约间拼接旧第 4 区组。保留旧批次用于独立比较，不默认合并统计。

1. 使用有效租约的三节点配置及经核验的 SSH 主机密钥；确认 AX、5+4 槽位、固定代理和网卡/队列条件与协议相符。初始租约余量至少两小时，预算仍需留出清理时间。
2. 使用新租约的原地址及默认路由基线。只读终态脚本现为仓库内 `cloudlab/agent-executor/final_state_snapshot.py`：由 `task8_scale_repeat.py` 注入已解析的 `CONFIG`/`BASELINE`，动态发现私网网卡（不再硬编码 `enp94s0f0np0`），并核验原网络、qdisc、AX Task/Gateway/锁/辅助 Job、WorkerPool 及临时凭据，而不是仅靠退出码。旧 `.state/.../final-check.py` 仍硬编码旧租约，不再使用。
3. 用仓库中的 `cloudlab/evidence/2026-12-08-task8-nine/plan.json`（SHA-256 `e253507be1101d62052e4d9b0ec7775ec6a310e57a0f61df8d30bb3e19dcaa1f`）和全新输出目录启动 `task8_scale_repeat.py`。先重做预检、pre-GO 受控中止及四种布局短测；任一失败即停。采样结束后再用离线报告器复核。

> 2026-12-09 续：为支持新租约（不同物理网卡命名），`task8_batch.guard()` 已改为动态发现私网网卡并记录 `private_interface`，终态快照改为上述参数化脚本。新增测试 `cloudlab/tests/test_final_state_snapshot.py` 覆盖快照注入与 `guard()` 网卡发现。

## 2026-12-09 新租约 `qiankong-331083`：campaign-v5

最终 `campaign-v5-r3` 已完成 40 轮 / 10 个完整区组，120 项题目检查全部通过，0 API 调用，并在完整区组边界达到时间预算后结束。[独立归档与原始记录](../evidence/2026-12-09-task8-nine-repeat/README.md)已补齐；不与 v3、v4 或六节点 E1 合并统计。下文的早期失败记录保留作诊断历史。

- 全新部署（非复用旧节点）：`cluster.py deploy`（K8s 1.37.1/containerd 2.2.6/Flannel host-gw）→ `deploy-agent.sh`（AX v0.4.0-rc.1 + Substrate v1.0.0）→ `task8_measure.py prepare`（helper + 基础代码）→ `task8_scale_repeat.py`。
- 本租约私网网卡是 `enp94s0f1np1`（旧租约是 `enp94s0f0np0`），确认 `guard()`/终态快照的动态网卡发现为必需。
- 新租约启动 campaign 前有两个一次性前置（旧租约由历史 LLM 轮/验证轮遗留，新租约需手动补齐）：
  1. 删除 `deploy.py verify` 遗留的两个 Suspended smoke task：`ax --context kubernetes-admin@kubernetes delete task <name>`（否则终态快照 `active_or_suspended_ax_tasks==0` 断言失败）。
  2. 创建空凭据目录：`sudo install -d -m 0700 /var/lib/cloudlab-colocation/credentials`（否则终态快照 `credentials.stat()` 抛 FileNotFoundError）。
- `final_state_snapshot.py` 的 `_private_interface` 通过 `python3 -c` 运行（`cl.ssh` 以 `bash -s` 执行，不能直接传 Python 源码），已修复并加测试。
- **SSH 必须用 IP 直连的 `ssh_config`（`HostName <公网IP>` + `HostKeyAlias <主机名>`），不能 `SSH_CONFIG=/dev/null` 依赖 DNS 解析主机名**：本机对 `*.wisc.cloudlab.us` 的 DNS 解析偶发 `Temporary failure in name resolution`，导致持久 SSH RPC 连接超时/断连（campaign-v5 与 v5-r1 各失败一次）。新租约 `ssh_config` 位于 `.state/task8-scale-20261209/ssh_config`（node0=128.105.144.181 / node1=128.105.144.171 / node2=128.105.144.195）。

旧原始产物及复核入口：在仓库根目录执行

```bash
python3 cloudlab/agent-executor/nine_repeat_report.py \
  cloudlab/results/task8-scale-20261208/campaign-v4-r2 \
  --output "cloudlab/results/task8-scale-20261208/campaign-v4-r2-recheck-$(date +%Y%m%dT%H%M%S)"
```
