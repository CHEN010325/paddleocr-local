# CLI 与 Watch Folder

CLI 连接到已经启动的 PaddleOCR Local Web 服务，不会绕过服务端安全限制。

## 查看环境

```bash
python pandocr_cli.py doctor
```

设置了 API Token 时：

```bash
PANDOCR_API_TOKEN=your-token python pandocr_cli.py doctor
```

## 解析文件

```bash
python pandocr_cli.py parse invoice.pdf --model pp-ocrv6 --output output/cli
```

一次解析多个文件：

```bash
python pandocr_cli.py parse docs/a.pdf docs/b.png --model ovisocr2
```

如果模型尚未部署，可以显式允许部署：

```bash
python pandocr_cli.py parse invoice.pdf --model ovisocr2 --deploy
```

每个文件输出 `.md` 和原始 `.json`。图片放在对应的 `.assets` 目录。所有内容先写入临时目录，写入成功后逐个替换。若替换时遇到文件占用等错误，客户端会尝试恢复这次已替换的文件。

省略 `--model` 时，`parse` 优先选用托管的 PaddleOCR-VL 1.8，`watch` 优先选用托管的 PP-OCRv6。目标模型不在目录中或工作台使用外部引擎时，按服务端默认模型处理。

托管模式下优先使用 `paddleocr-vl-1.8` 和 `ovisocr2`。旧 ID `paddleocr-vl-1.6` 解析为 1.8，`ovisocr3` 解析为 OvisOCR3 的兼容 ID `ovisocr2`。[外部 API 模式](docs/external-engines.md)按配置中的 ID 原样匹配，不自动部署或切换远端服务。

## 多模型对比

```bash
python pandocr_cli.py compare paper.pdf \
  --models paddleocr-vl-1.8,ovisocr2,hpd-parsing \
  --output output/compare
```

CLI 会顺序切换模型，适合单 GPU，并生成 `paper.comparison.md` 与 `paper.comparison.json`。

## 目录监听

处理目录中现有文件后持续等待新文件：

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

建议将输出目录单独放置。递归监听会跳过监听目录下的输出子目录，避免重复处理。`--once` 遇到处理失败会返回非零退出码，便于定时任务报告错误。

可使用 `PANDOCR_URL` 指向局域网服务。公网或局域网部署必须启用 API Token，并通过反向代理配置 TLS 和额外访问控制。
