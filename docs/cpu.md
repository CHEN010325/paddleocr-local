# CPU 部署

无需 NVIDIA 显卡、CUDA 或 NVIDIA Container Toolkit。CPU 入口使用 PP-OCRv6
文字识别，支持图片和 PDF、任务历史以及现有导出；不等同于 VL 模型的表格结构、
公式和复杂版面理解。Office 输入可以叠加独立转换服务。

## Docker（Windows / Linux x86-64）

安装并启动 Docker（Windows 使用 Linux containers），在项目根目录运行：

```sh
docker compose -f docker-compose.cpu.yml up -d --build --wait --wait-timeout 1200
```

打开 http://127.0.0.1:8000 。首次启动下载模型，需要联网；模型缓存在独立卷中。
这个文件是独立部署文件，不要和 GPU Compose 文件合并。没有 GPU 设备声明，
不挂载 Docker socket，不启动模型控制器。识别服务健康后才启动 WebUI。
端口被占用时设置 `PANDOCR_CPU_PORT=8001`。Web 默认仅绑定本机。

默认使用 PP-OCRv6 medium。处理大量普通文字时，可以设置 `PANDOCR_CPU_OCR_MODEL=small` 换成更快的小模型，
再执行上面的启动命令。官方在 Xeon 8350C 上测得每张图 2.05 秒降到 0.79 秒，识别准确率从 83.2% 降到 81.3%；
本项目的容器没有复测，请用自己的文档比较。

```sh
docker compose -f docker-compose.cpu.yml logs --tail 100 ocr
docker compose -f docker-compose.cpu.yml down
```

