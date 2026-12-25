# Docker 部署说明

首次部署和升级的步骤见[快速开始](QUICKSTART.md)。这一页说明服务组成、设置、对外开放、备份和排错。没有 NVIDIA 显卡时用独立的 [CPU 部署](docs/cpu.md)。

需要 Docker Compose 2.32.2 或更新版本。

## 服务组成

| 服务 | Profile | 作用 | 本机端口 |
| --- | --- | --- | --- |
| `pandocr-web` | 常驻 | WebUI 和 API | 8000 |
| `pandocr-controller` | 常驻 | 启动、停止和切换模型，唯一挂载 Docker socket 的服务 | 无 |
| `pandocr-office-converter` | 常驻 | 用 LibreOffice 把 Office 文件转成 PDF，非 root、只读、无外网 | 无 |
| `paddleocr-vl-api`、`paddleocr-vlm-server` | `paddleocr-vl` | PaddleOCR-VL 1.8 版面解析与 vLLM 推理 | 8081 |
| `paddleocr-ocr-api` | `pp-ocrv6` | PP-OCRv6 文字识别 | 8082 |
| `unlimited-ocr-api`、`unlimited-ocr-sglang` | `unlimited-ocr` | Unlimited-OCR-2，SGLang 容器只在选用该后端时运行 | 8083 |
| `ovisocr2-api` | `ovisocr2` | OvisOCR3 | 8084 |
| `hpd-parsing-api`、`hpd-parsing-server` | `hpd-parsing` | HPD-Parsing 适配与官方 vLLM 推理 | 8085 |
| `navidc-ocr-api` | `navidc-ocr` | NaviDC-OCR | 8086 |

部署脚本只创建模型容器，不启动它们。控制器按 `PANDOCR_ACTIVE_MODEL_ON_START` 启动一个模型。切换时先停止旧模型，连续确认容器已停止、空闲显存稳定，再启动新模型。任何一步无法确认时都不会启动目标模型。识别进行中切换会返回 `409`。

Compose 项目名固定为 `paddleocr-local`，与文件夹名无关。旧版本用文件夹名作为项目名，部署脚本会替换那些旧容器。容器里没有数据：任务、设置和模型缓存都在项目文件夹中。若旧部署在另一个文件夹，脚本会提示它的 `data` 所在位置，需要时把该文件夹复制过来。

## 设置文件

| 显卡 | 模板 |
| --- | --- |
| RTX 50 系列 / Blackwell | `env.txt`（SM120 专用镜像） |
| RTX 30 / 40 系列及其他 | `env.docker` |

部署脚本按这个顺序选择设置文件：

1. 作为参数或 `PANDOCR_ENV_FILE` 指定的文件。
2. 现有部署正在使用的文件。Windows 一键脚本把所选模型、显卡和硬件档位保存在 `tmp/windows-one-click.env`，之后的 `build.bat`、`deploy.bat` 和 `scripts\compose.bat` 都沿用它。
3. 按显卡架构选择的模板。

建议复制一份模板再修改，这样更新代码时不会冲突：

```bash
cp env.docker my.env
bash build.sh my.env
bash deploy.sh my.env
```

```powershell
Copy-Item env.docker my.env
.\windows-one-click.bat -EnvFile my.env
```

控制器令牌由脚本随机生成，保存在已被 Git 忽略的 `tmp/pandocr-runtime.env` 中，并在之后的部署中重复使用。不要把它写进设置文件，也不要删除它后只重建一个服务。缺少令牌时 Compose 会拒绝启动。

需要直接使用 Docker Compose 时，用下面的包装脚本。它会带上当前部署的设置文件、令牌和全部 profile：

```powershell
scripts\compose.bat ps -a
```

```bash
bash scripts/compose.sh ps -a
```

不要运行裸 `docker compose up`，也不要用别的设置文件单独重建控制器。控制器会按那份文件里的默认模型工作，停掉正在使用的模型。

