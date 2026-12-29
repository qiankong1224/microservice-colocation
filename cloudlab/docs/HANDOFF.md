# CloudLab Task 4–6 组员交接

> **2026-12-29 第二轮已完成**：接手请先读[第二轮11项报告](six-node-round2-report-20261229.md)和[完整证据](../evidence/2026-12-29-round2-control-db/README.md)。新租约qiankong-332470；E1-C 48轮/144题、E4验收16格+正式48格，0模型调用，10份分析表独立复算一致。22:58:58北京时间最终审计：公网地址/默认路由未改，私网mq、临时资源/数据库/凭据无残留，五池各1。E4未显示工具靠近数据库的统一端到端优势，保留负面结果和准备成本。租期按页面至12-30 08:32，访问前确认当前归属；下方第一轮和三节点信息均为带日期的历史记录。

> **2026-12-29：当前接手入口是[六节点研究阶段报告](six-node-research-report-20261229.md)**。E1 24轮、E2 50次、E4 16组合已完成并独立归档；P2数据/路由/DAG离线准备见[research/README](../research/README.md)。本轮不调用付费模型。原六节点租约已结束，审计在租期内完成，不使用历史主机/IP继续操作。先阅读报告11项及[联合设计](joint-optimization-design.md)，需要实机实验时重新确认新租约、节点归属、私网接口和原网络。下文三节点访问方式和Task7/8状态均为历史快照。

> 2026-12-08 更新：[Task7 Wokey真实模型四角色验收](task7-wokey-20261208.md)已完成三题功能验证，包含报告事实约束修复和最终实机证据。[Task8原生放置与测量说明](../agent-executor/README-task8.md)：原生放置、通信规划和19对38轮验收已完成；128 KiB固定逻辑条件私网TX均值下降29.66%，尚无工作流加速证据，见[完整结果](../evidence/2026-12-08-task8/README.md)；下文有日期的状态保留为历史快照。

