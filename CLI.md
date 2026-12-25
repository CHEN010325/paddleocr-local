# CLI 与 Watch Folder

CLI 连接到已经启动的 PaddleOCR Local Web 服务，不会绕过服务端安全限制。它需要项目的 Python 依赖（`pip install -r requirements.txt`）。

## 查看环境

```bash
python pandocr_cli.py doctor
```

设置了 API Token 时，用环境变量传入：

```bash
PANDOCR_API_TOKEN=your-token python pandocr_cli.py doctor
```

PowerShell 的写法是先执行 `$env:PANDOCR_API_TOKEN = "your-token"`，再运行命令。

CLI 不使用系统代理和 `HTTP_PROXY`，以免把文档和 Token 发给上网用的代理。确实要经过代理时，用 `--proxy` 或 `PANDOCR_PROXY` 指定。

## 解析文件

```bash
python pandocr_cli.py parse invoice.pdf --model pp-ocrv6 --output output/cli
```

一次解析多个文件：

```bash
python pandocr_cli.py parse docs/a.pdf docs/b.png --model ovisocr2
```

- 只解析部分页时加 `--pages 1-3,8,20-`（`20-` 表示第 20 页到最后）。结果写到 `文件名.模型.p1-3_8_20-.md`，不覆盖整份文档的结果。
- 每个文件在标准输出打印一行 JSON。某个文件失败时会写明原因，并继续处理其余文件，最后返回退出码 1。加 `--fail-fast` 会在第一个失败处停止。
- 模型正在加载，或其他识别还没结束时，CLI 会等待，最长一小时。
- 页数超过模型单次上限（通常是 50 页）的 PDF，由服务端自动分段识别，再按页序合并。

如果模型尚未部署，可以显式允许部署：

```bash
python pandocr_cli.py parse invoice.pdf --model ovisocr2 --deploy
```

省略 `--model` 时，`parse` 优先选用托管的 PaddleOCR-VL 1.8，`watch` 优先选用托管的 PP-OCRv6。目标模型不在目录中或工作台使用外部引擎时，按服务端默认模型处理。

托管模式下优先使用 `paddleocr-vl-1.8` 和 `ovisocr2`。旧 ID `paddleocr-vl-1.6` 解析为 1.8，`ovisocr3` 解析为 OvisOCR3 的兼容 ID `ovisocr2`。[外部 API 模式](docs/external-engines.md)按配置中的 ID 原样匹配，不自动部署或切换远端服务。

## 输出文件

每个文件输出 `文件名.模型.md` 和原始结果 `文件名.模型.json`，图片放在对应的 `.assets` 目录。

- 内容先写入临时目录，全部写好后再逐个替换。替换时遇到文件占用等错误，会恢复这次已替换的文件。
- 不同目录的同名文件使用不同的输出名，再次运行时名称不变。对应关系记录在输出目录的 `.pandocr-state.json`，删除它会丢失这些记录。
- 写出后被人工修改过的 `.md` 不会丢失：再次解析时，修改过的版本另存为 `文件名.模型.edited-时间.md`。
- 重新解析后，上一版结果中不再使用的图片会从 `.assets` 删除。
- 服务端返回图片网址时，Markdown 直接引用该网址，CLI 不下载图片。

## 多模型对比

```bash
python pandocr_cli.py compare paper.pdf \
  --models paddleocr-vl-1.8,ovisocr2,hpd-parsing \
  --output output/compare
```

CLI 会顺序切换模型，适合单 GPU，并生成 `paper.comparison.md` 与 `paper.comparison.json`。报告中的 `Parse time` 只包含识别请求本身，启动模型的时间单独列出。Office 文件只转换一次。

## 目录监听

处理目录中的文件后持续等待新文件，按 Ctrl+C 停止：

```bash
python pandocr_cli.py watch incoming --model pp-ocrv6 --output parsed
```

递归扫描：

```bash
python pandocr_cli.py watch incoming --recursive
```

只扫描一次，适合定时任务：

```bash
python pandocr_cli.py watch incoming --once
```

- 已处理且没有变化的文件不会重新识别，重启后也一样。加 `--force` 可全部重新解析。删除某个输出的 `.md` 会让对应文件重新解析。
- 服务暂时不可用时会重试，间隔逐渐加长，最长 10 分钟。损坏、加密或超过大小限制的文件只报告一次，内容变化后才会再试。
- `--once` 遇到处理失败会返回非零退出码，便于定时任务报告错误。
- 隐藏文件和 Office 打开文档时产生的 `~$` 锁文件会跳过。
- 建议将输出目录单独放置。递归监听会跳过监听目录下的输出子目录，避免重复处理。

可使用 `PANDOCR_URL` 指向局域网服务。公网或局域网部署必须启用 API Token，并通过反向代理配置 TLS 和额外访问控制。
