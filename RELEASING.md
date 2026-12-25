# Release 流程

当前 Windows/Linux 默认产品线包含六个模型：PaddleOCR-VL 1.8、PP-OCRv6、Unlimited-OCR-2、OvisOCR3、HPD-Parsing 和 NaviDC-OCR。Unlimited-OCR-2 已替换第一代，支持 Transformers 和官方专用 SGLang 后端。发布前分别核验两条路线；原生 macOS MPS 尚未完成第二代验收。

## 发布前

核对[代码与适配审查报告](docs/project-review-2026-12-23.md)和 [Issue 验证记录](docs/issue-validation.md)。在干净的 CPU 环境中用与 CI 相同的 Office 叠加配置验收。只测图片与 PDF 时可省略第二个 Compose 文件和 `--office`。

```sh
python -m pip install -r requirements.txt -r requirements-ovisocr3-render.txt
python -m playwright install --only-shell chromium
npm ci --ignore-scripts
docker compose -f docker-compose.cpu.yml -f docker-compose.cpu-office.yml up -d --build --wait --wait-timeout 1200
python scripts/smoke-cpu.py --office
python -m scripts.ocr_smoke --model pp-ocrv6
python scripts/smoke-ui.py --accessibility
```

1. 更新 `CHANGELOG.md`，并把 `env.txt`、`env.docker`、`Dockerfile` 和 `docker-compose.yml` 中的 `PANDOCR_APP_VERSION` 改成新版本号。
2. 确认 README 中模型数量、硬件要求和命令一致。
3. 确认 `README.md`、`README.en.md`、`QUICKSTART.md` 和 `docs/compatibility.md` 的支持矩阵一致。
4. 修改过 `requirements.txt`、`requirements-office.txt`、`requirements-hpd-adapter.txt` 或 `requirements-paddle-serving.txt` 时，运行 `bash scripts/update-locks.sh`。加 `--upgrade` 可同时更新间接依赖。镜像只安装 `requirements-*.lock` 中带哈希的版本。
5. 执行：

```bash
make check
PYTHON_BIN=python bash scripts/check-coverage.sh
```

6. 确认 `main` 的 CI 和 Dependency audit 都通过，并准备界面截图和至少一份真实硬件报告。
7. 在 `main` 上创建 tag：

```bash
git tag -a v0.2.0 -m "PaddleOCR Local v0.2.0"
git push origin v0.2.0
```

## Tag 触发的流程

1. 检查 tag 格式、是否在 `main` 上，以及版本号是否与 `env.txt` 一致。
2. 重新运行全部测试和依赖审计，任何一项失败都不会发布。
3. 构建 Web/控制器、Office 转换器和 HPD-Parsing 适配器镜像，扫描有修复版的严重漏洞，附上 SBOM 和构建来源证明。
4. 三个镜像都成功后，才一起打上版本标签，并创建 GitHub Release，其中列出每个镜像的 digest。

`v0.3.0-rc.1` 这类带连字符的 tag 会标为 Pre-release。只有最高的正式版本才更新 `latest`。

NaviDC-OCR 依赖的 vLLM 版本有已知漏洞，因此不发布它的镜像，由用户在本机构建，端口也只绑定到本机。换用新版本需要在真实显卡上重新验收。

审计覆盖 Web、Office 转换器、HPD-Parsing 适配器、CPU 识别服务和 macOS 环境，不包括基于 PyTorch、vLLM 和 SGLang 的 GPU 镜像。暂时没有修复版、且确认用不到的漏洞记录在 `scripts/audit-exceptions.txt`，每条都有到期日。

## 使用预构建镜像

镜像在首个正式版本发布后才可用，此前请用 `build` 和 `deploy` 脚本在本机构建。发布后把版本号设为要使用的版本：

```bash
export PANDOCR_IMAGE_TAG=v0.2.0
export COMPOSE_FILE=docker-compose.yml:docker-compose.release.yml
services="pandocr-controller pandocr-office-converter pandocr-web"
bash scripts/compose.sh up -d --no-start $services paddleocr-vlm-server paddleocr-vl-api
bash scripts/compose.sh start $services
```

Windows 的 `COMPOSE_FILE` 用分号分隔两个文件名。其余模型使用官方镜像或在本机构建。预构建镜像不包含第三方模型权重。可以用 `gh attestation verify oci://ghcr.io/chen010325/paddleocr-local-web:v0.2.0 --repo CHEN010325/paddleocr-local` 核对镜像来源。
