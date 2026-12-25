# 快速开始

`README.md` 只列最常用的入口，这一页补充各平台的部署、升级和排错步骤。端口、环境变量、备份等细节见 [Docker 部署说明](DOCKER_DEPLOY.md)。

| 环境 | 入口 |
| --- | --- |
| Windows + NVIDIA | `.\windows-one-click.bat` |
| Linux + NVIDIA | `bash build.sh`，然后 `bash deploy.sh` |
| macOS Apple Silicon | `./macos-one-click.command` |
| 没有 NVIDIA 显卡的 Windows / Linux | [CPU 部署](docs/cpu.md) |
| 已有模型服务（本机或远程） | [API 引擎接入](docs/external-engines.md) |

部署前先看环境是否满足要求。下面两条命令都不会改动系统：

```powershell
.\windows-one-click.bat -DryRun
```

```bash
make doctor
```

## Windows + NVIDIA

需要 NVIDIA 驱动，以及使用 Linux containers 的 Docker Desktop。

```powershell
.\windows-one-click.bat
```

脚本让你选择一个模型，按显卡选择镜像，再拉取或构建它需要的部分，最后打开 WebUI。也可以直接指定：

```powershell
.\windows-one-click.bat -Model hpd-parsing
.\windows-one-click.bat -Model navidc-ocr -GpuId 1
```

- 模型 ID：`paddleocr-vl-1.8`、`pp-ocrv6`、`unlimited-ocr`、`ovisocr3`、`hpd-parsing`、`navidc-ocr`。
- `-GpuId` 省略时，脚本选择能运行该模型的显卡。
- WebUI 的模型列表始终包含六个模型，未部署的显示为待部署。
- Unlimited-OCR-2 和 OvisOCR3 另有独立入口 `.\unlimited-ocr2-one-click.bat` 和 `.\ovisocr3-one-click.bat`，说明见 [Unlimited-OCR-2](docs/unlimited-ocr.md) 和 [OvisOCR3](OVISOCR3_DEPLOY.md)。

脚本会启动已安装的 Docker Desktop 并等待引擎就绪。若本次启动日志明确出现 `userAnalyticsOtlpHttp.sock` 残留错误，它会结束当前会话内已核实安装路径的 Docker Desktop 进程，只移除该 socket，然后重试一次，不会清理镜像、容器、卷、模型缓存或项目数据。Docker 已正常运行时不重启；远程 context 和其他错误不自动处理。实测见[验收记录](docs/windows-docker-recovery-validation.md)。

## Linux + NVIDIA

需要 NVIDIA 驱动、Docker Engine、Compose 2.32.2 或更新版本，以及 NVIDIA Container Toolkit。

```bash
make doctor
bash build.sh
bash deploy.sh
```

两个脚本按显卡架构在 `env.txt`（RTX 50 / Blackwell）和 `env.docker`（RTX 30/40 等）之间选择，不需要复制或覆盖文件。使用自己的设置文件时，把路径作为参数传入：

```bash
bash build.sh my.env
bash deploy.sh my.env
```

首次部署默认准备 PaddleOCR-VL 1.8、PP-OCRv6 和 NaviDC-OCR，启动 `PANDOCR_ACTIVE_MODEL_ON_START` 指定的一个。其他模型可在 WebUI 中部署。

## macOS Apple Silicon

```bash
./macos-one-click.command
```

脚本让你选择一个模型，只安装并启动它。也可以直接指定，或只查看将要执行的操作：

```bash
./macos-one-click.command --model ovisocr3
./macos-one-click.command --model ovisocr3 --dry-run
```

- 模型 ID：`paddleocr-vl-1.8`、`pp-ocrv6`、`unlimited-ocr`、`ovisocr3`、`hpd-parsing`。
- WebUI 和控制器使用独立环境 `.venv-web-macos`，各模型有自己的环境，互不影响。
- 重复运行是安全的：没有变化的服务继续运行，设置或代码变过的服务才会重启。
- `--force-setup` 重新创建所选模型的环境。
- 端口被其他程序占用时，脚本会指出端口和对应的设置名，不会关闭那个程序。

其他命令：

```bash
make mac-up MODEL=ovisocr3
make mac-test MODEL=ovisocr3
make mac-logs
make mac-down
```

PaddleOCR-VL 的 MLX-VLM 提速模式先运行一次 `make mac-setup-mlx`，之后用 `make mac-up-mlx` 启动。日志在 `logs/`，上一次运行的日志保留为 `.log.1`。

## 查看状态、日志和停止

| 操作 | Windows | Linux |
| --- | --- | --- |
| 检查 WebUI 和模型 | `.\test-connection.bat` | `bash test-connection.sh` |
| 查看日志 | `scripts\compose.bat logs -f pandocr-web` | `bash scripts/compose.sh logs -f pandocr-web` |
| 停止并移除容器 | `scripts\compose.bat down` | `bash scripts/compose.sh down` |

