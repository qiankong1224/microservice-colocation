# 六节点 E2：生命周期、可信基线与 CPU 接口兼容性

- [核心40次采样](core/README.md)：Light/Data × 四种生命周期方式 × 五次，40/40独立校验通过。
- [可信Workspace10次采样](snapshot/README.md)：先通过克隆隔离与Gateway不继承验证，再各测五次。
- [CPU文本/视觉Mock验收](crossmodal/README.md)：固定Pillow12、合成PNG及本地HTTP服务，功能通过。
- [50次逐项数据与复算检查](combined/analysis/checks.json)、[完整CSV](combined/analysis/samples.csv)。

![核心生命周期成本](core/figures/lifecycle.png)

Data的Fresh每次从固定离线wheel安装依赖，镜像缓存仅指Python基础镜像；不能把安装差距当成纯Task创建开销。
Warm/Clean/Suspend的共享Task初始化和结束成本按五次分摊。Snapshot是独立后续批次，另计预热与制品服务准备；
其Workspace及制品服务的最终回收在批次清理审计中，不应把单次请求图当作整个服务的完整计费周期。
所有图仅为固定顺序的描述性微基准，不作统计显著性或普遍加速推断。

关键安全事实：Suspend/Resume会保留文件、包、缓存、模拟凭据和日志。受控清理仅覆盖程序明确创建的十类对象，
不会自动证明任意代码清理、跨租户隔离或AX/mTLS身份与网络权限重新绑定。依赖完整性/不可写性未经证明时门禁保持拒绝。
跨模态验证证明CPU环境中的HTTP、图片预处理、上传和结果解析可工作，未调用真实模型，也未证明同进程任意内存擦除或GPU复用。

各子目录保留实际使用的完整源文件、原始结果和manifest。原E1、历史kind和三节点实验未混入。本轮付费模型调用为零。
