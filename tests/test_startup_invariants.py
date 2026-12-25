import os
import re
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def read(relative_path: str) -> str:
    return (ROOT / relative_path).read_text(encoding="utf-8")


def test_tracked_gitlinks_have_gitmodules_paths_and_urls():
    tracked = subprocess.run(
        ["git", "ls-files", "--stage"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout.splitlines()
    gitlinks = {
        line.split(maxsplit=3)[3]
        for line in tracked
        if line.startswith("160000 ")
    }
    if not gitlinks:
        return

    gitmodules = ROOT / ".gitmodules"
    assert gitmodules.is_file(), f"tracked gitlinks lack .gitmodules: {sorted(gitlinks)}"
    configured_paths = set()
    for block in re.findall(
        r'^\[submodule "[^"]+"\]\s*\n(?P<body>.*?)(?=^\[|\Z)',
        gitmodules.read_text(encoding="utf-8"),
        re.MULTILINE | re.DOTALL,
    ):
        path = re.search(r"^\s*path\s*=\s*(.+?)\s*$", block, re.MULTILINE)
        url = re.search(r"^\s*url\s*=\s*(.+?)\s*$", block, re.MULTILINE)
        if path:
            assert url and url.group(1).strip(), f"submodule path lacks a URL: {path.group(1)}"
            configured_paths.add(path.group(1))
    assert gitlinks <= configured_paths, (
        f"tracked gitlinks lack .gitmodules path entries: {sorted(gitlinks - configured_paths)}"
    )


def compose_service_block(compose: str, service: str) -> str:
    match = re.search(
        rf"^  {re.escape(service)}:\s*\n(?P<body>.*?)(?=^  [A-Za-z0-9][A-Za-z0-9_-]*:\s*\n|\Z)",
        compose,
        re.MULTILINE | re.DOTALL,
    )
    assert match, f"missing Compose service: {service}"
    return match.group("body")


def test_every_model_service_requires_its_logical_model_profile():
    compose = read("docker-compose.yml")
    expected_profiles = {
        "paddleocr-vlm-server": "paddleocr-vl",
        "paddleocr-vl-api": "paddleocr-vl",
        "paddleocr-ocr-api": "pp-ocrv6",
        "unlimited-ocr-sglang": "unlimited-ocr",
        "unlimited-ocr-api": "unlimited-ocr",
        "ovisocr2-api": "ovisocr2",
        "hpd-parsing-server": "hpd-parsing",
        "hpd-parsing-api": "hpd-parsing",
        "navidc-ocr-api": "navidc-ocr",
    }
    for service, profile in expected_profiles.items():
        block = compose_service_block(compose, service)
        assert f'profiles: ["{profile}"]' in block


def test_windows_local_build_embeds_non_secret_version_metadata():
    compose = read("docker-compose.yml")
    web = compose_service_block(compose, "pandocr-web")
    controller = compose_service_block(compose, "pandocr-controller")
    dockerfile = read("Dockerfile")
    release_workflow = read(".github/workflows/release.yml")
    for service_block in (web, controller):
        assert "PANDOCR_APP_VERSION: ${PANDOCR_APP_VERSION:-0.2.0}" in service_block
        assert "PANDOCR_GIT_COMMIT: ${PANDOCR_GIT_COMMIT:-}" in service_block
    assert "ARG PANDOCR_APP_VERSION=0.2.0" in dockerfile
    assert "ARG PANDOCR_GIT_COMMIT=" in dockerfile
    assert "PANDOCR_APP_VERSION=${{ github.ref_name }}" in release_workflow
    assert "PANDOCR_GIT_COMMIT=${{ github.sha }}" in release_workflow
    build_section = web.split("    image:", 1)[0]
    assert "PANDOCR_MODEL_CONTROLLER_TOKEN" not in build_section


def test_browser_entrypoint_revalidates_code_and_escapes_legacy_cache_keys():
    index = read("static/index.html")
    bootstrap = read("static/bootstrap.mjs")
    server = read("server.py")

    bootstrap_version = re.search(r"/static/bootstrap\.mjs\?v=(\d+)", index)
    app_version = re.search(r"\./app\.js\?v=(\d+)", bootstrap)
    assert bootstrap_version and int(bootstrap_version.group(1)) >= 3
    assert app_version and int(app_version.group(1)) >= 101
    for asset_path in (
        "/static/app.js",
        "/static/bootstrap.mjs",
        "/static/i18n.js",
        "/static/index.html",
        "/static/style.css",
    ):
        assert f'"{asset_path}"' in server
    assert 'headers["Cache-Control"] = "no-cache, must-revalidate"' in server


def test_controller_healthcheck_expands_its_internal_token():
    compose = read("docker-compose.yml")
    controller = compose_service_block(compose, "pandocr-controller")
    assert "-H X-Pandocr-Controller-Token:$${PANDOCR_MODEL_CONTROLLER_TOKEN}" in controller
    assert "'X-Pandocr-Controller-Token: $${PANDOCR_MODEL_CONTROLLER_TOKEN}'" not in controller


def test_only_controller_persists_ocr_leases_in_shared_data():
    compose = read("docker-compose.yml")
    controller = compose_service_block(compose, "pandocr-controller")
    web = compose_service_block(compose, "pandocr-web")
    assert "PANDOCR_CONTROLLER_OCR_LEASE_STORE_ENABLED=1" in controller
    assert "PANDOCR_CONTROLLER_OCR_LEASE_STORE_FILE=/app/data/controller-ocr-leases.json" in controller
    assert "PANDOCR_CONTROLLER_OCR_LEASE_TTL_SECONDS=${PANDOCR_CONTROLLER_OCR_LEASE_TTL_SECONDS:-0}" in controller
    assert "PANDOCR_CONTROLLER_OCR_LEASE_STORE_ENABLED=1" not in web
    assert "PANDOCR_CONTROLLER_OCR_LEASE_STORE_FILE=" not in web
    assert "PANDOCR_CONTROLLER_OCR_LEASE_TTL_SECONDS=" not in web
    assert "./data:/app/data" in controller


def test_controller_and_web_pin_the_same_hpd_runtime_image():
    compose = read("docker-compose.yml")
    server = read("server.py")
    controller = compose_service_block(compose, "pandocr-controller")
    web = compose_service_block(compose, "pandocr-web")
    pinned_image = (
        "HPD_PARSING_IMAGE=${HPD_PARSING_IMAGE:-"
        "ccr-2vdh3abv-pub.cnc.bj.baidubce.com/paddlepaddle/"
        "hpd-parsing-vllm:latest-nvidia-gpu@"
        "sha256:87496aa5dd702a7df6c70bb00c29d5bf8d1a0f0505d66b613fafa6f71cd72de2}"
    )
    assert pinned_image in controller
    assert pinned_image in web
    assert "sha256:87496aa5dd702a7df6c70bb00c29d5bf8d1a0f0505d66b613fafa6f71cd72de2" in server


def test_unlimited_ocr_sglang_wheel_uses_immutable_verified_upstream_artifact():
    dockerfile = read("Dockerfile.unlimited-ocr-sglang")
    compose = read("docker-compose.yml")
    server = read("server.py")
    for content in (dockerfile, compose, server):
        assert "huggingface.co/baidu/Unlimited-OCR-2/resolve/9cf077c4b206e0e2a31879df937b0b0bcba3661c/" in content
        assert "#sha256=a3f3e2c94e09de90b61b43d01475fd5d1aa818d16eec05204b8079c09c2ba70d" in content
        assert "/resolve/main/" not in content


def test_unlimited_ocr_sglang_uses_digest_pinned_cuda_13_for_sm120():
    dockerfile = read("Dockerfile.unlimited-ocr-sglang")
    compose = read("docker-compose.yml")
    expected_image = (
        "nvidia/cuda:13.0.2-cudnn-devel-ubuntu24.04@"
        "sha256:e071e85c52ad91fc9ea24158ff5330876b2d1a5c4ac83ccc6066976835873c01"
    )
    assert expected_image in dockerfile
    assert expected_image in compose
    assert "nvidia/cuda:12.6.3-cudnn-devel-ubuntu24.04" not in dockerfile
    assert "nvidia/cuda:12.6.3-cudnn-devel-ubuntu24.04" not in compose


def test_navidc_vllm_engine_is_pinned_to_the_configured_model_revision():
    adapter = read("navidc_ocr_adapter.py")
    engine_block = re.search(
        r"AsyncEngineArgs\(\s*model=pinned_model\(MODEL_NAME, MODEL_REVISION\),\s*(?P<body>.*?)\s*\)\)",
        adapter,
        re.DOTALL,
    )
    assert engine_block, "NaviDC vLLM engine arguments are missing"


def test_documented_model_deployments_never_use_bare_compose_up():
    files = (
        "README.md",
        "README.en.md",
        "QUICKSTART.md",
        "DOCKER_DEPLOY.md",
        "docs/QUICK_DEMO.md",
        "SUPPORT.md",
        "RELEASING.md",
        "build.sh",
        "build.bat",
        "deploy.sh",
        "deploy.bat",
        "test-connection.sh",
        "test-connection.bat",
        "Makefile",
    )
    unsafe_patterns = (
        re.compile(r"docker compose(?: --env-file \S+)? up -d --no-start\s*$", re.MULTILINE),
        re.compile(r"docker compose(?: --env-file \S+)? up -d --build(?:\s|$)"),
    )
    for relative_path in files:
        content = read(relative_path)
        for pattern in unsafe_patterns:
            assert not pattern.search(content), f"unsafe bare Compose startup in {relative_path}"


def test_a_single_supported_unlimited_backend_becomes_the_default():
    result = subprocess.run(
        [sys.executable, "-c", "import server; print(server.UNLIMITED_OCR_BACKEND)"], cwd=ROOT, capture_output=True, text=True,
        env={**os.environ, "UNLIMITED_OCR_SUPPORTED_BACKENDS": "sglang", "UNLIMITED_OCR_BACKEND": "", "PANDOCR_ENGINE_CONFIG": ""})
    assert result.stdout.strip().endswith("sglang"), result.stderr
