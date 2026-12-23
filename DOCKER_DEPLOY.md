# Docker 部署说明

## 服务组成

`docker-compose.yml` 包含常驻 WebUI、隔离的内部控制/转换服务、六个默认产品模型的独立 profile：

| 服务 | Profile | 作用 | 对外端口 |
| --- | --- | --- | --- |
| `paddleocr-vlm-server` | `paddleocr-vl` | VLLM 推理，加载 `PaddleOCR-VL-1.8-0.9B` | 无 |
| `paddleocr-vl-api` | `paddleocr-vl` | PaddleX layout-parsing API | `8081:8080` |
| `paddleocr-ocr-api` | `pp-ocrv6` | PaddleX OCR API，默认使用 PP-OCRv6 | `8082:8080` |
| `unlimited-ocr-api` | `unlimited-ocr` | Unlimited-OCR-2 适配服务 | `8083:8080` |
| `unlimited-ocr-sglang` | `unlimited-ocr` | Unlimited-OCR-2 SGLang 推理（按 backend 启用） | `10000:10000` |
| `ovisocr2-api` | `ovisocr2` | OvisOCR3 独立 vLLM 推理 | `8084:8080` |
| `hpd-parsing-server` | `hpd-parsing` | HPD-Parsing 官方定制 vLLM 推理 | 无 |
| `hpd-parsing-api` | `hpd-parsing` | HPD-Parsing 图片/PDF 与 Markdown 适配服务 | `8085:8080` |
| `navidc-ocr-api` | `navidc-ocr` | NaviDC-OCR vLLM 异步文档解析服务（可选 Transformers 后端） | `8086:8080` |
| `pandocr-controller` | 常驻 | 内部白名单模型控制，独占 Docker socket | 无 |
| `pandocr-office-converter` | 常驻 | 非 root、只读运行的 LibreOffice 转换器 | 无 |
| `pandocr-web` | 常驻 | WebUI、FastAPI 代理 | `8000:8000` |

单 GPU 部署只允许当前选择的一个逻辑模型驻留显存。WebUI 不再挂载 Docker socket，也不包含 LibreOffice；模型切换由带内部 token 的 `pandocr-controller` 执行：先完整停止旧模型并确认其容器不再运行、显存已释放，之后才启动新模型。Office 文件由隔离的 `pandocr-office-converter` 转换。控制器仍持有等同宿主机管理权限的 Docker socket，因此不要映射其端口。`prepare-runtime-env.ps1` / `prepare-runtime-env.sh` 会生成并复用已忽略的 `tmp/pandocr-runtime.env`；空 token、已知占位值和意外换密钥都会被拒绝。
解析历史会通过 `./data:/app/data` 挂载保存到宿主机，默认路径为 `data/tasks/`。

控制器还会把正在执行的 OCR 租约原子保存到 `data/controller-ocr-leases.json`。此能力只由 Compose 给 `pandocr-controller` 显式启用，`pandocr-web` 不会写该文件。控制器重启时会先恢复租约；只要仍有租约，就不会重新调度默认模型，原 Web 进程随后仍可用先前拿到的 `leaseId` 完成释放。默认 `PANDOCR_CONTROLLER_OCR_LEASE_TTL_SECONDS=0`，即长任务租约不会因超时被误删。若文件损坏，控制器会保持 fail-closed，`/api/model-runtime` 的 `controllerOcrLeaseStore` 会报告错误，模型启动、切换和新 OCR 都不会继续；请恢复一份已知正确的文件，切勿在仍可能有 OCR 请求运行时直接清空它。若 Web 进程异常退出而无法释放永久租约，也应先确认没有 OCR 请求仍在执行，再由运维人员修复租约文件。

## 推荐配置

先按显卡型号选择环境文件：

| 显卡 | 推荐环境文件 | `API_IMAGE_TAG_SUFFIX` |
| --- | --- | --- |
| RTX 30 系列 | `env.docker` | `paddleocr3.8-nvidia-gpu-offline` |
| RTX 40 系列 | `env.docker` | `paddleocr3.8-nvidia-gpu-offline` |
| RTX 50 系列 / Blackwell | `env.txt` | `paddleocr3.8-nvidia-gpu-sm120-offline` |

`env.txt` 是 RTX 50 / Blackwell 推荐配置：