可以在环境中设置 `PANDOCR_API_TOKEN`、`PANDOCR_CORS_ORIGINS`、`PANDOCR_ALLOWED_HOSTS`、`PANDOCR_MAX_UPLOAD_MB`、`PADDLE_REQUEST_TIMEOUT` 和 `PANDOCR_DOCX_FORMULA_MODE`，含义见 [Docker 部署说明](../DOCKER_DEPLOY.md#常用设置)。放在反向代理后面时，`PANDOCR_CORS_ORIGINS` 填浏览器中的地址。

`down` 保留模型和任务卷。每批 1 页开始测试，大尺寸图片和预处理会增加耗时。
建议先用小文档测量速度与内存，再决定批量大小。

### 可选的 Office 输入

在项目根目录使用下面两个 Compose 文件。第二个文件仅引入内部 LibreOffice 服务，转换器不向宿主机发布端口。已有独立转换服务时，也可直接为基础部署设置 `PANDOCR_OFFICE_CONVERTER_URL`。

```sh
docker compose -f docker-compose.cpu.yml -f docker-compose.cpu-office.yml up -d --build --wait --wait-timeout 1200
python scripts/smoke-cpu.py --office
python -m scripts.ocr_smoke --model pp-ocrv6
docker compose -f docker-compose.cpu.yml -f docker-compose.cpu-office.yml down
```

验证客户端需要 `requirements.txt`。它会生成图片、双页 PDF 和仅末页有内容的 11 页 PDF，逐个检查页数、末页金额及脚注。`--office` 会额外并发转换两份同名、内容不同的 DOCX，并核对可编辑公式中的数字是否保留。修改端口后使用 `--url http://127.0.0.1:8001`，启用认证后用环境变量 `PANDOCR_API_TOKEN` 提供凭据。

容器默认导出可编辑的 Word 公式，独立 Python 入口默认导出图片。可为 Web 服务指定 `PANDOCR_DOCX_FORMULA_MODE=native` 或 `image`。自行安装 LibreOffice 时请一并安装 Math 组件。缺少该组件时，Writer 有可能成功输出仅保留公式编号的 PDF。

第二条验证命令检查中英混排、发票金额和双页表格各页的关键字。它可以在没有系统中文字体的环境中生成测试图。

Web、OCR 和转换器均使用只读根文件系统，禁用附加权限，通过 `/tmp` 提供临时写入空间。保留 `/app/data` 的任务卷和 `/root/.paddlex` 的模型缓存卷。仅 Office 转换器使用 UID 10001，Web 与 OCR 沿用原有卷的用户。已在 Linux x86-64 容器中分别用空卷和已有校对记录的卷验证。验收细节见[审查报告](project-review-2026-12-23.md)。

### 备份与恢复

任务保存在 Docker 卷 `pandocr-cpu_cpu-data` 中。先停止 Web，再把数据复制到当前目录的 `pandocr-backup`：

```sh
docker compose -f docker-compose.cpu.yml stop web
docker compose -f docker-compose.cpu.yml cp web:/app/data ./pandocr-backup
docker compose -f docker-compose.cpu.yml start web
```

恢复时同样先停止 Web，用 `docker compose -f docker-compose.cpu.yml cp ./pandocr-backup/. web:/app/data` 复制回去，再启动。`docker compose down -v` 会删除这个卷，请不要用它来升级。

## 独立 Python 环境

使用 Python 3.12，在独立虚拟环境安装模型服务，避免影响其他项目：

```sh
python -m venv .venv-cpu
# Windows: .venv-cpu\Scripts\activate
# Linux: source .venv-cpu/bin/activate
python -m pip install paddlepaddle==3.3.0 -i https://www.paddlepaddle.org.cn/packages/stable/cpu/
python -m pip install -r requirements-paddle-serving.txt
python -m pip check
paddlex --serve --pipeline pipeline_config_ocr_cpu.yaml --device cpu --host 127.0.0.1 --port 8082
```

另开终端，在已安装 `requirements.txt` 的 WebUI 环境中启动：

```powershell
$env:PANDOCR_MODEL_CONTROL = 'none'
$env:PANDOCR_MODEL_CATALOG = 'pp-ocrv6'
$env:PADDLE_OCR_SERVICE_URL = 'http://127.0.0.1:8082/ocr'
python server.py
```

Linux 使用同名 `export NAME=value` 环境变量。

CPU 专用配置显式使用 `run_mode: paddle`，避开 Paddle 3.3.0 的 oneDNN/PIR
算子转换故障。不要只设 `FLAGS_use_mkldnn=0`：推理引擎配置仍可能启用 oneDNN。
背景见 [Paddle 上游问题 #77340](https://github.com/PaddlePaddle/Paddle/issues/77340)。

### 在 CPU 上验证 PaddleOCR-VL 1.8

下列步骤适合小样本兼容性检查。模型首次启动和可选的文档后处理都可能下载权重，整份 PDF 的处理时间明显长于 PP-OCRv6。在上面安装了 PaddlePaddle 3.3.0 的独立模型环境内执行，端口 `8081` 可按需修改。

```sh
python -m pip install "paddleocr[doc-parser]==3.8.0" -r requirements-paddle-serving.txt
python -m pip check
paddlex --serve --pipeline PaddleOCR-VL-1.8 --device cpu --host 127.0.0.1 --port 8081
```

在另一个已安装 `requirements.txt` 的终端启动 Web 服务。

```powershell
$env:PANDOCR_MODEL_CONTROL = 'none'
$env:PANDOCR_MODEL_CATALOG = 'paddleocr-vl-1.8'
$env:PADDLE_SERVICE_URL = 'http://127.0.0.1:8081/layout-parsing'
python server.py
```

等待模型端口的 `/health` 就绪，再用 Web 环境执行 `python scripts/smoke-cpu.py --model paddleocr-vl-1.8`。除了前面的三个样例，还会开启批内跨页整理，核对双页表格的 7 行、3 列和全部 21 个单元格，并确认原始页的 `Alpha` 与 `Zeta` 各自留在正确页。默认 CPU Compose 仍只启动 PP-OCRv6。

详见[项目审查报告](project-review-2026-12-23.md)和[历史验收记录](issue-validation.md)。