### 常用设置

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `PANDOCR_ACTIVE_MODEL_ON_START` | `paddleocr-vl-1.8` | 部署后启动的模型 |
| `PANDOCR_GPU_DEVICE_ID` | `0` | 使用哪张显卡 |
| `PANDOCR_API_TOKEN` | 空 | 设置后，所有 API 请求都需要令牌 |
| `PANDOCR_CORS_ORIGINS` | 本机两个地址 | 允许访问 API 的网页来源，逗号分隔 |
| `PANDOCR_ALLOWED_HOSTS` | `pandocr-web` | 除本机、IP 地址和 `PANDOCR_CORS_ORIGINS` 中的域名外，允许的主机名 |
| `PANDOCR_MAX_UPLOAD_MB` | `512` | 单个文件的大小上限，Office 转换服务使用同一个值 |
| `PANDOCR_MAX_HTTP_BODY_MB` | `0` | 请求体上限，`0` 表示按上传上限自动计算 |
| `PANDOCR_MAX_CONCURRENT_OCR` | `1` | 同时进行的识别数 |
| `PADDLE_REQUEST_TIMEOUT` | `3600` | 单次识别请求的超时秒数 |
| `PANDOCR_MODEL_SWITCH_TIMEOUT` | `1200` | 模型启动的超时秒数 |
| `PANDOCR_DOCX_FORMULA_MODE` | `native` | Word 公式的导出方式：`native` 可编辑，`image` 为图片 |
| `PANDOCR_OFFICE_TIMEOUT_SECONDS` | `180` | 单个 Office 文件的转换时限 |
| `PANDOCR_OFFICE_CONCURRENCY` | `2` | 同时转换的 Office 文件数 |
| `PANDOCR_OFFICE_MEMORY`、`PANDOCR_OFFICE_TMP_SIZE` | `4g`、`2g` | Office 转换容器的内存和临时空间上限 |
| `PANDOCR_LOG_LEVEL` | 空 | 设为 `DEBUG` 输出更详细的服务日志 |
| `PANDOCR_ENABLE_API_DOCS` | `0` | 设为 `1` 启用 `/docs` 和 `/redoc`，这两个页面从公共 CDN 加载脚本 |

<a id="端口"></a>

### 端口

所有端口只绑定到 `127.0.0.1`。在设置文件中修改，不需要改 `docker-compose.yml`：

| 变量 | 默认值 |
| --- | ---: |
| `PANDOCR_WEB_PORT` | 8000 |
| `PADDLEOCR_VL_API_PORT` | 8081 |
| `PPOCR_V6_API_PORT` | 8082 |
| `UNLIMITED_OCR_API_PORT` | 8083 |
| `OVISOCR3_API_PORT` | 8084 |
| `HPD_PARSING_API_PORT` | 8085 |
| `NAVIDC_OCR_API_PORT` | 8086 |

修改后重新部署。模型端口只供本机调试，WebUI 通过内部网络访问模型。

## 对局域网或公网开放

模型端口没有认证，请只开放 WebUI，并放在带 TLS 的反向代理后面：

1. 设置 `PANDOCR_API_TOKEN` 为随机长值。
2. 设置 `PANDOCR_CORS_ORIGINS=https://ocr.example.com`，与浏览器地址栏一致。
3. 反向代理转发到 `127.0.0.1:8000`，保留 `Host` 请求头，并放宽请求体大小和超时。识别可能持续几分钟，响应需要关闭缓冲。

```nginx
location / {
    proxy_pass http://127.0.0.1:8000;
    proxy_set_header Host $host;
    client_max_body_size 0;
    proxy_read_timeout 3600s;
    proxy_buffering off;
}
```

`PANDOCR_ENFORCE_ORIGIN_CHECK=1` 会拒绝来源不在名单中的写请求，未设令牌时主机名检查会拒绝未知域名，两者都不能代替令牌。控制器持有 Docker socket，等同于宿主机管理权限，因此只在内部网络中监听，并要求单独的令牌。

## 健康检查

| 地址 | 含义 |
| --- | --- |
| `/healthz` | Web 进程在运行 |
| `/readyz` | 任务目录可写，且能连上控制器 |
| `/api/model-runtime` | 当前模型、切换进度和显存预检结果 |
| `http://127.0.0.1:<模型端口>/health` | 单个模型服务，只有正在运行的模型会响应 |

`test-connection` 脚本会依次检查 WebUI 和当前模型。