```text
API_IMAGE_TAG_SUFFIX=paddleocr3.8-nvidia-gpu-sm120-offline
API_IMAGE_DIGEST=@sha256:fc45c246118b33f9d3dc3206fef64ef9d2080945a0880150a37065bc962b5ae8
VLM_BACKEND=vllm
VLM_IMAGE_TAG_SUFFIX=paddleocr3.8-nvidia-gpu-vllm0.19.0-offline
VLM_IMAGE_DIGEST=@sha256:8a9bbcf82c5b0bff32aa7e79359d4e418638b6f91c7b6468f7a5d833107bedf7
PANDOCR_GPU_DEVICE_ID=0
PADDLEOCR_VL_MODEL_NAME=PaddleOCR-VL-1.8-0.9B
PPOCR_V6_MODEL_NAME=PP-OCRv6_medium
PANDOCR_MODEL_CONTROL=docker
PANDOCR_MODEL_CONTROLLER_TOKEN=请替换为随机长值
PANDOCR_ACTIVE_MODEL_ON_START=paddleocr-vl-1.8
PANDOCR_MODEL_SWITCH_TIMEOUT=1200
PANDOCR_GPU_RELEASE_TIMEOUT=60
PANDOCR_GPU_RELEASE_STABLE_SAMPLES=3
PANDOCR_GPU_RELEASE_SAMPLE_INTERVAL_MS=500
PANDOCR_GPU_RELEASE_TOLERANCE_MIB=128
PADDLE_REQUEST_TIMEOUT=3600
PANDOCR_CORS_ORIGINS=http://localhost:8000,http://127.0.0.1:8000
PANDOCR_MAX_UPLOAD_MB=512
PANDOCR_MAX_HTTP_BODY_MB=0
PANDOCR_MAX_CONCURRENT_OCR=1
PANDOCR_ENFORCE_ORIGIN_CHECK=1
PANDOCR_API_TOKEN=
PANDOCR_ENABLE_API_DOCS=0
UNLIMITED_OCR_MODEL_REVISION=9cf077c4b206e0e2a31879df937b0b0bcba3661c
UNLIMITED_OCR_MAX_RENDER_PIXELS=60000000
OVISOCR2_MODEL_REVISION=4833d5d2afa6e769ee933f024504d67ace80a24c
```

模型切换在停止旧容器后会连续两次确认其 `Running=false`，并对所选 GPU 做连续稳定的空闲显存采样；默认要求 3 个样本、间隔 500 ms、窗口波动不超过 128 MiB，释放门禁最多等待 60 秒且永远不会超过 `PANDOCR_MODEL_SWITCH_TIMEOUT`。任一探针不可用、数据缺失、空闲显存不足或不稳定都会失败关闭，不会启动目标模型。六模型空闲显存下限分别为 PaddleOCR-VL 6656 MiB、PP-OCRv6 4096 MiB，其余四模型 6656 MiB。

Unlimited-OCR-2 两条后端镜像使用 digest 固定的 CUDA 13.0.2 基础镜像，与 PyTorch 2.13 及第二代官方 SGLang wheel 的 cu13 组件匹配，并覆盖 RTX 50 / Blackwell（SM120）。不要将工具链单独回退到 CUDA 12.6；升级时应一起核验 wheel、PyTorch 与 CUDA 版本。部署说明见 [Unlimited-OCR-2](docs/unlimited-ocr.md)。

`PANDOCR_MAX_UPLOAD_MB` 限制解码后的原文件；JSON 中的 base64 会额外膨胀，`PANDOCR_MAX_HTTP_BODY_MB=0` 表示自动计算安全的请求体上限。Unlimited-OCR-2 会在渲染 PDF 前按 `UNLIMITED_OCR_MAX_RENDER_PIXELS` 拒绝像素预算过大的文件，OvisOCR3 则逐页渲染和推理。远程模型 revision 与上游 Paddle/CUDA/Python 镜像均锁定到已核验提交或 digest；升级时应同时更新标签和哈希。

RTX 30/40 使用 `env.docker`。两种配置共用 vLLM 0.19.0 离线镜像。升级自 1.6 时，如果自定义过环境文件，请从对应模板同步 API/VLM 镜像标签、摘要和识别模型名称，再运行一键启动。VL 容器直接读取镜像内置权重，已有宿主机缓存可以保留。

