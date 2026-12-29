# 第二轮六节点实验：控制路径消融与E4重复

新实验 `qiankong-332470`，截图提供六台d430：node0 pc802、node1 pc817、node2 pc851、node3 pc859、node4 pc842、node5 pc853。
六台 `/var/emulab/boot/nickname` 已核验属于本实验；初始均无Kubernetes/containerd/AX，私网10.10.1.1–6。
原始网络/进程/硬件/qdisc快照保存在独立忽略目录 `cloudlab/.state/six-node-332470/`，不复用旧租约SSH配置或基线。
按截图记录租期结束2026-12-30 08:32北京时间；至少预留1小时结束采样并清理，余量不足时保留完整区组和所有部分结果。
公网IP、eno1和默认路由禁止修改；沿用此前授权的Kubernetes私网规则与受限0/50ms netem；不调用模型API。

## 首先恢复与验证

部署相同Kubernetes1.37.1、Flannel0.28.10、AX0.4.0-rc.1和Substrate1.0.0。
动态识别本轮私网接口；保存实际容器镜像digest、运行时版本和基础设施位置。
五个Worker均需通过主机/Pod/DNS/HTTP验证；在正式测量前固定基础设施位置，清理本批自有验证Task。
不得在E1和E4性能采样时并行运行其他性能负载。

## E1-C：API站点消融，目标48轮

保持上一轮预先选定的四组角色布局、九独立Task、1+2+2+2+2容量、100份销售数据和1200/2000/2000行三分支。
布局只从归档中复制角色→节点映射；不复制旧网络标定值作为本轮实测，不重新挑选有利布局。

固定egress=node2/A、relay=node1/A、AX Server=node3/A、router=node4/B、Substrate元数据库=node1/A。
唯一主动变化：Substrate API从node5/B改到node3/A，比较跨站点与同站点元数据库控制依赖。
这里“同站点”不等于同一物理主机；保留共享代理、控制缓存及资源竞争的限制。
只在无Task/Gateway/实验锁且WorkerPool恢复后调整自有API Deployment，保存原selector与Pod身份。
切换后完成rollout和实际Endpoint/Pod落点核验，正式运行前后固定其他基础设施UID/位置。

矩阵：2个API位置×4个固定Agent布局×0/50ms×3完整区组，共48轮。
每区组包含全部16个组合；API位置顺序交替，布局和RTT顺序在采样前固定。
正式前验证两API配置的路径、四布局和50ms，以及pre-GO中止恢复；全部smoke独立存放。
每次延迟修改均有15分钟自有回滚，只匹配对侧站点worker/Pod私网，测量主机/Pod RTT并检查公网原状态。

主要指标：就绪后业务耗时，以相同block/布局/RTT对比API位置；其次为五Worker私网TX/RX、同步发送/等待、各分支和生命周期。
HTTP探针在计数窗口外运行，记录实际控制路径，不称为逐RPC因果归因。
每格n=3，结论仍为先导；完整区组主统计，失败和不完整记录保留，不用重跑替换不利样本。
结束恢复API到node5/B及原私网mq，单独审计，之后再开始E4。

## E4-R：48格重复区组

严格使用上一轮16格全部通过后已冻结的 `evidence/2026-12-29-p2-offline/e4-future-repeat-plan.json`。
先实现并离线验证三区组顺序/唯一标识/网络恢复屏障，再做独立16格实机smoke，冻结运行源码后执行48格。
每区组四方案×两负载×0/50ms；同布局两档RTT共用已准备Task，但各区组重新创建，setup/teardown与业务分开。
网络条件和负载的实际执行顺序与冻结计划逐项一致，不能继续使用原控制器的固定16格循环冒称随机重复。

Agent=node4，业务PG=node1，Tool=node4/node1/node3或Direct；共享egress/relay/API恢复到上述远端API基线。
固定9个Data wheel、只读账号、TLS verify-full、每次新连接策略和业务输出；不在同一批中新增连接池因素。
真实10000行分析与服务端聚合两负载的独立整数正确性、结果hash、权限/网络拒绝和超时检查保持不变。

## 冻结、停止与交接

源码及计划在正式采样前提交并保存SHA；smoke失败先定位修复，修复后另存新smoke，正式开始后不改口径。
错误结果、错落点、网络漂移、非自有Task、资源/身份不符立即停止并保存记录；不删其他用户资源。
最后清理Task/Workspace/Gateway/临时模板、独立数据库与证书、私网qdisc，恢复WorkerPool，核验原地址/默认路由。
第二轮与上一轮独立分析，不把不同租约的原始观测合并平均；完成后复算、画中文图并普通推送开发分支。
