"""Compare real Compose interpolation to the controller's Docker API payloads.

These tests only call the Compose CLI's local config command. No daemon, models
or running containers are needed.
"""

import importlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
REVISION = "91de80054c23ab4238e3d7073fa2b83c2a7e301e"
OPTIONS = {
    "PANDOCR_GPU_DEVICE_ID": "3",
    "PANDOCR_MAX_CONCURRENT_OCR": "3",
    "PANDOCR_VLLM_RESERVE_MIB": "960",
    "PANDOCR_VLLM_MAX_RATIO": "0.81",
    "PANDOCR_VLLM_PREFERRED_MIB": "8192",
    "OVISOCR3_PDF_DPI": "171",
    "OVISOCR3_MAX_PIXELS": "1048576",
    "OVISOCR3_MAX_RENDER_PIXELS": "16000000",
    "OVISOCR3_MIN_PIXELS": "32768",
    "OVISOCR3_MAX_TOKENS": "12288",
    "OVISOCR3_KV_CACHE_MEMORY_MB": "640",
    "OVISOCR3_MAX_MODEL_LEN": "24576",
    "OVISOCR3_MAX_NUM_SEQS": "2",
    "OVISOCR3_MAX_DOCUMENT_PAGES": "128",
    "OVISOCR3_MAX_PAGES_PER_REQUEST": "19",
    "OVISOCR3_BACKEND": "transformers",
    "OVISOCR3_ATTENTION_IMPLEMENTATION": "sdpa",
    "OVISOCR3_DOCKERFILE": "Dockerfile.ovisocr3-transformers",
    "OVISOCR3_IMAGE": "pandocr-ovisocr3-transformers-cu126:latest",
    "HPD_PARSING_PDF_DPI": "172",
    "HPD_PARSING_MAX_PAGES_PER_REQUEST": "18",
    "HPD_PARSING_MAX_RENDER_PIXELS": "12000000",
    "HPD_PARSING_MAX_CONCURRENCY": "3",
    "HPD_PARSING_MAX_TOKENS": "6144",
    "HPD_PARSING_REQUEST_TIMEOUT": "900",
    "HPD_PARSING_MAX_MODEL_LEN": "18000",
    "HPD_PARSING_GPU_MEMORY_TARGET_MIB": "8192",
    "NAVIDC_OCR_MAX_IMAGE_EDGE": "3200",
    "NAVIDC_OCR_MAX_MODEL_LEN": "21000",
    "NAVIDC_OCR_MAX_CONCURRENCY": "6",
    "NAVIDC_OCR_GPU_MEMORY_UTILIZATION": "0.80",
    "UNLIMITED_OCR_PDF_DPI": "178",
    "UNLIMITED_OCR_MAX_PAGES_PER_REQUEST": "12",
    "UNLIMITED_OCR_SGLANG_PDF_DPI": "144",
    "UNLIMITED_OCR_ENABLE_NO_REPEAT_PROCESSOR": "0",
    "UNLIMITED_OCR_MAX_TOKENS": "21001",
    "UNLIMITED_OCR_SGLANG_MAX_TOKENS": "21002",
    "HF_ENDPOINT": "https://example.invalid",
}


def compose(*files, **options):
    docker = shutil.which("docker")
    if not docker or subprocess.run([docker, "compose", "version"], capture_output=True).returncode:
        pytest.skip("Compose CLI is not installed")
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(
            ("PANDOCR_", "OVISOCR", "UNLIMITED_OCR", "PADDLE", "HPD_PARSING", "NAVIDC_OCR", "COMPOSE_")
        )
    }
    args = [docker, "compose", "--profile", "*"]
    if "docker-compose.yml" in files:
        # The CPU deployment has neither. It must start without them.
        env.update(PANDOCR_MODEL_CONTROLLER_TOKEN="test-token", PANDOCR_IMAGE_TAG="v0.0.0")
        args += ["--env-file", "env.docker"]
    else:
        args += ["--env-file", os.devnull]
    env.update(options)
    for name in files:
        args += ["-f", name]
    run = subprocess.run(
        [*args, "config", "--format", "json"],
        env=env,
        cwd=ROOT,
        capture_output=True,
        encoding="utf-8",
        check=True,
        timeout=40,
    )
    return json.loads(run.stdout.replace("$$", "$"))["services"]  # Compose escapes it in what it prints.


