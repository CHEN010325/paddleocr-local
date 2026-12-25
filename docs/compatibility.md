# 硬件兼容表

这张表区分“项目预检下限”和“社区真实报告”。预检下限只表示允许尝试启动，不是速度或长文档稳定性保证。

## 项目预检参考

| 模型 | 参考下限 | 推荐配置 | CPU / Apple Silicon |
| --- | ---: | ---: | --- |
| PaddleOCR-VL 1.8 | NVIDIA 11,264 MiB | 12～16 GB+ | 支持 Apple Silicon MLX 入口，原生 CPU 可做[小样本验收](cpu.md) |
| PP-OCRv6 | GPU 路径 NVIDIA 4,096 MiB | GPU 4 GB+；CPU 按文档测量内存 | 独立 CPU Compose 与 Python 路径，见 [部署说明](cpu.md) |
| Unlimited-OCR-2 | 自动部署要求 sm80+、11,264 MiB | 12 GB 用 Transformers，16 GB+ 可用 SGLang | 提供实验性 macOS 独立环境，见[限制](unlimited-ocr.md) |
| OvisOCR3 | NVIDIA 7,680 MiB | 8～16 GB+ | Apple Silicon 默认 MLX |
| HPD-Parsing | NVIDIA 7,680 MiB | 12 GB+ | Apple Silicon 一键入口支持实验性 Transformers/MPS 路径 |
| NaviDC-OCR | NVIDIA 7,680 MiB | 12 GB+ | CUDA / vLLM 异步（默认；可选 Transformers）；模型权重约 1.2B BF16。可用显存不足约 10 GB 时，图片上限自动降为 640 万像素 |

长页面、高 DPI 图片、大批页数和较高 `max_tokens` 会增加显存。8 GB 设备优先使用每批 1 页和低显存参数。

## 已知验证信息

| 平台 | 模型 | 状态 | 说明 | 来源 |
| --- | --- | --- | --- | --- |
| RTX 4070 Laptop 8 GB / Ubuntu 24 | PaddleOCR-VL 1.6 | 不满足当前预检 | 推荐 PP-OCRv6 或 8 GB 适配模型 | Issue #7 |
| Apple M1/M2/M3/M4 | OvisOCR3 | 提供 MLX 路径 | 仍需更多芯片/内存/速度报告 | 项目安装脚本 |
| RTX 30/40 | 六模型目录 | 提供 Docker 路径 | 按模型显存和驱动要求选择 | `env.docker` |
| RTX 50 / Blackwell | 六模型目录 | 提供 SM120 路径 | 使用 `env.txt` | `env.txt` |
| Windows x86-64 / Linux Docker | PP-OCRv6 CPU | 历史实测 | 图片、双页 PDF、空模型卷首次部署 | [验收记录](issue-validation.md) |
| Windows x86-64 / Linux Docker | PP-OCRv6 CPU 与 Office | 本轮实测 | 空卷首次部署、已有任务重建、11 页 PDF、同名 DOCX 并发、可编辑公式转 PDF、中文校对及导出 | [审查报告](project-review-2026-12-23.md) |
| RTX 5070 Ti 16 GB / Windows Docker Desktop | 六个模型，Unlimited-OCR-2 含 SGLang 与 Transformers 后端 | 2026-12-25 实测 | 构建镜像、首次启动、切换与异常恢复；识别论文、中文文档和照片，PaddleOCR-VL 1.8 另测 133 页 PDF | `env.txt` |
| RTX 5070 Ti 16 GB / Linux Docker | PaddleOCR-VL 1.6 | 历史实测 | 独立 API 经 WebUI 图片与双页 PDF | [验收记录](issue-validation.md) |
| Windows x86-64 / 原生 CPU | PaddleOCR-VL 1.8、PP-OCRv6 | 真实推理通过 | 图片、双页、11 页 PDF，校验末页金额和脚注 | [审查报告](project-review-2026-12-23.md) |
| Windows / TITAN V 12 GB | OvisOCR3、HPD-Parsing、NaviDC-OCR、Unlimited-OCR-2 | 原生 FP16 适配测试通过 | CUDA 12.6 单独环境，限指定样本及后端。Docker 自动部署仍按各自硬件下限预检 | [审查报告](project-review-2026-12-23.md) |

没有社区报告的组合不会被标记为“已实测”。

## 提交兼容性结果

请新建 Hardware Report Issue，并提供以下内容：

```text
项目版本/Commit:
系统与架构:
GPU/芯片:
显存/统一内存:
驱动、CUDA、Docker 版本:
模型与后端:
文档类型和页数（不要上传敏感文件）:
是否启动成功:
首次结果耗时:
峰值显存（如可获得）:
必要的脱敏日志:
```

维护者确认信息完整后会把结果加入表格。
