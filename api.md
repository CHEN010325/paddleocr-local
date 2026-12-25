# PaddleOCR Local 统一接口

推荐新集成使用 `POST /api/parse`，在 multipart 表单中通过 `modelId` 选择模型：

```bash
curl http://127.0.0.1:8000/api/parse \
  -H "Authorization: Bearer $PANDOCR_API_TOKEN" \
  -F "modelId=pp-ocrv6" \
  -F "fileType=0" \
  -F "file=@document.pdf"
```

也可以发送 JSON；此时 `image` 必须是纯 Base64 或 `data:` URL，`modelId` 可选（省略时使用服务端默认模型）：

```bash
curl http://127.0.0.1:8000/api/parse \
  -H "Authorization: Bearer $PANDOCR_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"modelId":"hpd-parsing","fileType":1,"image":"<BASE64>"}'
```

可用模型和对应状态：

```bash
curl http://127.0.0.1:8000/api/models
curl http://127.0.0.1:8000/api/model-runtime
```

接口只调用已经启用并就绪的模型；部署和启动可通过 WebUI、CLI 或 `/api/model-runtime/deploy`、`/api/model-runtime/switch` 完成。仓库内的完整 OpenAPI 快照见 `webui-openapi.json`，运行服务后始终可从 `/api/openapi.json` 获取同一份契约。交互式 `/docs` 和 `/redoc` 默认关闭，仅在设置 `PANDOCR_ENABLE_API_DOCS=1` 后启用；`/api/models` 的 `apiDocsEnabled` 字段可用于确认当前开关状态。

## 响应

所有模型返回相同的结构：

```json
{
  "markdown": "整份文档的 Markdown，图片以相对路径引用",
  "images": {"images/figure_1.jpg": "<BASE64>"},
  "layoutParsingResults": [
    {
      "markdown": {"text": "第一页的 Markdown", "images": {"images/figure_1.jpg": "<BASE64>"}}
    }
  ]
}
```

- `layoutParsingResults` 按页序排列，每页一项，页数与输入一致。除 `markdown` 外的字段因模型而异，例如 PaddleOCR 的 `prunedResult`，或其他模型的 `parsing_res_list`、`width`、`height`。
- `markdown` 可能与逐页文本不同，例如合并了跨页表格。
- `warnings` 只在有提示时出现，例如写错而被忽略的参数名。

页数超过模型单次上限的 PDF 由服务端分段识别，再合并成一份结果：页号连续，图片名不冲突。上限见 `/api/models` 中的 `capabilities.maxPages`。整个过程占用同一个识别名额，请把客户端超时设得足够长。客户端断开连接会停止识别。

## 错误

失败时返回对应的状态码和 `{"detail": "原因"}`。

| 状态码 | 含义 | 建议 |
| --- | --- | --- |
| 400 | 文件损坏、加密或为空，或模型未启用 | 换文件或模型，重试无效 |
| 401 | 缺少 API Token 或 Token 错误 | 检查 `Authorization` 头 |
| 409 | 正在切换模型，或另一个模型正在识别 | 稍后重试 |
| 413 | 文件超过大小限制 | 拆分文件，或调整 `PANDOCR_MAX_UPLOAD_MB` |
| 422 | 参数无效，`detail` 列出参数名 | 修正参数 |
| 429 | 识别任务过多 | 稍后重试 |
| 502 | 模型服务出错、结果缺页或被截断 | 查看 `detail`，必要时减少页数 |
| 503 | 所选模型未就绪 | 启动模型后重试 |
| 504 | 模型服务超时 | 减少页数，或调整 `PADDLE_REQUEST_TIMEOUT` |

响应头 `X-Request-ID` 与服务日志中的编号一致，可用来查找对应的日志。

## 参数

表单和 JSON 使用相同的名称。不适用于所选模型的参数会被忽略。

