# 第二轮E1-C：API站点消融48轮完成

新租约qiankong-332470；3个完整区组、48/48正式轮、144项独立题目检查、0模型API调用。
10轮布局/网络smoke和pre-GO取消清理验证单独保存，未并入正式均值。
四组Agent角色映射固定，只将Substrate API从node5/B移至node3/A；元数据库始终node1/A。
egress=node2、relay=node1、router=node4、AX Server=node3保持固定，正式运行前后其他持久基础设施UID/落点不变。

![API站点与业务耗时](figures/business.png)

每格n=3，均值ms；API同站点不等于同物理机：

|固定角色布局|跨站点API 0ms|同站点API 0ms|跨站点API 50ms|同站点API 50ms|50ms同站点相对变化|
|---|---:|---:|---:|---:|---:|
|staged|447.70|498.23|2751.05|1043.65|-62.06%|
|balanced_random|492.09|487.13|3251.79|1246.99|-61.65%|
|actor_cut|431.82|459.23|2946.84|1054.69|-64.21%|
|network_aware|459.06|459.07|2905.82|924.57|-68.18%|

50ms下API同站点的业务均值降低约62%–68%；0ms没有一致优势。结果支持进一步研究同步控制依赖，
不构成逐RPC因果分解或普遍加速证明。API重启/缓存、物理共享和沙箱节流仍未完全隔离，每格只有3次。
四个角色布局来自上一轮冻结映射，未根据本批结果重选；未复制旧网络标定或预测值，两个租约不合并统计。
同站点API/50ms时network_aware布局约924.57ms、staged约1043.65ms；该均值差仍须保留小样本边界，不能据此宣布原预测模型已验证。

analysis/runs.csv保存48轮原值、启动/清理/生命周期、节点CPU/内存/私网TX等；paired-api-effect.csv保存同block/布局/RTT配对差。
物理TX包括控制与背景流量，不能直接解释为纯业务载荷减少。API配置迁移成本未独立计时，不计入逐请求业务时间。
四份分析文件在全新目录独立复算后逐字节一致，见reproduction-check.json；未重跑或替换任何正式样本。

post-e1-cleanup.json是2026-12-29 20:11北京时间的历史审计：原地址/默认路由相同、私网mq、临时Task/Gateway/Workspace/Job/凭据无残留、五池各1。
随后已开始独立E4验收，不能将这份历史审计称作整个集群当前空闲状态。旧主机地址也不代表租约到期后仍可访问。
本地绘图曾因venv解释器符号链接被resolve成系统Python停止；修复后仅补图，实验数据保持原样。失败日志和状态随目录保留。

raw-e1-control.tar.gz包含全部正式、smoke、取消、网络、应用路径、基础设施与执行记录；frozen-source.tar.gz从原Git blob逐文件核对SHA。
复算时解压到全新目录，运行e1_control_analyze.py e1-control --output NEW，再以安装matplotlib的venv执行round2_present.py NEW --kind e1 --output NEW_FIGURES。
勿使用已过期的SSH配置直接启动新物理实验；先确认新租约和私网基线。
