.PHONY: help doctor check build deploy up down restart logs logs-web logs-api test clean status shell-web shell-api mac-one-click mac-setup mac-setup-mlx mac-setup-unlimited-ocr mac-up mac-up-mlx mac-up-unlimited-ocr mac-down mac-test mac-test-mlx mac-test-unlimited-ocr mac-logs

# 环境文件：默认沿用当前部署，否则按显卡选择。指定其他文件：make deploy ENV=my.env
ENV ?=
# macOS 模型：paddleocr-vl-1.8、pp-ocrv6、unlimited-ocr、ovisocr3、hpd-parsing
MODEL ?= paddleocr-vl-1.8
COMPOSE = bash scripts/compose.sh

# 默认目标
help:
	@echo "PaddleOCR Local - 可用命令:"
	@echo ""
	@echo "  make doctor     - 检查一键部署所需环境"
	@echo "  make check      - 运行本地质量门禁"
	@echo "  make build      - 构建 NVIDIA Docker 镜像"
	@echo "  make deploy     - 部署 NVIDIA Docker 服务"
	@echo "  make up         - 启动 NVIDIA Docker 服务"
	@echo "  make down       - 停止 NVIDIA Docker 服务"
	@echo "  make restart    - 重启 NVIDIA Docker 服务"
	@echo "  make logs       - 查看 NVIDIA Docker 实时日志"
	@echo "  make test       - 测试 NVIDIA Docker 服务连接"
	@echo "  make clean      - 删除本项目的容器和本地镜像（保留数据）"
	@echo "  make mac-one-click - Apple Silicon 一键部署并打开 WebUI"
	@echo "  make mac-setup  - 安装 Apple Silicon 本地环境"
	@echo "  make mac-setup-mlx - 安装 Apple Silicon MLX-VLM 提速环境"
	@echo "  make mac-setup-unlimited-ocr - 安装 Unlimited-OCR-2 隔离环境（原生 MPS 未验收）"
	@echo "  make mac-up     - 启动 Apple Silicon 本地服务"
	@echo "  make mac-up-mlx - 启动 Apple Silicon MLX-VLM 提速服务"
	@echo "  make mac-up-unlimited-ocr - 启动服务并启用 Unlimited-OCR-2（原生 MPS 未验收）"
	@echo "  make mac-down   - 停止 Apple Silicon 本地服务"
	@echo "  make mac-test   - 测试 Apple Silicon 本地服务"
	@echo "  make mac-test-mlx - 测试 Apple Silicon MLX-VLM 服务"
	@echo "  make mac-test-unlimited-ocr - 检查 Unlimited-OCR-2 接入（原生 MPS 未验收）"
	@echo "  make mac-logs   - 查看 Apple Silicon 本地日志"
	@echo ""

doctor:
	bash scripts/doctor.sh

check:
	bash scripts/check-local.sh

# 构建镜像
build:
	bash build.sh $(ENV)

# 部署（构建 + 启动）
deploy: build up

# 启动服务
up:
	bash deploy.sh $(ENV)

# 停止服务
down:
	$(COMPOSE) down

# 重启服务
restart:
	$(COMPOSE) restart pandocr-web

# 查看日志
logs:
	$(COMPOSE) logs -f

# 只查看前端日志
logs-web:
	$(COMPOSE) logs -f pandocr-web

# 只查看 API 日志
logs-api:
	$(COMPOSE) logs -f paddleocr-vl-api

# 测试连接
test:
	bash test-connection.sh $(ENV)

# 只删除本项目的容器、网络和本地构建的镜像，任务数据和模型缓存保留
clean:
	$(COMPOSE) down --remove-orphans --rmi local

# 查看服务状态
status:
	$(COMPOSE) ps -a

# 进入前端容器
shell-web:
	$(COMPOSE) exec pandocr-web /bin/bash

# 进入 API 容器
shell-api:
	$(COMPOSE) exec paddleocr-vl-api /bin/bash

# Apple Silicon 本地部署
mac-one-click:
	bash scripts/macos-one-click.sh

mac-setup:
	bash scripts/setup-macos.sh

mac-setup-mlx:
	INSTALL_MLX_VLM=1 bash scripts/setup-macos.sh

mac-setup-unlimited-ocr:
	bash scripts/setup-macos-unlimited-ocr.sh

mac-up:
	PANDOCR_ACTIVE_MODEL_ON_START=$(MODEL) bash scripts/start-macos.sh

mac-up-mlx:
	PANDOCR_ACTIVE_MODEL_ON_START=paddleocr-vl-1.8 PANDOCR_MACOS_BACKEND=mlx bash scripts/start-macos.sh

mac-up-unlimited-ocr:
	PANDOCR_ACTIVE_MODEL_ON_START=unlimited-ocr bash scripts/start-macos.sh

mac-down:
	bash scripts/stop-macos.sh

mac-test:
	PANDOCR_ACTIVE_MODEL_ON_START=$(MODEL) bash scripts/test-macos.sh

mac-test-mlx:
	PANDOCR_ACTIVE_MODEL_ON_START=paddleocr-vl-1.8 PANDOCR_MACOS_BACKEND=mlx bash scripts/test-macos.sh

mac-test-unlimited-ocr:
	PANDOCR_ACTIVE_MODEL_ON_START=unlimited-ocr bash scripts/test-macos.sh

mac-logs:
	tail -F logs/*.log