| 参数 | 类型 | 默认值 | 适用模型与作用 |
| --- | --- | --- | --- |
| `modelId` | 字符串 | 服务端默认模型 | 全部 |
| `fileType` | `0` PDF，`1` 图片 | 按内容判断 | 全部 |
| `pages` | 页码，如 `1-3,8,20-` | 全部页 | 全部，仅 PDF。`20-` 表示第 20 页到最后，响应中的 `pages` 列出实际页码 |
| `useDocOrientationClassify` | 布尔 | `false` | PaddleOCR：转正整页 |
| `useDocUnwarping` | 布尔 | `false` | PaddleOCR：展平弯曲的页面 |
| `useTextlineOrientation` | 布尔 | `false` | PP-OCRv6：识别倒置的文字行 |
| `visualize` | 布尔 | PaddleOCR-VL 由服务决定，PP-OCRv6 为 `false` | PaddleOCR：在结果中附带标注图 |
| `useLayoutDetection` | 布尔 | `true` | PaddleOCR-VL：检测版面 |
| `promptLabel` | `ocr`、`formula`、`table`、`chart`、`seal`、`spotting` | `ocr` | PaddleOCR-VL：关闭版面检测时，说明整张图是什么 |
| `useLayoutDeform` | 布尔 | 由服务决定 | PaddleOCR-VL：几何矫正 |
| `useChartRecognition` | 布尔 | `false` | PaddleOCR-VL：把图表转为表格 |
| `useSealRecognition` | 布尔 | `true` | PaddleOCR-VL：识别印章 |
| `formatBlockContent` | 布尔 | `true` | PaddleOCR-VL：版面块内容使用 Markdown |
| `showFormulaNumber` | 布尔 | `true` | PaddleOCR-VL：保留公式编号 |
| `restructurePages`、`mergeTables`、`relevelTitles` | 布尔 | 见下文 | PaddleOCR-VL：跨页整理 |
| `markdownIgnoreLabels` | 字符串数组 | `[]` | PaddleOCR-VL、NaviDC-OCR：从 Markdown 中去掉的版面类别，例如 `["header","footer"]` |
| `layoutThreshold` | 数字，或“类别编号到数字”的对象 | 由服务决定 | PaddleOCR-VL |
| `layoutNms` | 布尔 | 由服务决定 | PaddleOCR-VL |
| `layoutUnclipRatio` | 数字、两个数字的数组，或对象 | 由服务决定 | PaddleOCR-VL |
| `layoutMergeBboxesMode` | `large`、`small`、`union`，或对象 | 由服务决定 | PaddleOCR-VL |
| `repetitionPenalty`、`minPixels`、`maxPixels` | 数字 | 由服务决定 | PaddleOCR-VL |
| `temperature`、`topP` | 数字 | 由服务决定 | PaddleOCR-VL、Unlimited-OCR-2 |
| `task`、`taskOptions`、`crossPageTables` | 见 `/api/ovisocr3/capabilities` | 自动文档解析 | OvisOCR3 |