`compose` 脚本后面可以跟任意 `docker compose` 参数，它会自动带上当前部署使用的设置文件。请不要直接运行 `docker compose up`：那样会同时创建并启动全部服务，也没有控制器令牌。

## 升级

先更新代码，再按原来的部署方式执行：

| 部署方式 | 升级命令 |
| --- | --- |
| Windows 一键部署 | 带上原来的 `-Model` 和 `-GpuId` 重新运行一键脚本；或依次运行 `.\build.bat` 和 `.\deploy.bat`，沿用现有的模型和设置 |
| Linux | `bash build.sh`，然后 `bash deploy.sh` |
| CPU | 重新运行 [CPU 部署](docs/cpu.md)的 `up` 命令 |
| macOS | 重新运行 `./macos-one-click.command` |

任务数据和模型缓存都保存在项目文件夹中，升级不会删除它们。备份方法见 [Docker 部署说明](DOCKER_DEPLOY.md#备份与恢复)。

## 选择模型

WebUI 会读取显卡的总显存和空闲显存，标出可以运行的模型。下表是启动下限，不是性能保证，长页面和高分辨率输入建议 12～16 GB。

| 模型 | 预检下限 | 显存紧张时 |
| --- | ---: | --- |
| PaddleOCR-VL 1.8 | 11264 MiB（12 GB 级别） | 保留 `PANDOCR_VLLM_RESERVE_MIB=6144`，减小每批页数 |
| PP-OCRv6 | 4096 MiB | 保留 `PANDOCR_MAX_CONCURRENT_OCR=1` |
| Unlimited-OCR-2 | 11264 MiB，Ampere（sm80）或更新架构 | 12 GB 使用 Transformers，见[硬件档位](docs/unlimited-ocr.md) |
| OvisOCR3 | 7680 MiB | `OVISOCR3_KV_CACHE_MEMORY_MB=256`、`OVISOCR3_MAX_TOKENS=4096` |
| HPD-Parsing | 7680 MiB，驱动支持 CUDA 12.8+ | `HPD_PARSING_GPU_MEMORY_TARGET_MIB=6144`、`HPD_PARSING_MAX_MODEL_LEN=12288`、`HPD_PARSING_MAX_TOKENS=4096` |
| NaviDC-OCR | 7680 MiB | `NAVIDC_OCR_MAX_TOKENS=2048`、`NAVIDC_OCR_MAX_RENDER_PIXELS=40000000` |

任意时刻只有当前选择的一个模型占用显存。切换时，控制器先停止旧模型，确认显存已释放，再启动新模型。

## 使用

打开 <http://localhost:8000>。

- 图片直接提交。Office 文件先转换成 PDF。
- PDF 按批提交，每批页数可在解析设置中调整，并受所选模型单次请求的页数上限约束。失败时以批为单位重试，已完成的批次不会重跑。批次越大越快，但一次失败需要重跑的页也越多。
- 解析完成后可以校对文字，并导出 DOCX、可搜索 PDF、单文件 HTML、Markdown、JSON 和 CSV / XLSX。
- 任务保存在本机 `data/tasks/`，在侧边栏删除任务会同时删除这些文件。

## 常见问题

### 拉取镜像时出现 `pandocr-web:latest` 403

`pandocr-*` 镜像由项目源码在本机构建，不在 Docker Hub 上。请用一键脚本或 `build` 脚本，不要运行 `docker compose pull`。如果 403 出现在其他镜像上，检查 Docker 的 registry mirror 设置，移除或更换返回 403 的镜像源。

### 模型启动失败

WebUI 顶部会显示原因和对应容器的日志尾部。也可以直接查看：

```powershell
scripts\compose.bat logs --tail=200 paddleocr-vlm-server
```

- 首次启动需要加载模型，可能要 10～15 分钟。
- 提示显存不足时，先关闭占用显卡的程序，或在设置文件中把 `PANDOCR_GPU_DEVICE_ID` 改成另一张显卡的编号。
- PaddleOCR-VL 需要 12 GB 级别的显卡，8 GB 显卡会在启动前被拦截，并推荐其他模型。

### 端口被占用

在设置文件中修改端口，然后重新部署。不需要改 `docker-compose.yml`：

```dotenv
PANDOCR_WEB_PORT=18000
```

各模型的端口变量见[端口](DOCKER_DEPLOY.md#端口)。

### 识别请求超时

在设置文件中调大 `PADDLE_REQUEST_TIMEOUT`（秒，默认 3600），然后重新部署，或在解析设置中减小每批页数。
