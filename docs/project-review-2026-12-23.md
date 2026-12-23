# PaddleOCR 本地工作台代码与适配审查

审查日期为 2026 年 12 月 23 日。对照基线为 [main 的 5699f82](https://github.com/CHEN010325/paddleocr-vl-local/commit/5699f825d77d1c542c98e7bcbb82b432eeecca44)。第三节记录首轮的真实模型验收，第四节区分首轮验证和提交前复查。依赖告警与尚未验证的部署环境见第五节。

## 一、结论

**项目已切换到 PaddleOCR-VL 1.8。** 主线在 [f48026f](https://github.com/CHEN010325/paddleocr-vl-local/commit/f48026fe81762bdfa6f8d8b1252e0f6328ea0dc6) 完成升级。[默认配置](../env.docker)和 [vLLM 流水线](../pipeline_config_vllm.yaml)使用 `PaddleOCR-VL-1.8-0.9B` 与 `PP-DocLayoutV4`，对应 [PaddleOCR 3.8 的发布说明](https://www.paddleocr.ai/v3.8.0/en/update/update.html)和 [1.8 模型说明](https://www.paddleocr.ai/main/version3.x/algorithm/PaddleOCR-VL/PaddleOCR-VL-1.8.html)。独立轻量 CPU Compose 默认运行 PP-OCRv6，需要复杂表格、公式或跨页整理时可使用 [1.8 原生 CPU 验收命令](cpu.md)或相应硬件部署。

**可以继续在受控环境做功能验收，暂缓无条件发布。** 六个模型均完成过真实权重的小样本验证。长 PDF 漏页、校对结果丢失、Office 转换串单和公式消失均有复现与回归。严格依赖审计仍失败。Apple Silicon、主流 RTX 的完整部署矩阵以及大样本精度和负载测试仍缺证据。当前结果不足以声称识别精度或性能行业领先。

本轮检查覆盖前后端、CLI、任务存储、PDF 与 Office 输入输出、六个模型适配器、CPU 与 GPU 部署定义、Windows 和 macOS 启动脚本、工作流、依赖锁、文档与 API 描述。按入口梳理仓库文件，结合静态检查、回归测试、真实模型、浏览器和容器验收。固定的第三方模型实现和前端库按版本、包装层及实际调用核对。覆盖率范围见[配置](../.coveragerc)，第三方 Ovis 渲染源码、独立冒烟脚本和依赖目录不纳入第一方 Python 覆盖率。

## 二、优先修复的用户可见问题

| 优先级 | 复现和影响 | 改动与复验 |
| --- | --- | --- |
| 高 | 给 PP-OCRv6 一份仅第 11 页带金额和脚注的 PDF。PaddleX 3.7.1 与 3.8.0 的原路径都可能返回 HTTP 200 和前 10 页。 | [服务端](../server.py)按每段最多 10 页处理，配置解除隐式截断，校验每段和总页数。后段失败不发布部分成功结果。原生和容器均检查第 11 页的 `123.45` 和脚注。[分页测试](../tests/test_paddle_pagination.py) |
| 高 | 对齐 1.8 的跨页表格整理时，合并后的表格文本可能归到首页，续页只留下定位框，影响检索和点击。 | 一次识别后再整理，保留逐页 `sourceTextBlocks`。原生文字 PDF 和纯扫描 PDF 均校验 2 页、1 张表、7 行、3 列、21 个单元格和续页文字位置。[API 约定](../api.md)与[文字层实现](../ocr_text_layer.py) |
| 高 | 任务更新中断、复制源文件失败、读取与写入并行或重新识别失败时，旧任务可能被覆盖或读到不配套的摘要与正文。 | 任务分阶段写入、恢复和隔离读取，先验证再替换。清空历史保留无关目录。重建三个容器后核对原文件字节、手动校对、Word 和可搜索 PDF。[事务测试](../tests/test_task_transactions.py) |
| 高 | 两份同名 DOCX 和两份 PPTX 并发，原先共享 LibreOffice 配置可能报错或无输出。 | 每个请求使用私有目录和用户配置。Windows Web 入口与独立转换接口各通过 4/4，容器额外并发验证两份同名 Word。见[转换实现](../office_conversion.py)和 [LibreOffice 启动参数](https://help.libreoffice.org/latest/en-US/text/shared/guide/start_parameters.html)。 |
| 高 | 旧转换器处理含 7 个可编辑公式的 DOCX，PDF 仅保留编号。只加 Math 组件后仍有根式分母错误和等号乱码。 | [Office 镜像](../Dockerfile.office-converter)安装 Math。[导出器](../exporters.py)补充平方根的隐藏根指数、重音和多行公式结构。比对 10 种结构后以 LibreOffice 回读，7 个原生公式和 7 张公式图片都可见。并发首用渲染器也已修正。[回归测试](../tests/test_exporters.py)与 [Open XML 根式](https://learn.microsoft.com/en-us/dotnet/api/documentformat.openxml.math.radical?view=openxml-3.0.1)、[公式数组](https://learn.microsoft.com/en-us/dotnet/api/documentformat.openxml.math.equationarray?view=openxml-3.0.1)、[重音](https://learn.microsoft.com/en-us/dotnet/api/documentformat.openxml.math.accent?view=openxml-3.0.1) |
| 高 | 旧模型代码在新版 Transformers 上可能启动失败、请求报错，或在载入成功后输出重复内容。 | 修复 HPD 缓存回退兼容、Unlimited-OCR-2 的设备、精度及位置编码。对照生成内容和停止原因，详见下节。[HPD 测试](../tests/test_hpd_parsing_adapter.py)与 [Unlimited 测试](../tests/test_unlimited_ocr2.py) |
| 高 | 超长表格单元格可能被截断，异常合并跨度可能导致无界分配。 | 超过 32,767 字符明确报错，限制网格规模并检查重叠。保留混合表格文档顺序、合并表头和公式反斜杠。见 [Excel 规格](https://support.microsoft.com/en-us/office/excel-specifications-and-limits-1672b34d-7043-467e-8e27-269d656771c3)与[回归测试](../tests/test_table_integrity.py)。 |
| 中 | 图片与 PDF 混合输入、坏文件、超限上传、上游缺页、超时和取消可能混为同一错误或遗留资源。 | 区分输入错误、体积上限、不可处理内容和上游故障。覆盖 400、413、422、502、504 和取消清理。隔离 PDF 操作并释放句柄。见[请求测试](../tests/test_request_contracts.py)、[资源测试](../tests/test_pdf_resources.py)及 [PyMuPDF 并行处理说明](https://pymupdf.readthedocs.io/en/latest/recipes-multiprocessing.html)。 |
| 中 | 模型目录与实际入口可能不一致，旧 ID 可能失效。CLI 重名输出、监听重试、模型切换和进程停止有边界问题。 | 托管 ID 和别名按启用目录解析，保留外部引擎自定义 ID，校验切换和请求占用，CLI 先完成写入再替换结果文件。见[模型目录测试](../tests/test_runtime_catalog.py)、[CLI 测试](../tests/test_pandocr_cli.py)与[部署一致性测试](../tests/test_deployment_parity.py)。 |
| 中 | 窄屏设置、任务键盘操作、原图替代文字、JSON 滚动、对比度和部分语言切换异常。 | 修正可访问名称与焦点、按钮和选区、翻译和移动端布局。补充 [DOM 测试](../tests/test_frontend_dom.mjs)与[真实浏览器检查](../scripts/smoke-ui.py)。参考 [WCAG 2.2 对比度](https://www.w3.org/WAI/WCAG22/Understanding/contrast-minimum.html)与[可访问名称](https://www.w3.org/WAI/WCAG22/Understanding/label-in-name.html)。 |

## 三、六个模型的实际验证范围

共用样本由 [scripts/ocr_smoke.py](../scripts/ocr_smoke.py) 生成，包含中英文图片、合成发票和两页表格。检查 `HELLO WORLD`、`中文测试`、发票号、商品、合计 `35.00`、页数和每一页应有的商品。整篇有关键词但放错页也算失败。不同引擎的结构化能力有差异，关键字验收只证明这些内容保留。

| 模型 | 真实执行环境 | 观察结果和边界 |
| --- | --- | --- |
| [PaddleOCR-VL 1.8](https://huggingface.co/PaddlePaddle/PaddleOCR-VL-1.8/tree/7ce6ff8e4aac449e61f6086641912161b09216ae) | Windows CPU，Python 3.12.7，Paddle 3.3.0，PaddleOCR 与 PaddleX 3.8.0 | 共用 3 例通过。另有 4 项端到端验证，含 11 页和跨页表。只有 1.8 服务运行时，托管旧 ID 仍成功解析。 |
| PP-OCRv6 | Windows CPU、Linux amd64 的 Docker 容器 | 共用 3 例、图片、两页、11 页和两个并发 DOCX 均通过。未安装系统中文字体时另用 MuPDF 字体生成样本，通过 3 例。 |
| [OvisOCR3](https://huggingface.co/ATH-MaaS/OvisOCR3) | Windows TITAN V，原生 Transformers，FP16，SDPA | 18/18 任务通过，含正向跨页合并断言。自动文档模式另过共用 3 例。修复阅读顺序、重复公式与不支持的任务名被误判为通过的问题。 |
| [HPD-Parsing](https://huggingface.co/PaddlePaddle/HPD-Parsing/blob/91de80054c23ab4238e3d7073fa2b83c2a7e301e/modeling_internvl_chat.py) | 同一 GPU，原生 Transformers 5.27.1 | 常规推理 3/3，MTP 路径另过 2/2。另用控制器生成的构建上下文成功构建并导入 HPD HTTP 适配镜像。未在该镜像后方启动 GPU 推理集群。 |
| [NaviDC-OCR](https://huggingface.co/XingChen-AGI/TeleOCR) | 同一 GPU，原生 Transformers 4.57.1 | 共用 3 例通过。上游仓库解析到 XingChen-AGI/TeleOCR。默认 vLLM 服务仍需在对应 CUDA 平台验证。 |
| [Unlimited-OCR-2](https://huggingface.co/baidu/Unlimited-OCR-2) | 同一 GPU，原生 Transformers 5.27.1。另测 Windows CPU，PyTorch 2.13.0 | 共用 3 例的普通和流式请求都检查正文与逐页位置。CPU 路径用 base 模式 FP16 识别中英文，生成 23 个 token 后正常停止。未验证 Apple MPS 与官方 SGLang。 |

### PaddleOCR-VL 1.8 的跨页和可检索性

- 识别权重快照为 `7ce6ff8e4aac449e61f6086641912161b09216ae`，版面权重为 `d77d29861881a39d6ca2585a586c34d8e0caffb1`。一次 `/layout-parsing` 后将结构与图片送往 `/restructure-pages`。两个样例与原生整理结果的正文及精简版面一致。几何矫正和整理按请求开启。
- 整理默认关闭，选择开启后只保证同一批内处理。默认批量为 48 页。跨批延续的表格仍需单独检查。旧的 `paddleocr-vl-1.6` 是托管兼容入口，外接引擎的自定义 ID 继续由其独立配置决定。
- 双页纯扫描输入不带原始文字层。转换后 PDF 栅格与原件逐页一致，24 个词可提取，`Alpha` 位于第一页，`Zeta` 位于第二页。原生文字 PDF 保留已有文字，未重复叠印。Word 和 Excel 的 21 个单元格与输入一致。浏览器从任一页都能定位到同一张合并表格。
- Windows CPU 单次端到端记录为图片 41.62 秒、双页 PDF 80.12 秒、仅末页有内容的 11 页 PDF 58.28 秒、跨页合表 79.83 秒。样例内容、空白页和缓存状态不同，这些数字只用于追查性能回退，不换算每秒页数。

### 其他模型的兼容处理

Windows GPU 测试使用 TITAN V 12 GB、sm70、驱动 582.78、PyTorch 2.14.0+cu126 与 FP16 独立环境。这个组合不代表 CUDA 13 镜像适用旧显卡。自动部署保留硬件预检，特别是 Unlimited-OCR-2 的 sm80 下限。后续升级需要注意 [PyTorch 对 Volta 和 CUDA 12.6 的支持变化](https://dev-discuss.pytorch.org/t/notice-cuda-12-6-wheels-will-no-longer-be-published-from-pytorch-2-15-drops-maxwell-pascal-volta/3432)。

- HPD 的 `91de80054c23ab4238e3d7073fa2b83c2a7e301e` 实现沿用旧缓存裁剪语义。新版本缓存接口的参数语义变化导致真实请求返回 500。在[适配层](../hpd_parsing_macos_server.py)兼容缓存裁剪和共享权重键，未全局替换其他模型的缓存实现。对照 [Transformers 缓存实现](https://github.com/huggingface/transformers/blob/main/src/transformers/cache_utils.py)。
- Unlimited 的 `9cf077c4b206e0e2a31879df937b0b0bcba3661c` 固定模型代码使用旧的 FX、RoPE 接口和硬编码设备、精度。专用加载器保留分页与位置编码，临时兼容项在加载结束后恢复。排查中曾出现权重可加载但 73 组共有缓冲区的 70 组采样不一致。修复后与 4.57.6 对照，2,818 组参数、73 组共有缓冲区、25 组中间输出采样差异均为 0。5.x 额外的 12 组缓冲区没有逐一对应项。这是抽样一致性检查。
- [Unlimited 适配器](../unlimited_ocr_adapter.py)同时修复逐页 Markdown、空白页、图片映射、显式页数检查和字面 XML 标签丢失。50 页合成样本的原始 Markdown 元数据从重复 50 份减为单份总量，即 97,000 个字符降至 1,940 个字符。
- NaviDC 使用的权重快照为 `c7179051a52a0a54a549388de89c6aa715cfd0af`。其 Transformers 路径与 Ovis、HPD、Unlimited 的运行环境独立，避免推理依赖相互覆盖。

## 四、浏览器、部署与质量检查

### 首轮验证

| 检查 | 结果 | 范围 |
| --- | --- | --- |
| 快进后的基线 | Python 693 通过、1 跳过、622 条警告，前端 90 通过 | 同一项目的旧测试与当时的开发环境。新增用例同时覆盖以前缺失的路径。 |
| Windows 全量 | Python 1,012 通过、1 跳过，另有 99 个子测试通过。前端 108 通过 | Python 3.12.7、Node 22.17.1。跳过项依赖仓库外的历史任务。增加 6 个随仓库运行的公式样例，主测试不再产生旧的 622 条警告。 |
| Python 覆盖率 | 合计 97.46%，25 个模块各自达到 95% | [逐文件脚本](../scripts/check-coverage.sh)使用含分支的综合值。另查编译、Ruff、OpenAPI 快照、部署配置和启动脚本。 |
| Linux 容器复跑 | Python 954 通过、59 跳过，另有 99 个子测试通过，综合覆盖率 97.30% | 基于实际 Web 镜像安装开发依赖，断网、非特权用户、只读根目录。跳过项依赖 Windows、PowerShell、Docker CLI 或私有样本。宿主机另跑 Docker 和 PowerShell 测试。 |
| 前端覆盖率 | 行与语句 98.75%，分支 95.21%，函数 99.49% | c8 检查 `app.js` 和 `i18n.js`，各文件各维度至少 95%。未将 CSS、第三方库或整个浏览器操作计入这组数字。 |
| 浏览器 | Chromium、Firefox、WebKit 的三个批次合计 72 个页面组合通过自动检查 | 每批两种语言、320、390、1024、1440 四种宽度，按三引擎计算。最后一批在修复缩放后的 PP 工作台运行。自动检查无法替代屏幕阅读器、真机 Safari 和人工无障碍验收。 |
| Node 供应链 | npm 审计报告 0 条，120 个包的注册表签名、29 个包的证明验证通过 | 从锁文件安装，核验本地 vendor 文件。参见 [DOMPurify 相关告警](https://github.com/advisories/GHSA-hrxw-jjj6-2g2j)。 |
| 工作流 | 工作流通过 actionlint，OpenAPI 与服务实现一致 | 远端三平台结果按提交号查询 [CI 运行记录](https://github.com/CHEN010325/paddleocr-vl-local/actions/workflows/ci.yml)。 |

### 提交前复查

从拟提交文件生成干净副本，使用独立的 Python 3.12.7 环境和 Node 22.17.1 重装依赖。

- Windows 上 1,029 项 Python 测试、99 个子测试及 111 项前端测试通过。1 项测试依赖仓库外的历史任务，未执行。
- Python 含分支的综合覆盖率为 97.45%，26 个受检模块均达到 95%。前端行与语句覆盖率为 98.79%，分支为 95.34%，函数为 99.49%。
- 启动带认证的本地工作台，用 Chromium、Firefox、WebKit 分别复测中英文与四种宽度，共 24 种组合。检查了键盘焦点、批次设置可操作性、水平溢出和 axe 自动规则。

| 复查场景 | 处理和回归依据 |
| --- | --- |
| 任务中断与旧数据 | [任务事务测试](../tests/test_task_transactions.py)覆盖写入回滚、缺失结果、旧版内嵌数据迁移和预览恢复。并发替换原件时，可搜索 PDF 必须使用与文字相符的原文件。任务锁作用于单个服务进程，多进程共享同一任务目录未验收。 |
| 批处理和文档合并 | [前端交互测试](../tests/test_frontend_dom.mjs)覆盖 Ovis 切换模型后的断点续跑及无名称任务搜索。[适配测试](../tests/test_paddle_pagination.py)要求普通和流式的最终文本采用相同清理规则，并拒绝缺页结果。 |
| 表格、图片与文件输出 | [表格测试](../tests/test_table_integrity.py)同时保留合并范围内的空行、去掉范围外的空行。[复杂度测试](../tests/test_text_complexity.py)覆盖未闭合 HTML 表格。[命令行测试](../tests/test_pandocr_cli.py)检查模型默认值、同名文件、图片链接和写入失败后的回滚。 |
| 启动与依赖 | [macOS 脚本测试](../tests/test_macos_bootstrap.py)模拟重复启动、端口变更和令牌轮换。在隔离副本去掉 npm 版本覆盖后，审计重新报告 glob 和 minimatch 告警。保留的覆盖仅作用于测试工具 test-exclude 8.0.0。 |

### PP-OCRv6 校对界面

审查真实截图时发现，900 像素的图片在左侧缩至 529 像素，右侧仍按原宽度显示，校对文字被限制在 14 像素。三页 PDF 的左右滚动也没有同步。调整后，图片与校对层按实际显示尺寸对齐，原图的点击区域随缩放更新。只有完整、顺序一致且每页都有图像的 PDF 才同步两侧滚动。JSON 和部分解析结果保持独立。

在 Windows 原生 PP 服务上用三种浏览器复验，四种窗口宽度下两侧图片大小一致，文字点击区域与原图定位框的偏差小于 1.1 个 CSS 像素。三页 PDF 先从左侧滚到 780，再从右侧滚到 1010，另一侧位置均匹配。此项发生在 Docker 验收之后，更新静态资源的部署需重建 Web 镜像。

### 隔离验收

在 Windows Docker Desktop 的 Linux amd64 环境使用独立项目名、回环端口和命名卷。检查冷启动、模型缓存、已有历史任务重建、空卷再次启动，并分别从 Windows 和 Linux 提交测试文档。Office 不暴露宿主端口。Web、OCR 和转换器均无 Docker socket，根文件系统只读，丢弃附加 capabilities 并启用 `no-new-privileges`。Office 进程为 UID 10001。Web 与 OCR 为兼容已有数据卷仍为容器内 UID 0。相关权限语义见 [Docker Compose 服务规范](https://docs.docker.com/reference/compose-file/services/)。

- 两份同名、内容不同的 Word 文件并发转换后，各自保留独有标记和只写在原生公式中的数字。Windows 独立 LibreOffice 为 26.8.4，容器为 26.8.3.1。
- 浏览器把中英文样例的第二行改为“中文校对完成”。重建后核验页面、存储记录、原文件字节、DOCX 和可搜索 PDF 均符合预期。
- 验收后按项目标签与清单清理本轮资源。比对原有容器、卷、网络、镜像标签与镜像 ID，均保持一致。Docker 的常规构建缓存可能继续占用空间。

## 五、依赖审计与发布条件

**严格审计保持失败。** 审计按 2026 年 12 月 23 日的包索引与告警库记录，之后可能变化。下面三种来源分别列出，不把重复的告警相加。

1. 用 [审计脚本](../scripts/audit-dependencies.sh)重新解析 Linux 开发与 CPU 服务环境各 1 组，Apple Silicon 的 Paddle、MLX、Ovis、HPD、Unlimited 各用 Python 3.12 和 3.13 解析，共 12 组。每组均只报告 Pillow 13.0.0 的 [CVE-2026-137940](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9)。告警涉及 ImageMath 整数运算，审查时没有上游修复版。未在项目自有代码中找到对应 ImageMath 调用。依赖间接调用和其他输入仍有风险，保留告警，不加忽略列表。
2. 对实际运行的 Linux Web、OCR、Office 镜像分别导出 39、104、15 个 Python 包。原始 slim 基础环境带 pip 25.0.1，已在构建时用 SHA-256 固定 [pip 26.3.1](https://pypi.org/project/pip/26.3.1/)，并运行 `pip check`。复扫结果为 Web 和 OCR 各剩上述同一条 Pillow 告警，Office 的 Python 包为 0 条。此结果不涵盖 Debian 系统包、LibreOffice 本体或 CUDA 驱动。
3. 另用 uv 0.14.0 对 GPU Dockerfile 中的 Python 依赖做 Linux x86-64、Python 3.12 的 PyPI 解析，按单个配置去重告警 ID。移除 CUDA 构建后缀，不包含自定义 wheel、Git 源、基础镜像、Paddle 官方 GPU 服务、HPD 推理服务或 SGLang 定制包，因此属于依赖风险预估。真实 GPU 镜像需另行构建并扫描。

| GPU 相关配置的 PyPI 解析 | 包数 | 去重告警 ID 数 | 优先处理 |
| --- | ---: | ---: | --- |
| OvisOCR3 默认 vLLM | 201 | 66 | vLLM 0.22.1、Torch 2.11、Transformers 5.14.1、setuptools、diskcache 与 Pillow |
| NaviDC 默认 vLLM | 178 | 91 | vLLM 0.11.0、Torch 2.8、Transformers 4.57.1 等 |
| OvisOCR3 旧卡 Transformers | 72 | 1 | Pillow |
| Unlimited-OCR-2 的 Transformers | 84 | 1 | Pillow |
| HPD HTTP 适配层 | 18 | 1 | Pillow |

本轮已更新 [uv](https://osv.dev/vulnerability/PYSEC-2026-4321)、[pypdf](https://github.com/advisories/GHSA-vxwm-8m4v-3m2w) 等依赖，Unlimited 的专用 Transformers 镜像与独立原生环境都固定在 5.27.1。Controller 与 Compose 共同使用新标签 `pandocr-unlimited-ocr2-transformers:hf5.27.1`，避免继续使用本机旧依赖层。官方 SGLang wheel 独立维护。旧 vLLM 组合与 CUDA、Torch 和模型远端实现相互制约，本轮没有在缺少相应显卡的情况下直接替换其推理栈。

**发布前应补齐的证据**

- 对受影响运行环境限制网络暴露和输入来源，优先在隔离环境处理可信文档。Pillow 发布修复后，重建涉及镜像，重跑 12 个依赖配置和实际镜像审计。Ovis、NaviDC 的默认 vLLM 组合需独立安排兼容升级、构建、包清单、系统包与运行验证，风险未处置前不建议对外开放。
- 在 Apple Silicon 真机执行 MLX、MPS、原生 Paddle 的安装、启停、切换、下载和长文档测试。现有脚本、依赖解析与进程模拟不能证明实际硬件可用。
- 在受支持的 RTX 30/40 和 RTX 50 系列验证对应镜像的 CUDA、显存、[容器 GPU 透传](https://docs.docker.com/compose/how-tos/gpu-support/)、显存释放和控制器切换，覆盖 vLLM、SGLang、HPD MTP 和 CUDA 13 的 Unlimited Transformers。补测 Word、WPS 和 Safari 真机。
- 质量对标可按 [OmniDocBench](https://github.com/opendatalab/OmniDocBench) 的固定版本和授权数据建立可复跑基线，分语言和版面记录文本编辑距离、表格 TEDS、公式相似度和阅读顺序。另按目标机器实测冷启动、首个结果、长文档吞吐、P50/P95 延迟、峰值内存和失败率。此次小样本没有这些排名或容量结论。

## 六、复验命令

在干净副本的独立 Python 3.12 环境中运行。以下命令使用 Bash，Windows 可在 Git Bash 下运行。依赖审计需要联网，有未修复项时应返回非零状态。

```bash
python -m pip install -r requirements-dev.txt uv==0.14.0
npm ci --ignore-scripts
PYTHON_BIN=python bash scripts/check-local.sh
PYTHON_BIN=python bash scripts/check-coverage.sh
npm run audit:dependencies
npm audit signatures
PYTHON_BIN=python bash scripts/audit-dependencies.sh dev 3.12
```

完整的 Python 配置遍历见 [CI](../.github/workflows/ci.yml)。用独立名称、空闲端口和测试数据卷验证 CPU 与 Office，避免覆盖日常任务。`down` 默认保留卷。

```bash
export PANDOCR_CPU_PORT=28779
dc=(docker compose -p pandocr-verification -f docker-compose.cpu.yml -f docker-compose.cpu-office.yml)
"${dc[@]}" up -d --build --wait --wait-timeout 1200
python scripts/smoke-cpu.py --office --url http://127.0.0.1:28779
python -m scripts.ocr_smoke --model pp-ocrv6 --url http://127.0.0.1:28779
python -m playwright install --only-shell chromium
python scripts/smoke-ui.py --accessibility --url http://127.0.0.1:28779
"${dc[@]}" down
```

验证其他模型时，先在测试实例中启用目标模型。`scripts.ocr_smoke` 不切换后台模型。`unlimited-ocr` 还要求普通和流式的最终正文一致。若启用认证，请用环境变量 `PANDOCR_API_TOKEN` 配置测试客户端。

```bash
python -m scripts.ocr_smoke --model paddleocr-vl-1.8
python scripts/smoke-cpu.py --model paddleocr-vl-1.8
```

更换模型 ID 后可复验同一组文档。Ovis 的专用任务见 [OvisOCR3 说明](../OVISOCR3_DEPLOY.md)。更多入口参见 [CPU 部署](cpu.md)、[兼容表](compatibility.md)、[贡献说明](../CONTRIBUTING.md)和[发布流程](../RELEASING.md)。