在表单中，数组和对象写成 JSON 文本，例如 `-F 'layoutThreshold={"0":0.5}'`。`由服务决定` 的参数含义见 [PaddleOCR-VL 官方文档](https://www.paddleocr.ai/latest/version3.x/pipeline_usage/PaddleOCR-VL.html)。模型服务自身的 `/layout-parsing` 是另一套接口，请求和响应格式以该文档为准。

## 任务与导出

WebUI 保存的任务可以用接口读取和导出：

```bash
curl http://127.0.0.1:8000/api/tasks -H "Authorization: Bearer $PANDOCR_API_TOKEN"
curl http://127.0.0.1:8000/api/tasks/<任务ID>/export/docx \
  -H "Authorization: Bearer $PANDOCR_API_TOKEN" -o result.docx
```

`GET /api/tasks?q=关键词` 只返回文件名或识别内容包含关键词的任务，`excerpt` 是内容中匹配处的片段。

导出格式为 `docx`、`xlsx`、`csv`（全部表格）和 `searchable-pdf`。`/api/parse` 的结果只返回给调用方，不会成为任务。

Office 文件先通过 `POST /api/convert/to-pdf`（表单字段 `file`）转换为 PDF，再提交识别。

## PaddleOCR-VL 1.8

托管模式的 `modelId=paddleocr-vl-1.8` 对应 `PaddleOCR-VL-1.8-0.9B` 和 `PP-DocLayoutV4`，仍兼容 `paddleocr-vl-1.6`。外部模式的模型 ID 以用户配置为准。

```bash
curl http://127.0.0.1:8000/api/parse \
  -H "Authorization: Bearer $PANDOCR_API_TOKEN" \
  -F "modelId=paddleocr-vl-1.8" -F "file=@document.pdf" \
  -F "useLayoutDeform=true" -F "visualize=false" \
  -F "restructurePages=true" -F "mergeTables=true" -F "relevelTitles=true"
```

`useLayoutDeform` 控制几何矫正。`restructurePages` 默认关闭。开启后，`mergeTables`、`relevelTitles` 分别控制合表和标题分级，默认均为 `true`。整理范围限于同一次 1.8 多页 PDF 请求，分批提交的页面之间不会自动合并。

托管服务先调用一次 `/layout-parsing` 取得原始版面，再将结构和 Markdown 图片交给同路径前缀的 `/restructure-pages`。第二次调用不重复识别 PDF。两步都校验页数，`layoutParsingResults` 保持逐页返回。

- `prunedResult.parsing_res_list` 和 `markdown` 用于阅读和结构化导出。合并表格可能只在第一页保留内容，后续页保留定位框。
- 开启多页整理时，`layoutParsingResults[i].sourceTextBlocks` 保存该页整理前的文字块。构建可搜索 PDF 时按此定位，避免续页文字被写到表格首页。
- 服务不支持 `/restructure-pages`、缺页或返回无效版面结构会收到 HTTP 502，连接或读取超时返回 504。使用自建后端时请先确认支持该接口。

PP-OCRv6 单独按每次最多 10 页拆分 PDF，并按原页序汇总。旧的 `/api/paddleocr-vl-1.6` 路由仍可使用，新调用建议使用 `/api/parse` 和明确的 `modelId`。

## Unlimited-OCR-2 多页结果

`modelId=unlimited-ocr` 时，顶层 `markdown` 是整份文档。`layoutParsingResults[i].markdown` 仅包含该页的正文和图片。模型显式返回 `<PAGE>` 时，分段的原始内容按页保留。多页请求中显式标记数量与输入页数不符会返回 HTTP 502。流式客户端需检查最终事件，不能把部分预览当作完成结果。

没有显式标记时，适配器用版面位置和可用的原文定位文字块。对于缺少标记和版面块的纯文本，整段文字仅出现在首页，后续页保留空结果。此时请使用顶层 `markdown`，避免把正文当作已精确分页的内容。

## OvisOCR3 自动文档解析

`POST /api/parse` 选择 `modelId=ovisocr3`，或使用 `POST /api/ovisocr3`。
不传 `task` 时自动识别页面结构、图表数据、图内文字和票据字段，并重建跨页表格。
工作台不提供独立能力选择。长文档使用缓存逐页结果的文档级增强协议。

`GET /api/ovisocr3/capabilities` 提供底层18个官方诊断工具；显式 `task` / `taskOptions`
继续供开发接口使用。结果字段、分阶段协议及限制见[文档解析说明](OVISOCR3_CAPABILITIES.md)。

## 外部引擎

把 `PANDOCR_ENGINE_CONFIG` 设为一个 JSON 配置文件后，`GET /api/models` 和 `POST /api/parse` 使用你自己部署的服务。模型条目带有 `managed: false` 和能力说明，服务地址和密钥只留在服务端。见[配置、协议与示例](docs/external-engines.md)。
