# 快速开始

默认中文 `README.md` 只保留最常用的一键部署入口；本页提供 Windows/NVIDIA、macOS Apple Silicon 和手动 Docker 的补充步骤。

macOS 可先运行统一诊断：

```bash
make doctor
```

Windows 可直接使用一键脚本的预检模式：

```powershell
.\windows-one-click.bat -DryRun
```

正常启动时，Windows 一键脚本会自动启动已安装的 Docker Desktop 并等待引擎就绪。
若本次启动日志明确出现 OTel `userAnalyticsOtlpHttp.sock` 残留错误，会结束当前会话内
已核实安装路径的 Docker Desktop 进程，通过 Docker 的 WSL 发行版只移除该 socket，
然后重试一次。该流程不会清理镜像、容器、卷、模型缓存或项目数据；不执行恢复出厂设置。
Docker 已正常运行时不重启；远程 context、其他错误、普通同名文件及重复故障均不自动清理。
`-DryRun` 不启动或修复 Docker。该恢复逻辑由原有入口和 Unlimited-OCR-2 独立入口共享。
真实重启、socket 恢复及数据保全的实测见[验收记录](docs/windows-docker-recovery-validation.md)。

## OvisOCR3

Windows 运行 `.\ovisocr3-one-click.bat`，macOS 运行 `./macos-ovisocr3-one-click.command`。第三代替换原 OvisOCR2 默认模型，旧入口继续兼容。详见 [部署说明](OVISOCR3_DEPLOY.md)。

## 选择部署方式

Unlimited-OCR-2 提供独立的 Windows/NVIDIA 命令，自动检查硬件并选择后端、上下文与每批页数：

```powershell
.\unlimited-ocr2-one-click.bat
```

如需 Transformers，加 `-Backend transformers`。首次使用需要 NVIDIA 驱动与 Docker Desktop，
脚本会构建运行环境、下载权重并打开 WebUI。其他模型的一键部署入口保持原样。
配置、资源边界与后端切换见 [Unlimited-OCR-2 使用说明](docs/unlimited-ocr.md)。

无 NVIDIA 显卡的 Windows/Linux 用户可先使用 [CPU 部署](docs/cpu.md)：

```sh
docker compose -f docker-compose.cpu.yml up -d --build --wait --wait-timeout 1200
```

独立模型服务（本地或远程）可使用 [API 引擎接入](docs/external-engines.md)。
Unlimited-OCR-2 双后端部署参见 [使用说明](docs/unlimited-ocr.md)。

## macOS Apple Silicon 部署步骤

Apple M1/M2/M3/M4 一键部署：

```bash
./macos-one-click.command
```

脚本会像 Windows 版本一样提示选择一个模型，只安装并启动所选模型：

```bash
./macos-one-click.command --model paddleocr-vl-1.8
./macos-one-click.command --model pp-ocrv6
./macos-one-click.command --model ovisocr2
```

模型控制器与 WebUI 使用所选模型的虚拟环境，支持现有虚拟环境路径覆盖。
一键脚本仅在控制器通过带令牌的健康检查后启动模型服务和 WebUI。
控制器退出或健康检查超时时，脚本停止并显示 `logs/macos-controller.log` 尾部。

只检查选择和参数，不安装或启动：

```bash
./macos-one-click.command --model ovisocr2 --dry-run
```

或：

```bash
make mac-one-click
```

手动 native 模式：

```bash
make mac-setup
make mac-up
```

```bash
make mac-test
make mac-down
```

MLX-VLM 提速模式：

```bash
make mac-setup-mlx
make mac-down
make mac-up-mlx
make mac-test-mlx
```

NVIDIA 用户继续使用下面的 Docker 流程。

## Windows NVIDIA 一键部署（推荐）

在 Windows + NVIDIA Docker 环境下，推荐直接运行：

```powershell
.\windows-one-click.bat
```