新请求使用 `paddleocr-vl-1.8`。托管模式下旧模型 ID 和 `/api/paddleocr-vl-1.6` 转到 1.8。外部引擎保留用户配置的 ID。可在 WebUI 的解析设置中勾选“版面几何矫正”，或在解析请求中传入 `useLayoutDeform=true`。

多页 PDF 可勾选“批内跨页表格与标题整理”，等效于向 `/api/parse` 发送 `restructurePages=true`、`mergeTables=true`、`relevelTitles=true`。默认关闭。每次只处理同一批的页面，跨批边界不会合并。模型根据版面判断是否合表，输出保留原页数。离线镜像自带后处理模型，原生首次使用可能下载。详见[官方 1.8 指南](https://www.paddleocr.ai/main/version3.x/algorithm/PaddleOCR-VL/PaddleOCR-VL-1.8.html)。

下文命令以 `env.txt` 为例；如果你使用 RTX 30/40 系列，请把命令中的 `env.txt` 换成 `env.docker`。

## 启动

Windows + NVIDIA 用户推荐直接运行一键部署脚本：

```powershell
.\windows-one-click.bat
```

脚本会自动选择环境文件，启动 WebUI、控制器、格式转换和所选模型。默认目录包含 PaddleOCR-VL 1.8、PP-OCRv6、Unlimited-OCR-2、OvisOCR3、HPD-Parsing 和 NaviDC-OCR。Windows 在 Volta/Turing 上预先为 OvisOCR3 选择 CUDA 12.6 Transformers FP16 镜像，稍后从其他模型切换时也会沿用。首次启动的模型可用 `-Model` 指定。

```powershell
.\windows-one-click.bat -Model ovisocr2
.\windows-one-click.bat -Model navidc-ocr
```

HPD-Parsing 可直接一键部署：

```powershell
.\windows-one-click.bat -Model hpd-parsing
```

该模型使用官方 `hpd-parsing-vllm` 镜像，要求 NVIDIA GPU、Linux x86-64 容器和支持 CUDA 12.8+ 的驱动。在线镜像首次启动会下载 `PaddlePaddle/HPD-Parsing`；缓存保存在 `model_cache_hpd_parsing/`。如需官方离线镜像，可设置 `HPD_PARSING_IMAGE=ccr-2vdh3abv-pub.cnc.bj.baidubce.com/paddlepaddle/hpd-parsing-vllm:latest-nvidia-gpu-offline`。

HPD-Parsing 默认按约 6.5 GiB 的绝对预算自动计算 vLLM 显存比例，而不是预占整张显卡的 90%；16 GiB 显卡约使用 `0.408`，建议至少使用 8 GiB 显卡。可用 `HPD_PARSING_GPU_MEMORY_TARGET_MIB` 调整目标预算，或将 `HPD_PARSING_GPU_MEMORY_UTILIZATION` 设置为明确比例以覆盖自动计算。

## 启动前 GPU 显存预检

`pandocr-controller` 会在切换/启动模型前运行短生命周期的 GPU 探测容器。`/api/model-runtime` 的 `gpuPreflight` 字段和 WebUI 顶部提示会列出 GPU 型号、硬件兼容模型、按当前空闲显存可立即运行的模型，以及低显存环境变量。PaddleOCR-VL 按官方当前最低成功运行配置 RTX 3060 12 GB 设置 `11264 MiB` 保护下限；RTX 4070 Laptop 8 GB 不会再尝试启动该模型，页面会直接推荐 PP-OCRv6 等兼容模型。依据见 [PaddleOCR-VL 推理部署高频问题](https://github.com/PaddlePaddle/PaddleOCR/discussions/16822)。

PaddleOCR-VL 推荐保留以下默认值：

```dotenv
PANDOCR_VLLM_MIN_TOTAL_MIB=11264
PANDOCR_VLLM_MIN_REQUIRED_MIB=6656
PANDOCR_VLLM_RESERVE_MIB=6144
PANDOCR_MAX_CONCURRENT_OCR=1
```

HPD-Parsing 在 8 GB 卡上使用 `HPD_PARSING_GPU_MEMORY_UTILIZATION=auto`；若仍接近上限，可将 `HPD_PARSING_GPU_MEMORY_TARGET_MIB` 从 `6656` 降到 `6144`，并配合 `HPD_PARSING_MAX_MODEL_LEN=8192`、`HPD_PARSING_MAX_TOKENS=4096` 和 `HPD_PARSING_MAX_CONCURRENCY=1`。

手动部署命令如下：

```powershell
$baseEnv = "env.txt"
$runtimeEnv = & .\scripts\prepare-runtime-env.ps1 -BaseEnvFile $baseEnv
docker compose --env-file $baseEnv --env-file $runtimeEnv --profile paddleocr-vl pull paddleocr-vlm-server paddleocr-vl-api
docker compose --env-file $baseEnv --env-file $runtimeEnv --profile pp-ocrv6 build paddleocr-ocr-api pandocr-web pandocr-office-converter
docker compose --env-file $baseEnv --env-file $runtimeEnv --profile paddleocr-vl --profile pp-ocrv6 up -d --no-start --force-recreate pandocr-controller pandocr-office-converter pandocr-web paddleocr-vlm-server paddleocr-vl-api paddleocr-ocr-api
docker compose --env-file $baseEnv --env-file $runtimeEnv --profile paddleocr-vl --profile pp-ocrv6 start pandocr-controller pandocr-office-converter pandocr-web
```

这里同时启用两个核心 profile 只是为了创建未运行的待机容器；`--no-start` 保证模型不会随 Compose 自动启动，随后只有控制器按 `PANDOCR_ACTIVE_MODEL_ON_START` 启动一个逻辑模型。切换时严格执行“旧模型完整停止并释放显存 → 新模型启动”，不会并行常驻。不要使用无 profile、无服务白名单的裸 `docker compose up`。每个新终端都先重新执行 helper，并始终把 `$runtimeEnv` 作为第二个 `--env-file`；不要把随机密钥写回 tracked env 模板。

## 健康检查

```powershell
docker compose --env-file $baseEnv --env-file $runtimeEnv --profile "*" ps
curl http://localhost:8000/api/models
curl http://localhost:8000/api/model-runtime
curl http://localhost:8081/health
```

默认情况下只有 `PaddleOCR-VL 1.8` 会启动，`PP-OCRv6` 的健康检查不通是正常的。切到 `PP-OCRv6` 时，控制器先完整停止 VL 的 API/VLM 容器并释放显存，之后才启动 PP-OCRv6；最终 `8082/health` 可用，而 `8081/health` 不可用。解析正在运行时模型切换会返回 `409`，避免长任务中途被停容器打断。

其他默认模型启动后的健康检查端口分别是 Unlimited-OCR-2 `8083`、OvisOCR3 `8084`、HPD-Parsing `8085` 和 NaviDC-OCR `8086`。

如果要通过反向代理、局域网或公网暴露 WebUI，请设置 `PANDOCR_API_TOKEN`。`PANDOCR_ENFORCE_ORIGIN_CHECK=1` 会拒绝未加入来源白名单的跨站 API 写请求，但它不能替代 token；前端会在 API 返回 401 时提示输入 token。`PANDOCR_ENABLE_API_DOCS=1` 时才启用 `/docs` 和 `/redoc`。

默认 GPU 部署的 `/api/models` 响应示例如下，省略了能力和版本等字段。

```json
{"default":"paddleocr-vl-1.8","data":[{"id":"paddleocr-vl-1.8","name":"PaddleOCR-VL-1.8-0.9B"},{"id":"pp-ocrv6","name":"PP-OCRv6_medium"},{"id":"unlimited-ocr","name":"baidu/Unlimited-OCR-2"},{"id":"ovisocr2","name":"ATH-MaaS/OvisOCR3"},{"id":"hpd-parsing","name":"PaddlePaddle/HPD-Parsing"},{"id":"navidc-ocr","name":"StarDoc-AI/NaviDC-OCR"}],"originProtection":true,"maxConcurrentOcr":1}
```

## 升级或重启 Web 服务

前端或 FastAPI 逻辑变更后，重建并重启 `pandocr-web`；控制或 Office 转换逻辑变更时也重建对应的隔离服务：

```powershell
$baseEnv = "env.txt"
$runtimeEnv = & .\scripts\prepare-runtime-env.ps1 -BaseEnvFile $baseEnv
docker compose --env-file $baseEnv --env-file $runtimeEnv build pandocr-web pandocr-office-converter
docker compose --env-file $baseEnv --env-file $runtimeEnv up -d --no-deps --force-recreate pandocr-controller pandocr-office-converter pandocr-web
```

导出链路新增了 `python-docx`、`openpyxl`、`reportlab` 和 `pypdf` 等镜像依赖。从旧版升级时，仅执行 `restart` 或对旧镜像执行 `--force-recreate` 不会安装这些依赖。
必须先执行 `./build.sh`、`build.bat` 或上面的 `docker compose ... build pandocr-web`，再重建容器。

开发版 Compose 会以只读方式挂载最新的 `server.py` 和 `exporters.py`。如果容器仍使用缺少上述依赖的旧 `pandocr-web` 镜像，服务仍可启动，非导出功能也可继续使用；但 `/api/tasks/{task_id}/export/{format}` 会返回 `503` 并提示重建镜像。这只是升级兼容保护，不代表导出依赖已安装完成。生产部署应始终重建或拉取与代码同版本的镜像，避免运行内容与镜像版本不一致。

## 本地任务数据

解析完成的任务会保存到 `data/tasks/`。这个目录已经加入 `.gitignore`，不会随代码提交。

如需清空历史，可以在 WebUI 侧边栏点击清空按钮，或删除本机目录后重启 Web 服务。

## 日志

```powershell
$baseEnv = "env.txt"
$runtimeEnv = & .\scripts\prepare-runtime-env.ps1 -BaseEnvFile $baseEnv
docker compose --env-file $baseEnv --env-file $runtimeEnv logs -f pandocr-web
docker compose --env-file $baseEnv --env-file $runtimeEnv logs -f pandocr-controller pandocr-office-converter
docker compose --env-file $baseEnv --env-file $runtimeEnv --profile paddleocr-vl logs -f paddleocr-vl-api paddleocr-vlm-server
docker compose --env-file $baseEnv --env-file $runtimeEnv --profile pp-ocrv6 logs -f paddleocr-ocr-api
docker compose --env-file $baseEnv --env-file $runtimeEnv --profile hpd-parsing logs --tail=200 hpd-parsing-server hpd-parsing-api
docker compose --env-file $baseEnv --env-file $runtimeEnv --profile navidc-ocr logs --tail=200 navidc-ocr-api
```

WebUI 模型启动失败时会从 Docker API 读取对应容器最后 120 行日志并显示在显存提示栏，同时给出等价的 `docker logs --tail 200 <container>` 命令。PaddleOCR-VL 优先检查 `paddleocr-vlm-server`；HPD-Parsing 优先检查 `hpd-parsing-server`，再检查各自的 API/adapter 容器。

## 端口调整

修改 `docker-compose.yml`：

```yaml
pandocr-web:
  ports:
    - "18000:8000"

paddleocr-vl-api:
  ports:
    - "18081:8080"

paddleocr-ocr-api:
  ports:
    - "18082:8080"
```

## 数据和缓存

模型缓存通过目录挂载保留：

- PaddleOCR-VL 1.8 和 PP-DocLayoutV4 权重随离线镜像提供。旧版下载的权重保存在原来的 `model_cache/`。
- `./model_cache_ocr:/home/paddleocr/.paddleocr`：PaddleOCR-VL 相关缓存
- `./model_cache_ppocrv6:/home/paddleocr/.paddlex`：PP-OCRv6 / PaddleX 缓存
- `./model_cache_ppocrv6_ocr:/home/paddleocr/.paddleocr`：PP-OCRv6 相关缓存
- `./model_cache_navidc_ocr:/root/.cache/huggingface`：NaviDC-OCR 模型缓存

这些缓存目录已加入 `.dockerignore`，不会被打进 `pandocr-web` 镜像构建上下文。

解析历史保存在 `./data/tasks/`。每个任务目录下 `task.json` 只保存轻量元数据，`summary.json` 用于快速列表，`result.json` 保存 Markdown、OCR JSON 和图片 base64。清空历史只删除合法 task id 子目录，不会递归删除整个 `data/`。

## 清理

```powershell
$baseEnv = "env.txt"
$runtimeEnv = & .\scripts\prepare-runtime-env.ps1 -BaseEnvFile $baseEnv
docker compose --env-file $baseEnv --env-file $runtimeEnv --profile "*" down
docker image prune
```

谨慎清理模型缓存目录；删除后下次启动会重新下载或加载模型资源。
