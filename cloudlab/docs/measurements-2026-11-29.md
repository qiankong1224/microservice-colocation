# 2026-11-29 独立测量：co-location 对 boutique 延迟的影响

实验：CloudLab `experiment1`（small-lan，3 台 c220g5，Ubuntu 22.04.2，K8s 1.37.1）。
方法：`netem` 在节点间注入 10 ms 附加 RTT 并标定（`RTT_VERIFIED=10`），locust 5 并发、
20 s 预热、120 s 测量、每个业务类 1 轮。两种布局各跑一轮，样本量 438–593，失败率全 0。

## 结果

| 业务类 | spread avg (ms) | colocate avg (ms) | 变化 | spread p95 | colocate p95 |
|---|---|---|---|---|---|
| BrowseProduct | 150.4 | 34.1 | **−77.3%** | 194.6 | 82.1 |
| ViewCart | 131.4 | 24.0 | **−81.7%** | 134.5 | 27.5 |
| Checkout | 411.9 | 167.8 | **−59.3%** | 453.9 | 262.4 |

2026-12-04核对实际CloudLab静态布局：跨节点RPC计数分别为12→0、11→0、34→8；原记录13/12/37误用了kind口径，已订正。Checkout仍有8次跨节点调用。单次独立重复不能据此排除偶然波动。

## 与 11-24 pilot（队友）的对照

| 业务类 | 本次 spread | 队友 spread | 偏差 | 本次 colocate | 队友 colocate |
|---|---|---|---|---|---|
| BrowseProduct | 150.4 | 147.6 | +1.9% | 34.1 | 49.8 |
| ViewCart | 131.4 | 132.5 | −0.9% | 24.0 | 23.5 |
| Checkout | 411.9 | 406.6 | +1.3% | 167.8 | 168.5 |

spread 基线在 2% 内复现；colocate 侧 ViewCart、Checkout 与队友差 <3%，
**BrowseProduct 偏差较大（34.1 vs 49.8，−31%）**，可能原因：单轮样本、
locust 与 frontend 同机时的 CPU 争抢程度不同。要下结论仍需多轮重复。

## 复现命令

```bash
cd ~/microservice-colocation/cloudlab/online-boutique
# 对照组
python3 experiment.py deploy --placement colocate && python3 experiment.py verify --placement colocate
python3 netem.py run --delay 10 -- bash /tmp/rc-inner.sh   # 内部循环三个业务类
# 实验组
python3 experiment.py deploy --placement spread && python3 experiment.py verify --placement spread
python3 netem.py run --delay 10 -- bash /tmp/rs.sh
```

原始证据：`cloudlab/results/boutique-run-{spread,colocate}-20261129T*`（被 .gitignore 忽略，
单独打包为 `cloudlab-results-20261129.tar.gz`）。
