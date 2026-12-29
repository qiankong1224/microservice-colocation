# P2：路由与动态 Agent 离线准备

本目录不包含模型 API 客户端和 AX 执行器。实际模型调用、AX Task 创建均为零。
运行环境为 Python3.14 + SQLGlot30.41.0；仅使用 Python 标准库执行 SQLite。

```bash
python3 -m venv cloudlab/.state/research-venv
cloudlab/.state/research-venv/bin/pip install -r cloudlab/research/requirements.txt
cloudlab/.state/research-venv/bin/python cloudlab/research/run_offline.py \
  --state cloudlab/.state/bird-mini-dev-local \
  --output cloudlab/results/p2-UNIQUE --download
```

输出目录必须不存在。已有通过哈希校验的数据可重复读取；复算时省略 `--download`，不访问网络。
初次下载会从锁定的官方 HF/GitHub 文件和 HF 链接的 Docker Hub 数据镜像获取公开数据，
仅提取 SQLite seed 与 PostgreSQL dump 数据层，不执行容器、不启动 PostgreSQL。
镜像没有 `latest`；本轮首次通过数据库标签确认载荷后，已将全部 index/manifest/config/载荷layer digest锁定在 `bird_oci_lock.json`。
当前脚本直接按index digest获取，并核对后续摘要，不再按可变标签选取镜像；标签仅作为来源记录。
私网实验配置和密钥文件不参与离线程序。

各模块：

|模块|作用及边界|
|---|---|
|bird_prepare.py / bird_download_lock.json|验证14份锁定文件；三方言各500题、11库；在线和标准SQL特征分开输出|
|bird_oci.py / database_inventory.py|仅下载数据库载荷，校验SHA256/实际SQLite表名；PG转储未恢复执行|
|bird_eval.py|官方strict EX函数的受限加载与4个比较口径检查；13题GT对自身的只读执行smoke，不是模型准确率|
|routing_features.py|在线仅问题/schema/角色/分支，标准SQL与难度标签不进入接口；表字段相关性为词面估计|
|routing_policies.py / routing_demo.py|七种选择接口；3500次模拟能力决策；无训练、无模型调用、无真实质量或价格|
|dynamic_dag.py|5/7/9/11/15角色生成；小规模精确枚举对照启发式；11/15容量为未部署假设|

数据采用 HF `5b256b5a9c17478f06ed6912612e9a14d17065c8`，版本 Mini-Dev1024；
官方EX源采用 GitHub `1c49a375e76c471e218564da3f4617513d33e371`。
当前每方言难度为8 simple、32 moderate、460 challenging，与旧文案不同，不修改标签。
同问题的三方言版本不是1500个独立任务；未来训练按数据库分组，三方言保持同组。
Mini-Dev整体已参与准备，后续论文还须留出新的独立最终测试集。

strict EX比较Python行集合，忽略行顺序和重复次数，保留列顺序，不采用浮点容差。
本项目增加只读URI、query_only、SQLite authorizer、语句/结果/时间和子进程资源限制；
限制触发必须单列错误，不能算作模型生成错误。执行匹配也不等于业务语义正确。
PostgreSQL镜像声明14.12，转储头亦含14.12；与E4实际17.12数据库属于不同用途和版本。

在线特征没有标准SQL/答案参数；难度启发式未经训练，IRT接口的能力参数明确为合成值。
verification-aware只选择后续校验模型，没有声称校验器必然修正错误。
动态DAG成本是说明算法的合成目标，未拟合E1结果；精确最优只针对该目标。
所有 `execution_allowed` 均为false，不因历史容量够用而自动接触已过期节点。

数据来源与许可：
[bird-bench/mini_dev](https://github.com/bird-bench/mini_dev)，
[birdsql/bird_mini_dev](https://huggingface.co/datasets/birdsql/bird_mini_dev)。
HF数据卡标为 [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/)。
公开的派生特征表注明原来源、版本及变换，并按同许可共享；数据库上游逐库许可未完整审计，数据库与题目全文保留本地，不上传Git。

可执行的模型能力观测字段由 `validate_observation` 固定，EX和语义标签分开，未知值用null；
真正的多模型能力矩阵采集、IRT拟合、真实视觉模型、动态实机扩容均未完成，也未在本轮授权付费执行。
