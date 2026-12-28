# E2 CPU 文本/视觉 Mock 接口兼容性

固定 Pillow12.0.0；同一个 CPU 沙箱和 Python HTTP 程序依次处理文本 JSON 与合成64×64图片 multipart。
验证图片预处理、上传、解析、结果均值及 SHA256；改换模拟请求 subject，清理前后检查十类受控残留。
不调用真实文本/视觉模型，不测模型质量，不加载 GPU 权重，不推广为 GPU 显存或推理引擎复用结论。

所有结果均来自六节点 CloudLab 的独立 E2 批次；Task 固定 node2、500m/512Mi、UID1000。0 次模型调用。