> 2026-12-04 更新：[PR #1 审查修复、当前入口与历史结果订正](pr1-review-20261204.md)。新增代码经离线回归，尚未实机验收；下文有日期的状态仍是当时快照。

交接日期：2026-11-28。本文只交接已有工程和证据，Task 7/8 均是后续方案，尚未实现。

## 1. 项目概况

项目研究通信密集任务的协同放置：先在 Online Boutique 中验证服务调用图、部署位置与通信延迟的关系，再研究数据分析多 Agent 工作流中 Agent、数据库和工具沙箱的位置。微服务的静态 RPC 模型是研究基础，不能直接当作 Agent 工作流的已验证模型；LLM 推理、并行依赖、工具耗时和正确率需要重新测量。

- 仓库：https://github.com/qiankong1224/microservice-colocation
- 开发分支：[cloudlab-task4-6-20261124](https://github.com/qiankong1224/microservice-colocation/tree/cloudlab-task4-6-20261124)。本次沿用该分支，不合并 main、不修改历史标签。
- 历史稳定标签 `task4-done` 保留；此前 CloudLab 图表基准为 `e3824decc3c695a1315bb9318b9cd584dc7d860f`，不是本次最终 HEAD。克隆后用 `git rev-parse HEAD` 获取当前版本，最终上传 SHA 以交付回执为准。
- CloudLab 提供物理机；Kubernetes 管理基础服务和 worker Pod；AX 管理 Task/Workspace 等资源；Agent Substrate 管理沙箱、worker 分配和快照。AX Task 不是 Kubernetes CRD，不能把 Task YAML 直接交给 `kubectl apply`。

## 2. Task 4–6 已完成内容

### 三组结果分开使用

| 记录 | 实验口径 | 能说明什么 | 入口 |
|---|---|---|---|
| 历史 kind | v0.10.7；4放置×3业务×3档RTT×3重复，共108轮；5用户/60秒预热/300秒采样；同宿主机3个kind worker | 原研究条件下的延迟趋势和静态SCG模型的描述性验证 | [历史汇总](../../results/summary-all.csv)、[SCG](../../notes/scg.md)、[原分析](../../analysis/plot.py) |
| 2026-11-24 CloudLab pilot | 旧实验 `qiankong-327603`；两个物理worker；15轮、278个主请求/合成流程样本；1用户/5秒/20秒，每个已测组合1次 | 迁移后的小规模实测；四个固定布局已核验，但并非四布局都有计时数据 | [实验报告](experiment-report.md)、[pilot汇总](../evidence/2026-11-24-pilot/summary-all.csv) |
| 2026-11-28 环境恢复 | 新实验 `qiankong-328471`；colocate；三种行为各一轮，共50个主请求/流程样本，失败0；无netem | 仅证明恢复后的业务流程可用；AX安装与采样重叠，不能作为性能基线、优化收益或新增重复实验 | [恢复摘要](../evidence/2026-11-28-restore/summary.json)、[健康检查表](../evidence/2026-11-28-restore/business-health.csv) |

BrowseProduct 为浏览商品，ViewCart 为空购物车 k=0；Checkout 为浏览、加购、下单三步总耗时，统计 `Checkout:total`，不统计含重复合成事件的 Aggregated。278 和50是样本数，不是独立重复轮数或底层RPC总数。0失败仅指 Locust 主请求/流程级失败计数。

### Task 4：Kubernetes

恢复完成1控制面+2 worker，Kubernetes 1.37.1、containerd 2.2.6、Flannel v0.28.10 host-gw；三个节点 Ready，双向 Pod DNS/ping/HTTP通过。API与节点通信使用实验LAN。公网管理地址和默认路由与本次部署前基线一致，私网网卡仍为mq，无netem。

证据：[节点](../evidence/2026-11-28-restore/nodes.txt)、[双向网络](../evidence/2026-11-28-restore/pod-network.txt)、[网络保持结论](../evidence/2026-11-28-restore/network-preserved.txt)。单控制面不提供HA；这里是有时间戳的快照，不保证阅读时仍在线。

### Task 5：Online Boutique

恢复 v0.10.7 业务及 colocate 布局，12个Pod（含Redis与Locust）Ready，原loadgenerator副本为0。三种健康检查样本分别为13、24、13，合计50、失败0，Locust已停止。[实际放置](../evidence/2026-11-28-restore/actual-placement.json)与[空闲状态](../evidence/2026-11-28-restore/locust-idle.json)均有记录。

本次三轮元数据标记 `purpose=health-check`，分析器自动排除；原请求/原始样本/汇总CSV未修改。健康检查命令以后应显式加 `--purpose health-check`。CloudLab完整108轮、Task 7/8正式性能测试均未开展，不能把本次结果与历史pilot合并平均。

### Task 6：AX

AX v0.4.0-rc.1、Substrate v1.0.0，两个gVisor WorkerPool各落在一个物理worker。两个独立Task均实际得到 `runtime-ok`，随后挂起：

| Task | worker Pod IP | 物理节点 |
|---|---|---|
| cloudlab-smoke-cc896053 | 10.244.2.18 | node2 |
| cloudlab-smoke-ecc932b3 | 10.244.1.20 | node1 |

证据链是 AX 的 `task successfully resumed` 日志→workerIP→Pod→nodeName，见[关联JSON](../evidence/2026-11-28-restore/ax-task-node-evidence.json)、[实际执行](../evidence/2026-11-28-restore/ax-runtime-execution.txt)、[最终任务状态](../evidence/2026-11-28-restore/runtime-tasks-final.txt)。最终4条任务记录均Suspended，其中2条是先前镜像失败记录，不能说4条都执行成功。

默认 `ax-task-runner` 的匿名拉取在三台均返回403。本次仅对验证任务显式选用 BusyBox 1.37.0 digest，配合同版本原版runner volume；AX服务默认任务镜像未改变。[镜像身份](../evidence/2026-11-28-restore/ax-task-image.json)和三台 `*-registry-probe.json` 保留了依据。BusyBox不含Python/git等实际Agent依赖；这不是LLM或完整多Agent应用验证，也不是同一任务迁移验证。

## 3. 当前环境与访问方式

最后一次有证据的整体快照：**2026-11-28 13:34:51，Asia/Shanghai**（摘要中为05:34:51 UTC）。交接整理没有重新部署或重新测试业务，不能把该快照称为实时查询。

- CloudLab实验：`qiankong-328471`；Project：`UKY-CloudNetSys`；Cluster：Wisc；Profile：small-lan；节点类型：c220g5。
- 截图到期时间：**2026-11-29 04:53（按Asia/Shanghai记录）**。不是实时续期状态；访问前核对当前页面，未经授权不自动延期、重建或终止实验。
- Ubuntu 24.04.5、Linux 6.8.0-149-generic，每台40逻辑CPU、约187GiB RAM。版本证据见恢复目录的 `node*-versions.txt` 与 `nodes.txt`。

| 角色 | CloudLab SSH主机（端口22） | 实验网IP |
|---|---|---|
| node0，control-plane，保留taint | c220g5-111325.wisc.cloudlab.us | 10.10.1.1 |
| node1，worker | c220g5-111332.wisc.cloudlab.us | 10.10.1.2 |
| node2，worker | c220g5-111331.wisc.cloudlab.us | 10.10.1.3 |

实验网接口为 `enp94s0f1np1`；管理接口 `eno1` 的地址、DHCP和默认路由禁止修改。SSH只用于管理；Kubernetes API为 `10.10.1.1:6443`，业务Service为ClusterIP。Pod网段 `10.244.0.0/16`，Service网段 `10.96.0.0/12`。

组件位置以下列快照为准，不是永久调度承诺：

| namespace / 组件 | 位置与作用 |
|---|---|
| kube-system、kube-flannel | node0控制面；各节点kube-proxy/Flannel；额外kube-router只执行NetworkPolicy，不接管CNI、路由或Service proxy |
| boutique-cloudlab | node1：frontend、Locust、商品/币种/购物车/Redis/推荐/广告/运费；node2：checkout/payment/email |
| ax-system | ax-server在node2，AX PostgreSQL在node1 |
| ate-system | Substrate API/控制器/路由主要在node2；Substrate PostgreSQL与RustFS在node1；atelet在两个worker |
| ate-workers | ax-workers→node1；cloudlab-node2→node2；每池1 worker |
| podcertificate-controller-system、otel-system | 证书及可观测性组件，实际位置见pods.txt |

三个local PV均在node1，Retain仅表示Kubernetes不自动回收，不保证CloudLab到期后的磁盘保留，也不是HA。以上依据：[组件快照](../evidence/2026-11-28-restore/pods.txt)、[PVC](../evidence/2026-11-28-restore/pvcs.txt)、[WorkerPool](../evidence/2026-11-28-restore/workerpools.txt)。

## 4. 项目目录说明

| 路径 | 用途 |
|---|---|
| cloudlab/scripts/ | kubeadm自动化00–06及cluster.py；不是普通接手者的默认运行入口 |
| cloudlab/config/nodes.example.env | 个人配置模板；真实nodes.env被忽略，不在GitHub提供 |
| cloudlab/online-boutique/ | 业务部署、容量/放置核验、短测、批量计划、分析 |
| cloudlab/online-boutique/placements/ | 两物理worker的四种固定布局；根placements/是历史kind布局，不能混用 |
| cloudlab/online-boutique/netem.py | 仅经审查批准后，对私网接口和对端PodCIDR施加延迟并校准/恢复 |
| k8s/locust/ | 复用的Locust业务请求与配置 |
| analysis/、results/ | 历史kind分析及已归档108轮汇总、图表 |
| cloudlab/agent-executor/ | 固定AX/Substrate工具、Go适配器、策略与存储/运行时验证 |
| cloudlab/evidence/ | 可从GitHub读取的历史pilot、AX、恢复证据；新恢复目录附MANIFEST.json |
| cloudlab/results/、cloudlab/.state/ | 本机原始运行记录、缓存、私有配置上下文；默认不上传，组员克隆后不会获得 |
| cloudlab/docs/ | 进度、架构、实验报告、排错和交接 |

建议先读这8个文件：[HANDOFF.md](HANDOFF.md)、[progress.md](progress.md)、[cloudlab/README.md](../README.md)、[architecture.md](architecture.md)、[experiment-report.md](experiment-report.md)、[AX README](../agent-executor/README.md)、[troubleshooting.md](troubleshooting.md)、[最新summary.json](../evidence/2026-11-28-restore/summary.json)。

`summary.json` 中的 `cloudlab/results/...` 是归档机器上的原始记录索引，不保证GitHub存在。组员应首先使用随仓库提供的 `cloudlab/evidence/`，需要完整raw时由负责人通过授权渠道交接，不能从缺失raw推断结果未测或补造数据。此前kind绘图改版仍在负责人本机，本次不把其未提交文件混入CloudLab交接。

## 5. 从GitHub接手项目

### 5.1 本地准备（只修改自己的本地目录）

```bash
git clone https://github.com/qiankong1224/microservice-colocation.git
cd microservice-colocation
git switch cloudlab-task4-6-20261124
git status --short
git rev-parse HEAD
python3 --version
ssh -V
git --version
curl --version
```

本地需要Bash、Python 3.10+、OpenSSH、Git、curl。Go适配器复测使用Go 1.27.4；不用Go时仍可阅读全部证据和只读查看远端。

`microservices-demo/` 被Git忽略，但业务生成器和部分单测依赖它。下列步骤仅用于刚克隆、该目录尚不存在的工作区；若已有目录，先核对git状态，不覆盖组员自己的修改：

```bash
git clone https://github.com/GoogleCloudPlatform/microservices-demo.git microservices-demo
git -C microservices-demo checkout --detach c7cb6d5bfd6ea3aed768634ebbcb98cb7a523712
sha256sum microservices-demo/release/kubernetes-manifests.yaml
# 预期：ae3c20181c051048e6a5cae51fa530681affa4043ba60ae95d4f39e1262f2744
python3 -m venv cloudlab/.state/venv
cloudlab/.state/venv/bin/pip install -r cloudlab/requirements.txt
cloudlab/.state/venv/bin/python -m unittest discover -s cloudlab/tests -v
```

该上游提交、v0.10.7镜像和manifest哈希来自[历史身份记录](environment.json)及本地实际核对；不要直接改用上游最新main。`vendor/`也未上传，Go通过已固定的 `go.mod/go.sum` 获取官方依赖。

创建个人配置（只写本机；模板内批准标志默认no）：

```bash
cp cloudlab/config/nodes.example.env cloudlab/config/nodes.env
chmod 600 cloudlab/config/nodes.env
```

编辑节点SSH目标为**自己的已授权CloudLab账号**加上表主机，内网IP用实际核验值；`SSH_KEY`指向自己的密钥，按实际情况填写SSH_CONFIG/SSH_KNOWN_HOSTS。到期时间先核对CloudLab当前页面。不要复用负责人的私钥、密码或kubeconfig，不要仅因模板可用就设置网络批准标志。

### 5.2 直接SSH只读检查（不依赖部署脚本）

先取得该实验的CloudLab Project/节点访问授权，把自己的公钥登记到自己的账号。密钥文件名以下仅作示例，按个人实际文件修改；主机身份按CloudLab可信信息核对：

```bash
read -r -p '自己的CloudLab用户名: ' TEAM_CLOUDLAB_USER
TEAM_CLOUDLAB_KEY="$HOME/.ssh/id_ed25519_cloudlab"
ssh-add "$TEAM_CLOUDLAB_KEY"
ssh -i "$TEAM_CLOUDLAB_KEY" "${TEAM_CLOUDLAB_USER}@c220g5-111325.wisc.cloudlab.us"
```

以下命令在 **node0 SSH会话中** 执行，只查询状态；需要账号具备已授权的 `sudo -n` 权限：

```bash
sudo -n kubectl --kubeconfig=/etc/kubernetes/admin.conf get nodes -o wide
sudo -n kubectl --kubeconfig=/etc/kubernetes/admin.conf get pods -A -o wide
sudo -n kubectl --kubeconfig=/etc/kubernetes/admin.conf cluster-info
sudo -n kubectl --kubeconfig=/etc/kubernetes/admin.conf -n boutique-cloudlab get deployments,pods,services
sudo -n kubectl --kubeconfig=/etc/kubernetes/admin.conf -n ax-system get deployments,statefulsets,pods
sudo -n kubectl --kubeconfig=/etc/kubernetes/admin.conf -n ate-workers get workerpools,pods -o wide
sudo -n kubectl --kubeconfig=/etc/kubernetes/admin.conf get pvc -A
sudo -n env KUBECONFIG=/etc/kubernetes/admin.conf /var/lib/cloudlab-colocation/agent-executor/bin/ax get tasks
sudo -n env KUBECONFIG=/etc/kubernetes/admin.conf /var/lib/cloudlab-colocation/agent-executor/bin/ax describe task cloudlab-smoke-cc896053
sudo -n env KUBECONFIG=/etc/kubernetes/admin.conf /var/lib/cloudlab-colocation/agent-executor/bin/ax describe task cloudlab-smoke-ecc932b3
```

不要执行 `kubectl get secret -o yaml` 或复制admin.conf。Task名称属于这次快照；实验若已更换，应回到归档证据而非把同名缺失当作历史失败。

本机离线查看已完成的运行时验证：

```bash
cat cloudlab/evidence/2026-11-28-restore/ax-task-node-evidence.json
cat cloudlab/evidence/2026-11-28-restore/ax-runtime-execution.txt
cat cloudlab/evidence/2026-11-28-restore/runtime-tasks-final.txt
cat cloudlab/evidence/2026-11-28-restore/ax-task-image.json
```

### 5.3 命令影响范围

| 类型 | 命令/动作 | 接手要求 |
|---|---|---|
| 只读远端 | 上述kubectl get/cluster-info、ax get/describe；00-check-nodes.sh | 查看状态；预检会写本机日志和网络基线，首次需先核对配置，不能用旧实验基线替换新实验 |
| 本机验证/离线分析 | unittest、Go适配器测试、analyze.py --summary | 不修改集群；分析会在本机创建新结果目录，不读已忽略raw时应显式传归档summary |
| 会修改集群 | deploy-cluster.sh及01–06；experiment.py deploy/smoke/run；verify-controls.py；AX tools/policy/storage/deploy/verify | 均需先与负责人协调；“verify”也可能创建探针/Task、挂起任务，并非全部只读 |
| 会改网络/占用实验资源 | netem.py run、run-pilot.py、batch.py run | 必须审查本次目标、规模与批准；不沿用旧实验的12轮批准 |

普通组员接手到只读检查即可。不要运行重置、删除Pod/Namespace/PVC、重建Secret/数据库、修改公网/DHCP/默认路由的命令。工具名不代表无副作用。

## 6. Task 7：下一阶段方案（未实现）

目标是基于AX跑通可复现的数据分析多Agent工作流。建议四个逻辑角色：Coordinator拆任务；SQL Agent产生查询；Analysis Agent执行分析；Report Agent汇总结论。SQL/Python在工具沙箱中执行，小型测试数据库提供固定数据。角色、AX Task、工具进程和物理worker不是同一个概念，需要分别记录其映射。

实施顺序：

1. **固定任务端到端**：先不用LLM，以固定输入/SQL/分析步骤串起四个AX Task。准备有Python/数据库客户端等依赖的digest固定镜像；复用同版runner volume。使用小型确定性SQLite或测试PostgreSQL数据，保留建表/导入脚本、输入问题、标准SQL、结果和预期报告。工具先只操作测试数据，不连接生产库。
2. **接真实LLM**：选模型和调用接口，配置Gateway/外网规则与Secret引用、预算及权限；不把Key写进Task的明文env/config。验证模型、网络、镜像和工作流错误处理后，再记录质量和时延。
3. **公开Text-to-SQL评测**：明确数据集版本、授权、标准答案、划分及执行正确率；保留失败样例，不能只演示成功案例。
4. **统一观测**：为每个Agent/工具记录输入输出、起止时间、执行时延、工具调用次数、传输字节、资源占用及正确率。明确是否计入冷启动、模型等待、重试和排队时间。

第一阶段最小交付：一套可重建测试数据、固定镜像清单、四角色工作流入口、一次完整报告及机器可读运行记录。验收为负责人协调后，从干净测试数据完成端到端运行，SQL/分析结果与标准答案一致；AX Task日志关联到真实worker/物理节点；退出后无意外活跃任务。固定脚本工作流通过不代表LLM多Agent已完成。本次交接不创建这些任务或修改集群。

## 7. Task 8：Agent协同放置研究（源码核查，未实现）

能力结论限定于 **AX v0.4.0-rc.1 + Substrate v1.0.0**。依据固定版本的官方schema和源码，不使用本机未固定的vendor/main作版本证明：

- [AX Profile schema](https://github.com/google/ax/blob/v0.4.0-rc.1/pkg/apis/v1alpha1/common.proto)、[TaskSpec](https://github.com/google/ax/blob/v0.4.0-rc.1/pkg/apis/v1alpha1/task.proto)、[Profile到模板的转换](https://github.com/google/ax/blob/v0.4.0-rc.1/internal/controller/profile.go)。
- [Substrate Actor/ActorTemplate worker_selector与资源约束](https://github.com/agent-substrate/substrate/blob/v1.0.0/api/ateapi/v1/ateapi.proto)、[WorkerPool模板](https://github.com/agent-substrate/substrate/blob/v1.0.0/api/infra/k8s/ate/v1/workerpool_types.go)。

| 能力 | 当前版本提供什么 | 本项目结论/后续工作 |
|---|---|---|
| 指定WorkerPool的物理节点 | Substrate WorkerPool template暴露nodeSelector、nodeAffinity、tolerations，由Kubernetes执行Pod调度 | 已用nodeSelector把两池分别固定node1/node2，证据充分；亲和性的其他组合尚未实测 |
| AX Task直接指定物理节点 | TaskSpec/Profile未暴露nodeName/nodeSelector/workerPool字段；Profile提供image、resources、ate_template | 不能给Task凭空加Kubernetes调度字段，也不能声称已有task级节点控制接口 |
| 按池限制Task候选位置 | Substrate ActorTemplate和Actor有worker_selector，按WorkerPool标签匹配；Actor选择与模板选择取AND，变更在下次Resume生效 | 源码具备能力。可先研究预建带selector的ActorTemplate，再由AX profile.ate_template引用；该路径尚未在本项目验证，不一定要先改AX |
| 多Task共置 | 同标签池可指向同一物理节点，再由Substrate容量约束分配 | 只有设计路径，没有已验证的共置试验。多个pool副本不能作为Task落点证明 |
| Agent与工具共置 | 同一Task内的工具天然共享沙箱；独立工具Pod可由Kubernetes限定节点 | 独立Agent与独立工具沙箱之间没有本项目已验证的共同放置策略，需要打通映射和接口 |
| 资源隔离与容量 | AX Profile CPU/内存limit→Substrate Actor资源预算；WorkerPool Pod requests/limits→Kubernetes容量；gVisor提供运行时隔离 | 已验证的任务各500m/512Mi，worker每池1Gi。两个512Mi任务加沙箱开销可能无法共置，实验前需审查容量，不能为凑结果静默改资源 |
| 同一Task跨节点迁移/在线协同优化 | 选择器与挂起/恢复提供潜在基础，不能推出当前已支持无损迁移或优化器 | 未验证、未实现；需独立检查持久化、状态恢复、目标约束及正确性 |

预建 `ate_template` 必须自己满足runner入口、readyz探针、workspace持久卷、信任包等AX契约；AX不会自动改写用户模板或自动注入runner volume。只有当原生模板/selector路径不能满足需求时，才设计AX→Substrate的放置参数透传或调度扩展；不要先把“待验证”写成“必须修改上游”。本次不实现这些接口。

后续对照为默认放置、人工共置、人工分散、拟研究的协同策略。先固定同一工作流、数据、镜像、资源限额及模型设置，再比较端到端时延、跨节点调用/字节、资源利用率和执行正确率；区分冷启动与稳态、排队与执行、LLM推理与通信。两个任务分别在两台worker成功，只证明双节点运行时能力，不证明共置收益、迁移或普遍性能规律。

## 8. 已知问题与风险

| 问题 | 已有处理/下一步 |
|---|---|
| 默认task-runner匿名403 | 保留三台拒绝响应；同版runner volume + BusyBox仅完成运行时验证。排查官方镜像访问或从同版本源码构建依赖齐全的可拉取镜像，并固定digest；不要把BusyBox设成完整Agent环境的默认替代 |
| 实际Agent依赖未完整验证 | 先准备Python/git/SQL客户端和模型依赖镜像，单独验证工具与Gateway，不直接复用空工作目录短测结论 |
| LLM工作流未完成 | 按Task7第一阶段先固定任务验收，再接模型；当前没有LLM正确率/性能数据 |
| Task级放置仍需验证 | 源码有selector/template路径，先小规模确认Task→Actor→WorkerPool→Pod→物理节点，再设计优化器 |
| CloudLab有效期 | 先核对实时页面；截图不是实时续期证明。负责人协调后再决定延期或新实验，不修改公网配置“恢复”旧地址 |
| local PV会随实验结束丢失 | Retain不等于备份。需在授权范围内导出必要结果和测试数据；不要把Secret/数据库密码打包交接 |
| 正式Task7/8性能实验未开展 | 当前不报告显著性、优化收益或迁移性能；拟定明确负载、重复次数、数据归属与资源预算后再批准运行 |
| 本机raw与缓存未上传 | GitHub提供可审查摘要和证据，不保证存在summary中列出的本机results路径；需要完整raw时联系负责人 |

## 9. 组员接手检查清单

- [ ] 已克隆正确仓库，切换开发分支并记录HEAD
- [ ] 已阅读本交接、progress和AX README，理解三组实验口径
- [ ] 已确认自己的CloudLab Project/节点权限与SSH密钥
- [ ] 已核对实时实验目标和有效期，未盲用旧主机或旧基线
- [ ] 已用只读命令检查Kubernetes、AX组件和挂起任务
- [ ] 已理解默认镜像403、BusyBox验证范围及持久化限制
- [ ] 已知道真实配置/raw/vendor不随GitHub克隆获取
- [ ] 已确定Task7固定数据和最小工作流的验收方法
- [ ] 已把Task8源码能力与实际落点验证分开
- [ ] 修改远端服务、资源、网络或启动实验前已与负责人协调

本次提交文件清单见 [HANDOFF_FILES.txt](HANDOFF_FILES.txt)。交接消息见 [HANDOFF_MESSAGE.md](HANDOFF_MESSAGE.md)。到此交接结束，不在本轮继续开发Task7/8。