默认产品线和 WebUI 模型目录包含 `PaddleOCR-VL 1.8`、`PP-OCRv6`、`Unlimited-OCR-2`、`OvisOCR3`、`HPD-Parsing` 和 `NaviDC-OCR` 六个模型。脚本只拉取或构建选中模型的对应服务、WebUI 及两个隔离支持服务。Unlimited-OCR-2 已替换第一代并进入默认目录，支持 Transformers / SGLang 双后端；详见[部署说明](docs/unlimited-ocr.md)。随后由 `pandocr-controller` 只启动选择的模型，并通过 `/api/model-runtime` 等待它进入 ready。用户切换模型时，控制器先完整停止旧模型并确认显存释放，再启动新模型，保证任意时刻显存只驻留当前选择的一个逻辑模型。

只做预检、不启动服务：

```powershell
.\windows-one-click.bat -DryRun
```

多卡机器指定 GPU：

```powershell
.\windows-one-click.bat -GpuId 1
```

直接指定 HPD-Parsing 或 NaviDC-OCR：

```powershell
.\windows-one-click.bat -Model hpd-parsing
.\windows-one-click.bat -Model navidc-ocr
```

HPD-Parsing 官方 vLLM 运行时要求 NVIDIA GPU、Linux x86-64 容器和支持 CUDA 12.8+ 的驱动。Apple Silicon 可用 `./macos-one-click.command --model hpd-parsing` 试用独立的 Transformers/MPS 适配，当前仍需真机验收。
默认部署会自动把 vLLM 显存预算控制在约 6.5 GiB，建议至少使用 8 GiB 显卡；如需手动调整，可设置 `HPD_PARSING_GPU_MEMORY_TARGET_MIB`，或用 `HPD_PARSING_GPU_MEMORY_UTILIZATION` 覆盖自动比例。
NaviDC-OCR 默认使用官方 NaviOCRClient 的 `vllm-async-engine` 后端；如需切换为兼容的 Transformers 路径，可在 `env.txt` / `env.docker` 中设置 `NAVIDC_OCR_BACKEND=transformers`（两种路径都要求 NVIDIA GPU）。

## 手动 Docker 流程

### 1. 检查环境

```powershell
docker --version
nvidia-smi
```

根据 `nvidia-smi` 看到的显卡型号选择环境文件：

| 显卡 | 使用的环境文件 | 说明 |
| --- | --- | --- |
| RTX 30 系列 | `env.docker` | 使用普通 NVIDIA GPU 离线镜像 |
| RTX 40 系列 | `env.docker` | 使用普通 NVIDIA GPU 离线镜像 |
| RTX 50 系列 / Blackwell | `env.txt` | 使用 SM120 / Blackwell 专用离线镜像 |

