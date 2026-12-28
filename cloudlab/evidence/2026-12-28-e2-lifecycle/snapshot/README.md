# E2 可选可信 Workspace 克隆

先验证 Task A 污染并删除后，Task B 从原可信基线创建仍无前一 Task 的十类标记，且两者 Task UID 不同。
同时验证 setup Gateway 不被 Task 继承：无显式 grant 被拒绝，有显式 grant 可访问相同私有制品服务。
能力验证通过后，Light、Data 分别进行五次 Snapshot-restore 采样，共十次。

这是从可信预热 Workspace tag 创建独立新 Task；不是任意脏 Task 跨任务克隆，也不是内存回滚或 REWIND。
所有 prewarm 成本在原始记录中，存储端快照对象大小未暴露，不能用逻辑文件大小替代。

所有结果均来自六节点 CloudLab 的独立 E2 批次；Task 固定 node2、500m/512Mi、UID1000。0 次模型调用。