def test_vl18_defaults_do_not_depend_on_env_file():
    services = compose(
        "docker-compose.yml",
        PADDLEOCR_VL_MODEL_NAME="",
        PANDOCR_VLLM_RESERVE_MIB="",
        PANDOCR_VLLM_PREFERRED_MIB="",
    )
    for name in ("pandocr-controller", "paddleocr-vlm-server", "pandocr-web"):
        options = services[name]["environment"]
        assert options["PADDLEOCR_VL_MODEL_NAME"] == "PaddleOCR-VL-1.8-0.9B"
        assert options["PANDOCR_VLLM_RESERVE_MIB"] == "6144"
        assert options["PANDOCR_VLLM_PREFERRED_MIB"] == "8704"


MODEL_SERVICES = [
    "paddleocr-vlm-server", "paddleocr-vl-api", "paddleocr-ocr-api", "hpd-parsing-server", "hpd-parsing-api",
    "ovisocr2-api", "unlimited-ocr-api", "unlimited-ocr-sglang", "navidc-ocr-api",
]


def seconds(duration):
    units = {"h": 3600, "m": 60, "s": 1}
    return sum(int(number) * units[unit] for number, unit in re.findall(r"(\d+)([hms])", duration))


def described_by_compose(service):
    """The settings of a Compose service, in the words of the Docker API."""
    devices = (service.get("deploy") or {}).get("resources", {}).get("reservations", {}).get("devices") or [{}]
    health = service["healthcheck"]
    return {
        "image": service["image"],
        "environment": service["environment"],
        "command": service.get("command"),
        "user": service.get("user"),
        "mounts": {
            (Path(volume["source"]).as_posix(), volume["target"], volume.get("read_only", False))
            for volume in service["volumes"]
        } if service.get("volumes") else set(),
        "ports": {(port["host_ip"], port["published"], port["target"]) for port in service.get("ports", [])},
        "gpu": devices[0].get("device_ids"),
        "capabilities": (service.get("cap_drop"), sorted(service.get("cap_add") or [])),
        "security": service.get("security_opt"),
        "restart": service["restart"],
        "logging": (service["logging"]["driver"], service["logging"]["options"]),
        "shared memory": int(service.get("shm_size") or 0),
        "health": (health["test"], seconds(health["interval"]), seconds(health["timeout"]), health["retries"], seconds(health["start_period"])),
    }


