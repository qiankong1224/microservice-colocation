# 第二轮六节点：控制路径消融与E4重复

新租约qiankong-332470；与上一轮独立分析，不混合重复或网络标定。完整数据、冻结代码、图表和清理证据见本目录。
E1-C：2个API站点×4组固定角色布局×0/50ms×3完整区组，48轮、144项题目校验。
E4-R：4种方案×2负载×0/50ms×3完整区组，48格；同租约另有16格实机验收，未计入重复统计。
所有运行使用scripted固定逻辑；本轮模型API调用为0。

## API站点干预

固定egress=node2、relay=node1、router=node4、AX Server=node3、元数据库=node1。
API跨站点配置为node5/B，同站点配置为node3/A；同站点不等于同机。
四组角色布局从前一轮冻结映射复制，未引入旧标定值，也未根据本批结果重选布局。

|固定角色布局|跨站点API 0ms(ms)|同站点API 0ms(ms)|跨站点API 50ms(ms)|同站点API 50ms(ms)|
|---|---:|---:|---:|---:|
|staged|447.70|498.23|2751.05|1043.65|
|balanced_random|492.09|487.13|3251.79|1246.99|
|actor_cut|431.82|459.23|2946.84|1054.69|
|network_aware|459.06|459.07|2905.82|924.57|

![API站点与业务耗时](e1-control/figures/business.png)

## E4重复

SQL Agent=node4，独立PostgreSQL=node1；Tool在node4/node1/node3或Direct。
每次新建TLS连接；两负载分别是4行服务端聚合和10000行真实明细统计缩减。完整SQL结果hash与独立算术检查一致。
48格顺序严格使用上一轮16格通过后冻结的计划；当前租约16格smoke和同版本校验通过后才放行。
21个独立Task/actor UID、12个准备组，准备与就绪后业务分开；最多同时2个实验Task。
完整表见[e4-repeat/analysis/summary.csv](e4-repeat/analysis/summary.csv)、[逐区组与Direct的配对差](e4-repeat/analysis/paired-direct.csv)。

每格三次的就绪后业务均值，单位ms：

|方案|聚合0ms|聚合50ms|明细分析0ms|明细分析50ms|
|---|---:|---:|---:|---:|
|Direct|91.56|1024.39|330.01|1519.99|
|Tool-near-agent|200.00|2330.04|396.43|2734.26|
|Tool-near-db|240.53|1043.93|673.35|1540.28|
|Tool-remote|164.44|1843.85|451.23|1393.74|

![E4三次重复](e4-repeat/figures/business.png)

每格3次仍是描述性先导。API重启/缓存、实际共享代理、同机竞争和逐沙箱节流未完全隔离；没有逐RPC因果证明或普遍加速声明。
物理NIC TX含背景与控制，JSON大小不是线缆字节。完整区组主统计，失败与所有smoke保留于raw，未挑选有利轮次。
原地址/默认路由哈希一致，私网mq、临时Task/Workspace/Gateway/Job/凭据与数据库已清理，五池各恢复1。

## 复算与来源

raw-complete-campaign.tar.gz保存本轮完整控制/运行数据，仅排除无关matplotlib字体缓存；不含wheel缓存或本机SSH/模型配置。
raw-deployment-validation.tar.gz保存新租约部署、初始网络/硬件和五worker验收，包括旧两worker检查的独立诊断，未计入业务采样。
frozen-runtime-source.tar.gz从原Git blob核验每个执行文件SHA后生成；来源和哈希另列。
解压到全新目录，运行e1_control_analyze.py、e4_analyze.py --repeat-plan，再用round2_present.py绘图；不能覆盖原始analysis目录。
本地绘图曾因虚拟环境解释器符号链接被resolve为系统Python而停止，E1采样及清理已先完成；修复后仅重做绘图并继续未启动的E4。原失败状态、日志与后续控制器源码均保留，未重跑E1或替换样本。
数据库和Task通过Gateway/egress访问；最终审计是有时间戳的租期内快照，不能把旧主机地址当作未来访问授权。

独立复算已完成：冻结源码在全新目录重算10份CSV/JSON，逐字节一致，四张图源CSV哈希与2880×1620尺寸核验通过，见[回执](reproduction-check.json)。
回执的publication_manifest_sha256对应reproduced-input-manifest.json；最终manifest.json覆盖新增回执在内的全部文件，避免回执自引用。
完整解释与11项交接见[第二轮报告](../../docs/six-node-round2-report-20261229.md)。