启动模型前，控制器用一个短时容器运行 `nvidia-smi`，读取总显存和空闲显存。`/api/model-runtime` 的 `gpuPreflight` 和 WebUI 顶部提示会列出能运行的模型和低显存设置。PaddleOCR-VL 按官方最低运行配置 RTX 3060 12 GB 设置 `11264 MiB` 下限，依据见 [PaddleOCR-VL 推理部署高频问题](https://github.com/PaddlePaddle/PaddleOCR/discussions/16822)。各模型的下限和低显存建议见[选择模型](QUICKSTART.md#选择模型)。

## 模型说明

**PaddleOCR-VL 1.8** 使用 vLLM 0.19.0 离线镜像，权重在镜像中。新请求使用 `paddleocr-vl-1.8`，托管模式下旧模型 ID 和 `/api/paddleocr-vl-1.6` 会转到 1.8。解析设置中的“版面几何矫正”对应 `useLayoutDeform`。“批内跨页表格与标题整理”对应 `restructurePages`、`mergeTables` 和 `relevelTitles`，默认关闭，只处理同一批内的页面。详见 [官方说明](https://www.paddleocr.ai/latest/version3.x/pipeline_usage/PaddleOCR-VL.html)。

**Unlimited-OCR-2** 的两个后端都使用按 digest 固定的 CUDA 13.0.2 基础镜像，与 PyTorch 2.13 和官方 SGLang wheel 的组件匹配，并支持 RTX 50。升级时请同时核对 wheel、PyTorch 与 CUDA 版本。见 [Unlimited-OCR-2](docs/unlimited-ocr.md)。

**OvisOCR3** 在 Volta / Turing 显卡上使用 CUDA 12.6 的 Transformers 镜像，其他显卡使用 vLLM。见 [OvisOCR3](OVISOCR3_DEPLOY.md)。

**HPD-Parsing** 使用官方 vLLM 镜像，要求驱动支持 CUDA 12.8+。首次启动会下载权重到 `model_cache_hpd_parsing/`。默认按约 6.5 GiB 的绝对预算计算显存比例，可用 `HPD_PARSING_GPU_MEMORY_TARGET_MIB` 调整，或用 `HPD_PARSING_GPU_MEMORY_UTILIZATION` 指定比例。无法联网的机器请先在能联网的机器上完成一次启动，再复制 `model_cache_hpd_parsing/`。只把 `HPD_PARSING_IMAGE` 换成离线镜像时，启动脚本仍会下载权重。

**NaviDC-OCR** 默认使用官方 NaviOCRClient 的 vLLM 异步后端，可设 `NAVIDC_OCR_BACKEND=transformers`。

vLLM 默认会上报匿名使用统计，本项目已在所有使用 vLLM 的服务中关闭。

## 数据位置

| 位置 | 内容 |
| --- | --- |
| `data/tasks/` | 任务：原文件、识别结果、校对内容 |
| `data/runtime-settings.json` | 在 WebUI 中选择的模型后端 |
| `data/controller-ocr-leases.json` | 正在进行的识别，由控制器写入 |
| `model_cache*/` | 模型权重，删除后会重新下载 |
| `tmp/` | 控制器令牌和一键部署的设置 |

磁盘占用主要来自 `data/tasks/` 中的原文件和逐页图片。磁盘写满时，保存任务会返回 `507` 并提示清理空间。

控制器按 `controller-ocr-leases.json` 判断是否有识别正在进行，默认不设超时，避免长任务中途被切走模型。Web 重启后，以及某次释放失败后，会上报自己仍持有的租约，控制器随即清掉其余租约，因此一个控制器只应对应一个 Web 进程。文件损坏时控制器会拒绝启动和切换模型，`/api/model-runtime` 会给出原因。这时先确认没有识别在运行，再移走该文件并重启控制器。

<a id="备份与恢复"></a>

## 备份与恢复

先停止 Web 和控制器，避免复制到写了一半的任务：

```powershell
scripts\compose.bat stop pandocr-web pandocr-controller
Copy-Item -Recurse data D:\backup\pandocr-data
scripts\compose.bat start pandocr-controller pandocr-web
```

```bash
bash scripts/compose.sh stop pandocr-web pandocr-controller
cp -a data /backup/pandocr-data
bash scripts/compose.sh start pandocr-controller pandocr-web
```

恢复时同样先停止这两个服务，再用备份替换 `data/`。备份中包含原始文档，请按文档的敏感程度保管。模型缓存不需要备份。CPU 部署的数据在 Docker 卷中，方法见 [CPU 部署](docs/cpu.md#备份与恢复)。

## 清理

```powershell
scripts\compose.bat down --remove-orphans --rmi local
```

这条命令删除本项目的容器、网络和本机构建的镜像，保留任务数据、模型缓存和下载的官方镜像。
