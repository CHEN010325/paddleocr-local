# 项目总结

## 定位

本项目是 PaddleOCR Local 的工作台和代理层，负责上传、预览、任务持久化、模型调用和导出。Windows/Linux 的默认托管目录包含六个逻辑模型。macOS、CPU 和外部引擎有独立的部署配置，实际可选模型以 `/api/models` 为准。

## 运行架构

```text
Browser
  -> pandocr-web
     -> pandocr-controller
     -> pandocr-office-converter
     -> paddleocr-vl-api -> paddleocr-vlm-server
     -> paddleocr-ocr-api
     -> unlimited-ocr-api -> unlimited-ocr-sglang (optional)
     -> ovisocr2-api (OvisOCR3)
     -> hpd-parsing-api -> hpd-parsing-server
     -> navidc-ocr-api
```

服务职责：

- `pandocr-web`：提供前端页面、FastAPI 代理、本地任务持久化和结果格式整理。
- `pandocr-controller`：内部 token 鉴权的模型生命周期控制器，唯一挂载 Docker socket。
- `pandocr-office-converter`：非 root、只读运行的 LibreOffice 转换器。
- `paddleocr-vl-api`：官方 PaddleX 1.8 文档解析管线，使用 `PP-DocLayoutV4`。可选的 `/restructure-pages` 负责批内合表和标题整理。
- `paddleocr-vlm-server`：官方 VLLM 推理服务，模型为 `PaddleOCR-VL-1.8-0.9B`。
- `paddleocr-ocr-api`：PP-OCRv6 OCR 服务，默认模型为 `PP-OCRv6_medium`。
- 其他四个模型通过各自的适配器接入。托管模式按需启动当前模型，外部服务的生命周期由部署者管理。

## 核心接口

| 接口 | 方法 | 说明 |
| --- | --- | --- |
| `/` | GET | WebUI 首页 |
| `/api/models` | GET | 返回可用模型和代理入口 |
| `/api/model-runtime` | GET | 返回当前活跃模型、容器状态和切换状态 |
| `/api/model-runtime/switch` | POST | 切换活跃模型并按需启停模型容器 |
| `/api/parse` | POST | 通过 `modelId` 调用任一已启用模型的统一解析入口 |
| `/api/tasks` | GET | 返回本机持久化任务列表 |
| `/api/tasks/{task_id}` | PUT | 保存一个本地任务 |
| `/api/tasks/{task_id}` | DELETE | 删除一个本地任务 |
| `/api/tasks/{task_id}/clone-source/{target_task_id}` | POST | 在服务端本地复制源文件，供任务复用 |
| `/api/tasks` | DELETE | 清空本地任务历史 |
| `/api/convert/to-pdf` | POST | Office 文件转 PDF |
| `/api/paddleocr-vl-1.8` | POST | PaddleOCR-VL 文档解析代理接口 |
| `/api/pp-ocrv6` | POST | PP-OCRv6 OCR 代理接口 |
| `/api/unlimited-ocr` 与 `/api/unlimited-ocr/stream` | POST | Unlimited-OCR-2 普通和流式解析 |
| `/api/ovisocr3` | POST | OvisOCR3 自动文档解析 |
| `/api/hpd-parsing` | POST | HPD-Parsing 文档解析 |
| `/api/navidc-ocr` | POST | NaviDC-OCR 文档解析 |

## 前端处理流程

1. 上传图片、PDF 或 Office 文件。
2. Office 文件先请求 `/api/convert/to-pdf` 转成 PDF。
3. PDF 使用 PDF.js 生成预览，使用 PDF-lib 按页切分请求体。
4. 按服务目录选取解析入口。PaddleOCR-VL 1.8 默认每批 48 页，批内跨页表格与标题整理默认关闭。PP-OCRv6 由服务端再按最多 10 页切分。
5. 按页保存 JSON 和文件映射，校验返回页数。展示 Markdown、原文定位和 JSON。PP-OCRv6 提供文字校对层。
6. 使用 KaTeX 渲染数学公式。
7. 将 OCR 结果中的字面量 `\n`、`\r\n` 规范化为真实换行。
8. 导出 Markdown、JSON、图片、DOCX、XLSX 或可搜索 PDF。合表后的阅读结果与逐页搜索文字分别取数，见 [API 说明](api.md)。

## 关键配置

`env.txt` 用于 RTX 50 / Blackwell：

```text
API_IMAGE_TAG_SUFFIX=paddleocr3.8-nvidia-gpu-sm120-offline
VLM_BACKEND=vllm
VLM_IMAGE_TAG_SUFFIX=paddleocr3.8-nvidia-gpu-vllm0.19.0-offline
PADDLEOCR_VL_MODEL_NAME=PaddleOCR-VL-1.8-0.9B
PPOCR_V6_MODEL_NAME=PP-OCRv6_medium
PANDOCR_MODEL_CONTROL=docker
PANDOCR_ACTIVE_MODEL_ON_START=paddleocr-vl-1.8
PADDLE_REQUEST_TIMEOUT=3600
PANDOCR_MAX_CONCURRENT_OCR=1
PANDOCR_ENFORCE_ORIGIN_CHECK=1
```

`PADDLE_REQUEST_TIMEOUT` 建议保持较大值，大 PDF 按页处理时整体耗时仍可能较长。

## 主要文件

- `server.py`：FastAPI 后端。
- `static/app.js`：上传、队列、批处理、模型切换、OCR 调用和下载逻辑。
- `static/index.html`：页面结构和前端依赖。
- `static/style.css`：界面样式、表格和公式预览样式。
- `static/vendor/katex/`：本地 KaTeX 运行时资源。
- `data/tasks/`：本地任务数据目录，已加入 `.gitignore`。
- `Dockerfile`：Web 容器镜像。
- `docker-compose.yml`：工作台、内部服务和六模型的服务编排。
- `docker-compose.cpu.yml` 和 `docker-compose.cpu-office.yml`：PP-OCRv6 CPU 服务和可选的独立 Office 转换器。
- `ocr_pages.py`、`ocr_text_layer.py`、`exporters.py`：分页、搜索文字层和导出。
- `pipeline_config_vllm.yaml`：PaddleOCR-VL API pipeline 配置。

## 验证建议

代码检查和覆盖率见[贡献指南](CONTRIBUTING.md)，真实推理范围见[审查报告](docs/project-review-2026-12-23.md)。以下命令适用于已配置的 RTX 50 Docker 环境，会重新创建控制器和工作台容器。

```powershell
make check
node --check static/app.js
python -m py_compile server.py
$baseEnv = "env.txt"
$runtimeEnv = & .\scripts\prepare-runtime-env.ps1 -BaseEnvFile $baseEnv
docker compose --env-file $baseEnv --env-file $runtimeEnv config --quiet
docker compose --env-file $baseEnv --env-file $runtimeEnv build pandocr-web
docker compose --env-file $baseEnv --env-file $runtimeEnv up -d --no-deps --force-recreate pandocr-controller pandocr-web
curl http://localhost:8000/api/models
curl http://localhost:8000/api/model-runtime
curl http://localhost:8081/health
```

涉及前端预览时，额外检查：

- 公式是否生成 `.katex` 节点。
- 表格是否可横向滚动。
- OCR 文本中的字面量 `\n` 是否变成真实换行。