WebUI 会在模型启动前通过一个短生命周期的 `nvidia-smi` 容器读取所选 GPU 的总显存和空闲显存，并显示“可运行模型”和当前模型的低显存参数。PaddleOCR 官方目前给出的最低成功运行配置是 RTX 3060 12 GB，因此 PaddleOCR-VL 使用 12 GB 级别的预检下限；RTX 4070 Laptop 8 GB 会在启动前被明确拦截并推荐 PP-OCRv6，而不是进入容器后只显示“模型启动失败”。参见 [PaddleOCR-VL 推理部署高频问题](https://github.com/PaddlePaddle/PaddleOCR/discussions/16822)。

| 模型 | 项目预检下限 | 低显存建议 |
| --- | ---: | --- |
| PaddleOCR-VL 1.8 | 11264 MiB（12 GB 级别） | 先保留默认并发 1、`PANDOCR_VLLM_RESERVE_MIB=6144`，缩小每批页数 |
| PP-OCRv6 | 4096 MiB | `PANDOCR_MAX_CONCURRENT_OCR=1` |
| Unlimited-OCR-2 | 自动入口要求 sm80+、11264 MiB | 12 GB 使用 Transformers，见[硬件档位](docs/unlimited-ocr.md) |
| OvisOCR3 | 7680 MiB | `OVISOCR2_KV_CACHE_MEMORY_MB=256`、`OVISOCR2_MAX_TOKENS=4096` |
| HPD-Parsing | 7680 MiB | `HPD_PARSING_GPU_MEMORY_TARGET_MIB=6144`、`HPD_PARSING_MAX_MODEL_LEN=8192`、`HPD_PARSING_MAX_TOKENS=4096` |
| NaviDC-OCR | 7680 MiB | 默认 `NAVIDC_OCR_BACKEND=vllm-async-engine`；可设 `NAVIDC_OCR_MAX_TOKENS=2048`、`NAVIDC_OCR_MAX_RENDER_PIXELS=40000000` |

这些是启动兼容性下限，不是性能保证；长页面和高分辨率输入仍建议 12–16 GB。页面显示的“当前空闲”低于预算时，先关闭其他 GPU 进程。

下面命令以 RTX 50 系列的 `env.txt` 为例。RTX 30/40 系列用户请把命令里的 `env.txt` 换成 `env.docker`。

### 2. 拉取并构建

```powershell
$baseEnv = "env.txt"
$runtimeEnv = & .\scripts\prepare-runtime-env.ps1 -BaseEnvFile $baseEnv
docker compose --env-file $baseEnv --env-file $runtimeEnv --profile paddleocr-vl pull paddleocr-vlm-server paddleocr-vl-api
docker compose --env-file $baseEnv --env-file $runtimeEnv --profile pp-ocrv6 build paddleocr-ocr-api pandocr-web pandocr-office-converter
```

`pandocr-web` 提供 WebUI 和 FastAPI 代理，`pandocr-office-converter` 负责 Office 转 PDF，`pandocr-controller` 负责模型切换；PaddleOCR-VL 由官方 `paddleocr-vl-api` 和 `paddleocr-vlm-server` 镜像提供，PP-OCRv6 由本地 `paddleocr-ocr-api` 镜像提供。

### 3. 启动服务

```powershell
docker compose --env-file $baseEnv --env-file $runtimeEnv --profile paddleocr-vl --profile pp-ocrv6 up -d --no-start --force-recreate pandocr-controller pandocr-office-converter pandocr-web paddleocr-vlm-server paddleocr-vl-api paddleocr-ocr-api
docker compose --env-file $baseEnv --env-file $runtimeEnv --profile paddleocr-vl --profile pp-ocrv6 start pandocr-controller pandocr-office-converter pandocr-web
```

`prepare-runtime-env.ps1` 只把随机 controller token 写入已忽略的 `tmp/pandocr-runtime.env`，不会把密钥写入可跟踪的 `env.txt` / `env.docker`。后续即使换一个 PowerShell 窗口或只重建 Web/控制器，也必须重新执行 helper 并同时传入两个 `--env-file`；helper 会复用原 token，并拒绝空值、占位值或与已持久 token 不同的进程环境变量。

第一条启动命令只创建两个核心模型的待机容器，不启动模型；控制器启动后才按 `PANDOCR_ACTIVE_MODEL_ON_START` 加载一个模型。不要改成无 profile、无服务白名单的裸 `docker compose up`。首次启动默认模型会加载权重，可能需要几分钟。切到 `PP-OCRv6` 时，WebUI 会先完整停止 VL 相关容器并确认显存释放，再启动 PP-OCRv6 容器；两者不会并行驻留显存。

### 4. 验证

```powershell
docker compose --env-file $baseEnv --env-file $runtimeEnv --profile "*" ps
curl http://localhost:8000/api/models
curl http://localhost:8000/api/model-runtime
curl http://localhost:8081/health
./test-connection.sh env.txt
```

实际容器数量取决于已部署模型和启用的 Compose profile。单 GPU 环境中，`pandocr-web`、两个隔离支持服务与当前活跃模型处于 running/healthy，其他已创建模型必须处于 created/exited/stopped，不占用显存。可能出现的模型服务包括：

- `paddleocr-vlm-server`
- `paddleocr-vl-api`
- `paddleocr-ocr-api`
- `ovisocr2-api`
- `hpd-parsing-server`
- `hpd-parsing-api`
- `navidc-ocr-api`
- `pandocr-web`

默认 GPU 部署的 `/api/models` 包含 `paddleocr-vl-1.8`、`pp-ocrv6`、`unlimited-ocr`、`ovisocr2`、`hpd-parsing` 和 `navidc-ocr`。未部署模型会显示为待部署。`/api/model-runtime` 返回当前活跃模型和每个模型的运行状态。

模型健康检查端口：

- PaddleOCR-VL: http://localhost:8081/health
- PP-OCRv6: http://localhost:8082/health
- Unlimited-OCR-2: http://localhost:8083/health
- OvisOCR3: http://localhost:8084/health
- HPD-Parsing: http://localhost:8085/health
- NaviDC-OCR: http://localhost:8086/health

### 5. 使用

打开 http://localhost:8000。

- 图片会直接作为图片请求提交。
- PDF 会按页提交，任务完成后会保留每页原始 JSON，方便和官方在线结果核对。
- PPT/PPTX/DOC/DOCX 会先由 `pandocr-office-converter` 调 LibreOffice 转 PDF，再进入 PDF 流程。
- 结果区会渲染 Markdown、表格和 KaTeX 公式，并保留 Windows 路径和 LaTeX 中有意义的反斜杠。
- 失败时可只重试失败批次；完成后可导出 DOCX、可搜索 PDF、离线 HTML、Markdown / JSON 和 CSV / XLSX。
- 历史任务会保存到本机 `data/tasks/`，侧边栏删除按钮会同时删除对应本地记录。

## 常见问题

### 拉取镜像时出现 `pandocr-web:latest` 403

如果日志里出现类似：

```text
failed to resolve reference "docker.io/library/pandocr-web:latest"
unexpected status ... docker.m.daocloud.io ... 403 Forbidden
```

说明 Docker 正在尝试从远端仓库拉取 `pandocr-web:latest`。这个镜像应该在本机从项目源码构建，不需要从 Docker Hub 拉取。请先更新到最新代码，然后使用：

```powershell
$baseEnv = "env.txt"
$runtimeEnv = & .\scripts\prepare-runtime-env.ps1 -BaseEnvFile $baseEnv
docker compose --env-file $baseEnv --env-file $runtimeEnv --profile paddleocr-vl pull paddleocr-vlm-server paddleocr-vl-api
docker compose --env-file $baseEnv --env-file $runtimeEnv --profile pp-ocrv6 build paddleocr-ocr-api pandocr-web pandocr-office-converter
docker compose --env-file $baseEnv --env-file $runtimeEnv --profile paddleocr-vl --profile pp-ocrv6 up -d --no-start --force-recreate pandocr-controller pandocr-office-converter pandocr-web paddleocr-vlm-server paddleocr-vl-api paddleocr-ocr-api
docker compose --env-file $baseEnv --env-file $runtimeEnv --profile paddleocr-vl --profile pp-ocrv6 start pandocr-controller pandocr-office-converter pandocr-web
```

不要单独执行旧版本文档里的 `docker compose --env-file env.txt pull`。如果 403 出现在其他 Docker Hub 镜像上，再检查 Docker Desktop 的 registry mirror 配置，移除或更换返回 403 的 `docker.m.daocloud.io` 镜像源。

### `paddleocr-vlm-server is unhealthy`

`paddleocr-vlm-server` 是最底层的 VLM 推理服务。它没有健康起来时，后面的 `paddleocr-vl-api` 和 `pandocr-web` 都会被依赖关系卡住。先看它自己的日志：

```powershell
$baseEnv = "env.txt"
$runtimeEnv = & .\scripts\prepare-runtime-env.ps1 -BaseEnvFile $baseEnv
docker compose --env-file $baseEnv --env-file $runtimeEnv --profile paddleocr-vl logs --tail=200 paddleocr-vlm-server
```

Issue #7（Ubuntu 24、RTX 4070 Laptop 8 GB）走的是 PaddleOCR-VL 启动链路，不是 HPD-Parsing。该显卡低于官方当前验证过的 12 GB 最低配置，当前版本会在启动前给出可运行模型建议。PaddleOCR-VL 的保护值为：

```dotenv
PANDOCR_VLLM_MIN_TOTAL_MIB=11264
PANDOCR_VLLM_MIN_REQUIRED_MIB=6656
PANDOCR_VLLM_RESERVE_MIB=6144
```

WebUI 启动失败时会直接显示 Docker 日志尾部。命令行排查路径依次为：

```powershell
docker logs --tail 200 paddleocr-vlm-server
docker logs --tail 200 paddleocr-vl-api
docker logs --tail 200 pandocr-web
```

如果你使用 RTX 30/40 系列，命令里的 `env.txt` 要换成 `env.docker`：

```powershell
$baseEnv = "env.docker"
$runtimeEnv = & .\scripts\prepare-runtime-env.ps1 -BaseEnvFile $baseEnv
docker compose --env-file $baseEnv --env-file $runtimeEnv --profile paddleocr-vl pull paddleocr-vlm-server paddleocr-vl-api
docker compose --env-file $baseEnv --env-file $runtimeEnv --profile pp-ocrv6 build paddleocr-ocr-api pandocr-web pandocr-office-converter
docker compose --env-file $baseEnv --env-file $runtimeEnv --profile paddleocr-vl --profile pp-ocrv6 up -d --no-start --force-recreate pandocr-controller pandocr-office-converter pandocr-web paddleocr-vlm-server paddleocr-vl-api paddleocr-ocr-api
docker compose --env-file $baseEnv --env-file $runtimeEnv --profile paddleocr-vl --profile pp-ocrv6 start pandocr-controller pandocr-office-converter pandocr-web
```

如果之前已经启动失败过，先清掉旧的 unhealthy 容器再重启：

```powershell
$baseEnv = "env.txt"
$runtimeEnv = & .\scripts\prepare-runtime-env.ps1 -BaseEnvFile $baseEnv
docker compose --env-file $baseEnv --env-file $runtimeEnv --profile "*" down
docker compose --env-file $baseEnv --env-file $runtimeEnv --profile paddleocr-vl --profile pp-ocrv6 up -d --no-start --force-recreate pandocr-controller pandocr-office-converter pandocr-web paddleocr-vlm-server paddleocr-vl-api paddleocr-ocr-api
docker compose --env-file $baseEnv --env-file $runtimeEnv --profile paddleocr-vl --profile pp-ocrv6 start pandocr-controller pandocr-office-converter pandocr-web
```

首次启动 VLM 会加载模型，可能需要 10-15 分钟。若日志提示显存不足，请关闭占用 GPU 的程序，或在 `env.txt` / `env.docker` 中把 `PANDOCR_GPU_DEVICE_ID` 改成另一张空闲显卡的编号。

### 端口占用

修改 `docker-compose.yml` 中的端口映射，例如：

```yaml
ports:
  - "18000:8000"
```

### OCR 请求超时

大 PDF 批处理可能很慢，可以调大：

```text
PADDLE_REQUEST_TIMEOUT=7200
```

修改后重建或重启 `pandocr-web`：

```powershell
$baseEnv = "env.txt"
$runtimeEnv = & .\scripts\prepare-runtime-env.ps1 -BaseEnvFile $baseEnv
docker compose --env-file $baseEnv --env-file $runtimeEnv up -d --no-deps --force-recreate pandocr-controller pandocr-web
```

即使是第一次从旧版升级、本机还没有 runtime env，这条命令也会让 Controller 和 Web 同时使用 helper 创建的持久 token；不要改回只重建 `pandocr-web` 的命令。

### 前端改动没有生效

浏览器可能缓存了 `/static/app.js`。确认 `static/index.html` 中脚本版本号变化，或强制刷新页面。