def described_by_controller(payload):
    host, health = payload["HostConfig"], payload["Healthcheck"]
    mounts = set()
    for bind in host["Binds"]:
        source, target, mode = re.fullmatch(r"(.+?):(/[^:]*)(:ro)?", bind).groups()
        mounts.add((source, target, bool(mode)))
    return {
        "image": payload["Image"],
        "environment": dict(item.split("=", 1) for item in payload["Env"]),
        "command": payload.get("Cmd"),
        "user": payload.get("User"),
        "mounts": mounts,
        "ports": {
            (binding["HostIp"], binding["HostPort"], int(port.partition("/")[0]))
            for port, bindings in (host.get("PortBindings") or {}).items() for binding in bindings
        },
        "gpu": (host.get("DeviceRequests") or [{}])[0].get("DeviceIDs"),
        "capabilities": (host["CapDrop"], sorted(host.get("CapAdd") or [])),
        "security": host["SecurityOpt"],
        "restart": host["RestartPolicy"]["Name"],
        "logging": (host["LogConfig"]["Type"], host["LogConfig"]["Config"]),
        "shared memory": host.get("ShmSize", 0),
        "health": (health["Test"], *(health[key] // 10**9 for key in ("Interval", "Timeout")), health["Retries"], health["StartPeriod"] // 10**9),
    }


@pytest.mark.parametrize("options", [{}, OPTIONS], ids=["defaults", "custom"])
@pytest.mark.parametrize("files", [["docker-compose.yml"], ["docker-compose.yml", "docker-compose.release.yml"]], ids=["checkout", "release"])
def test_controller_creates_the_containers_that_compose_describes(tmp_path, options, files):
    services = compose(*files, **options)
    controller = services["pandocr-controller"]["environment"]
    importlib.import_module("server")  # Its compiled dependencies can only be loaded once.
    with (
        patch.dict(os.environ, {**controller, "PANDOCR_TASK_DATA_DIR": str(tmp_path)}, clear=True),
        patch.dict(sys.modules),
    ):
        sys.modules.pop("server", None)
        server = importlib.import_module("server")
        for name in MODEL_SERVICES:
            expected = described_by_compose(services[name])
            actual = described_by_controller(server.container_payload_for(name, host_root=ROOT.as_posix(), network_name="test"))
            if expected["command"] is None:  # Compose uses the command of the image.
                recipe = server.dockerfile_path_for(name).read_text(encoding="utf-8")
                expected["command"] = json.loads(re.search(r"^CMD (.+)$", recipe, re.M)[1])
            for backends in (expected["environment"], actual["environment"]):
                if "UNLIMITED_OCR_SUPPORTED_BACKENDS" in backends:
                    backends["UNLIMITED_OCR_SUPPORTED_BACKENDS"] = " ".join(sorted(backends["UNLIMITED_OCR_SUPPORTED_BACKENDS"].split(",")))
            environment, created = expected.pop("environment"), actual.pop("environment")
            differences = {key: (value, actual[key]) for key, value in expected.items() if value != actual[key]}
            differences |= {
                key: (environment.get(key), created.get(key))
                for key in environment.keys() | created.keys() if environment.get(key) != created.get(key)
            }
            assert not differences, name

    used = {value for name in MODEL_SERVICES for value in services[name]["environment"].values()}
    for key, value in options.items():
        # The rest configures the controller, or names an image.
        if not key.startswith(("PANDOCR_", "OVISOCR3_IMAGE", "OVISOCR3_DOCKERFILE")):
            assert value in used, key


def test_docker_build_context_includes_all_copied_sources():
    import server

    for service in [
        "paddleocr-ocr-api",
        "hpd-parsing-api",
        "ovisocr2-api",
        "navidc-ocr-api",
        "unlimited-ocr-api",
        "unlimited-ocr-sglang",
    ]:
        with tarfile.open(fileobj=io.BytesIO(server.make_docker_build_context(service))) as bundle:
            names = bundle.getnames()
            for line in bundle.extractfile("Dockerfile").read().decode().splitlines():
                if line.startswith("COPY "):
                    for token in line.split()[1:-1]:
                        path = token.removeprefix("./").rstrip("/")
                        assert any(f == path or f.startswith(path + "/") for f in names), (service, path)


def test_compose_development_mounts_and_release_layout():
    services = compose("docker-compose.yml")
    # The adapter needs no access to documents and tasks.
    assert "/app/data" not in {volume["target"] for volume in services["unlimited-ocr-api"]["volumes"]}
    for name in ["pandocr-controller", "pandocr-web", "unlimited-ocr-api"]:
        targets = {volume["target"] for volume in services[name]["volumes"]}
        assert "/app/ocr_pages.py" in targets
        if name != "unlimited-ocr-api":
            assert {
                "/app/ocr_text_layer.py",
                "/app/ocr_engines.py",
                "/app/ocr_assets.py",
                "/app/office_conversion.py",
                "/app/upload_io.py",
            } <= targets
        if name == "pandocr-controller":
            assert "/app/Dockerfile.ovisocr3-transformers" in targets
    assert services["hpd-parsing-server"]["environment"]["HPD_PARSING_MODEL_REVISION"] == REVISION
    release = compose("docker-compose.yml", "docker-compose.release.yml")
    for name in ["pandocr-controller", "pandocr-web", "pandocr-office-converter", "hpd-parsing-api"]:
        assert "build" not in release[name]
        assert release[name]["image"].startswith("ghcr.io/")
    assert set(compose("docker-compose.cpu.yml")) == {"ocr", "web"}


def test_cpu_office_is_optional_and_has_only_the_private_document_network():
    url = "http://custom-converter:8080/convert"
    base = compose("docker-compose.cpu.yml", PANDOCR_OFFICE_CONVERTER_URL=url)
    assert base["web"]["environment"]["PANDOCR_OFFICE_CONVERTER_URL"] == url
    services = compose("docker-compose.cpu.yml", "docker-compose.cpu-office.yml")
    assert set(services) == {"ocr", "web", "office"}
    converter = services["office"]
    shared = compose("docker-compose.yml")["pandocr-office-converter"]
    names = {"image", "container_name", "pull_policy"}
    assert {key: value for key, value in shared.items() if key not in names} == converter
    assert not converter.get("ports") and not converter.get("container_name")
    # Never overwrite an unrelated GPU installation's Office image when
    # building a CPU-only project under a different Compose project name.
    assert not converter.get("image")
    assert converter["build"]["dockerfile"] == "Dockerfile.office-converter"
    assert converter["read_only"] and converter["cap_drop"] == ["ALL"]
    assert set(converter["networks"]) == {"pandocr-document-network"}
    web = services["web"]
    assert set(web["networks"]) == {"default", "pandocr-document-network"}
    assert web["environment"]["PANDOCR_OFFICE_CONVERTER_URL"] == "http://office:8080/convert"
    assert web["depends_on"]["office"]["condition"] == "service_healthy"
    for service in services.values():
        assert "docker.sock" not in json.dumps(service)
        assert not service.get("gpus") and not service.get("deploy")
        assert service["read_only"] and service["cap_drop"] == ["ALL"]
        assert "no-new-privileges:true" in service["security_opt"]
        assert any(mount.startswith("/tmp:") for mount in service["tmpfs"])
    assert services["ocr"]["environment"]["PADDLE_PDX_CACHE_HOME"] == "/root/.paddlex"
    assert services["ocr"]["volumes"][0]["target"] == "/root/.paddlex"
    assert web["volumes"][0]["target"] == "/app/data"
    for path in ["Dockerfile", "Dockerfile.office-converter"]:
        assert "COPY office_conversion.py " in (ROOT / path).read_text()
        assert "COPY upload_io.py " in (ROOT / path).read_text()


def test_cpu_macos_and_gpu_refer_to_the_same_paddle_release():
    versions = (ROOT / "requirements-paddle-serving.txt").read_text()
    mac = (ROOT / "requirements-macos.txt").read_text()
    cpu = (ROOT / "Dockerfile.cpu").read_text()
    gpu = (ROOT / "Dockerfile.ocr").read_text()
    assert "paddlex[ocr,serving]==3.8.0" in versions
    assert "paddleocr[doc-parser]==3.8.0" in mac
    assert "paddlex==3.8.0" in gpu
    assert "-r requirements-paddle-serving.txt" in mac
    assert "-r requirements-cpu.lock" in cpu
    assert "\npaddlex==3.8.0 " in (ROOT / "requirements-cpu.lock").read_text()
    assert "pip check" in cpu
    for filename in ("pipeline_config_ocr_v6.yaml", "pipeline_config_ocr_cpu.yaml"):
        # A direct PaddleX client should not silently lose the last pages either.
        assert "max_num_input_imgs: null" in (ROOT / filename).read_text()


@pytest.mark.parametrize("shell", ["powershell", "pwsh"])
@pytest.mark.parametrize("capability", ["7.0", "7.5", "8.6"])
def test_windows_later_ovis_switch_uses_selected_gpu_and_utf8(tmp_path, shell, capability):
    executable = shutil.which(shell)
    if not executable:
        pytest.skip(f"{shell} unavailable")
    source = ROOT / "scripts"
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for name in ("prepare-runtime-env.ps1", "deployment-common.ps1"):
        shutil.copyfile(source / name, scripts / name)
    base = tmp_path / "settings.env"
    extra = "PANDOCR_WORKDIR=E:/文档/청구서"
    base.write_text((ROOT / "env.docker").read_text(encoding="utf-8") + "\n" + extra + "\n", encoding="utf-8")
    # Use the real launcher defaults and helper definitions without starting Docker.
    prefix, marker, _ = (
        (source / "windows-one-click.ps1")
        .read_text(encoding="utf-8")
        .partition('\ntry {\n    Write-Section "PaddleOCR Local Windows one-click deployment"')
    )
    assert marker
    probe = scripts / "probe.ps1"
    probe.write_text(
        prefix
        + r"""
$script:DeployModelIds = @("pp-ocrv6")
$script:ActiveModel = "pp-ocrv6"
$gpu = [pscustomobject]@{Index=2; ComputeCapability=CAPABILITY}
New-RuntimeEnvFile -BaseEnvFile (Join-Path $script:RepoRoot "settings.env") -Gpu $gpu
""".replace("CAPABILITY", capability),
        encoding="utf-8-sig",
    )
    env = os.environ.copy()
    env.pop("PANDOCR_MODEL_CONTROLLER_TOKEN", None)
    result = subprocess.run(
        [executable, "-NoProfile", "-NonInteractive", "-File", str(probe)],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    contents = (tmp_path / "tmp" / "windows-one-click.env").read_text(encoding="utf-8")
    config = dict(
        line.split("=", 1) for line in contents.splitlines() if "=" in line and not line.startswith("#")
    )
    assert config["PANDOCR_GPU_DEVICE_ID"] == "2"
    assert config["PANDOCR_ACTIVE_MODEL_ON_START"] == "pp-ocrv6"
    assert "ovisocr2" in config["PANDOCR_MODEL_CATALOG"].split(",")
    if float(capability) < 8:
        assert config.get("OVISOCR3_BACKEND") == "transformers"
        assert config["OVISOCR3_DOCKERFILE"] == "Dockerfile.ovisocr3-transformers"
        assert config["OVISOCR3_IMAGE"] == "pandocr-ovisocr3-transformers-cu126:latest"
        assert config["OVISOCR3_TRANSFORMERS_DTYPE"] == "float16"
        assert config["OVISOCR3_MAX_PIXELS"] == "1048576"
        assert config["OVISOCR3_RELEASE_CUDA_CACHE"] == "1"
    else:
        assert config.get("OVISOCR3_BACKEND", "vllm") == "vllm"
    assert extra in contents.splitlines()
    assert not contents.startswith("\ufeff")


def test_slim_images_bootstrap_verified_pip_and_validate_runtime():
    for filename in ("Dockerfile", "Dockerfile.cpu", "Dockerfile.office-converter", "Dockerfile.hpd-parsing-adapter"):
        recipe = (ROOT / filename).read_text()
        assert "COPY requirements-bootstrap.txt " in recipe, filename
        assert "--require-hashes -r requirements-bootstrap.txt" in recipe, filename
        assert "python -m pip check" in recipe, filename
    pin = (ROOT / "requirements-bootstrap.txt").read_text().strip()
    assert re.fullmatch(r"pip==[0-9.]+ --hash=sha256:[0-9a-f]{64}", pin)


def test_ocr2_uses_the_verified_transformers_stack_across_native_and_cuda():
    dockerfile = (ROOT / "Dockerfile.unlimited-ocr").read_text()
    native = (ROOT / "requirements-macos-unlimited-ocr.txt").read_text()
    for package in ("transformers==5.27.1", "huggingface-hub==2.8.0", "tokenizers==0.23.3", "requests==2.34.2"):
        assert package in dockerfile and package in native, package
    assert "python -m pip check" in dockerfile


def test_ocr2_can_compile_its_attention():
    """Triton calls gcc with the Python headers when the first page is read."""
    packages = (ROOT / "Dockerfile.unlimited-ocr").read_text().split()
    for package in ("gcc", "libc6-dev", "python3-dev"):
        assert package in packages, package


def test_the_controller_has_every_file_of_the_images_it_builds():
    import server

    recipe = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    copied = {name.removeprefix("./").rstrip("/") for line in re.findall(r"^COPY (?!--)(.+) \S+$", recipe, re.M) for name in line.split()}
    mounted = {volume["target"] for volume in compose("docker-compose.yml")["pandocr-controller"]["volumes"]}
    for service, files in server.IMAGE_SOURCES.items():
        for name in [*files, server.dockerfile_path_for(service).name]:
            assert name in copied, name
            assert f"/app/{name}" in mounted, name
