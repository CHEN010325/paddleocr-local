"""Runs the deployment scripts against a stand-in for docker, nvidia-smi and the WebUI."""
import http.server
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from shells import bash

ROOT = Path(__file__).resolve().parents[1]
RTX_5070 = {"index": 0, "uuid": "GPU-aaaa", "name": "NVIDIA GeForce RTX 5070 Ti", "compute_cap": "12.0",
            "memory.total": 16303, "memory.free": 15000, "driver_version": "610.00"}
RTX_4090 = {**RTX_5070, "index": 1, "uuid": "GPU-bbbb", "name": "NVIDIA GeForce RTX 4090", "compute_cap": "8.9",
            "memory.total": 24564, "memory.free": 9000}
RTX_2080 = {**RTX_5070, "name": "NVIDIA GeForce RTX 2080", "compute_cap": "7.5", "memory.total": 8192, "memory.free": 7900}
TOKEN = "an-api-token"


def free_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


class Deployment:
    """A copy of the scripts in its own folder, with the stand-ins first on PATH."""

    def __init__(self, folder: Path, tmp_path: Path, shell: str):
        self.root, self.shell = folder, shell
        (folder / "scripts").mkdir(parents=True)
        for pattern in ("*.ps1", "deploy*.sh", "compose.*", "prepare-runtime-env.*", "runtime-status.py", "doctor.sh"):
            for source in (ROOT / "scripts").glob(pattern):
                shutil.copy(source, folder / "scripts")
        for name in ("docker-compose.yml", "env.txt", "env.docker", "build.sh", "deploy.sh", "test-connection.sh",
                     "build.bat", "deploy.bat", "test-connection.bat"):
            shutil.copy(ROOT / name, folder)
        programs = tmp_path / "programs"
        programs.mkdir()
        stand_in = ROOT / "tests" / "fake_docker_cli.py"
        for name in ("docker", "nvidia-smi"):
            (programs / f"{name}.cmd").write_text(f'@"{sys.executable}" "{stand_in}" {name} %*\n', encoding="utf-8")
            script = programs / name
            script.write_text(f'#!/bin/sh\nexec "{Path(sys.executable).as_posix()}" "{stand_in.as_posix()}" {name} "$@"\n',
                              encoding="utf-8", newline="\n")
            script.chmod(0o755)
        self.state_file = tmp_path / "state.json"
        self.write(containers={}, gpus=[RTX_5070], calls=[])
        self.ports = {name: str(free_port()) for name in ("PANDOCR_WEB_PORT", "PADDLEOCR_VL_API_PORT", "PPOCR_V6_API_PORT",
                                                           "UNLIMITED_OCR_API_PORT", "OVISOCR3_API_PORT",
                                                           "HPD_PARSING_API_PORT", "NAVIDC_OCR_API_PORT")}
        self.environment = {
            **{k: v for k, v in os.environ.items() if not k.startswith(("PANDOCR_", "COMPOSE_", "UNLIMITED_"))},
            **self.ports, "PATH": f"{programs}{os.pathsep}{os.environ['PATH']}",
            "FAKE_STATE": str(self.state_file), "PANDOCR_NO_PAUSE": "1",
        }

    def write(self, **changes):
        state = json.loads(self.state_file.read_text(encoding="utf-8")) if self.state_file.exists() else {}
        self.state_file.write_text(json.dumps({**state, **changes}), encoding="utf-8")

    @property
    def state(self):
        return json.loads(self.state_file.read_text(encoding="utf-8"))

    def calls(self, *words):
        """Compose commands without the options that select files and profiles."""
        found = []
        for program, *arguments in self.state["calls"]:
            if program != "docker" or not all(word in arguments for word in words):
                continue
            if arguments[0] == "compose":
                start = max((i + 2 for i, a in enumerate(arguments) if a in ("--env-file", "--profile")), default=1)
                arguments = arguments[start:]
            found.append(arguments)
        return found

    def run(self, name, *arguments, **environment):
        if self.shell == "bash":
            command = [bash(), str(self.root / f"{name}.sh"), *arguments]
        elif name == "one-click":
            command = [self.shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                       str(self.root / "scripts/windows-one-click.ps1"), "-NoOpen", *arguments]
        else:
            action = {"test-connection": "test", "scripts/compose": "compose"}.get(name, name)
            command = [self.shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                       str(self.root / "scripts/manage.ps1"), action, *arguments]
        result = subprocess.run(command, capture_output=True, timeout=120, stdin=subprocess.DEVNULL,
                                env={**self.environment, **environment})
        result.text = (result.stdout + result.stderr).decode("utf-8", "replace")
        return result


@pytest.fixture(params=["bash", "powershell", "pwsh"])
def shell(request):
    # A runner with macOS or Linux can have PowerShell too, but there it replaces
    # the "*" in "--profile *" with the names of files.
    if request.param != "bash" and os.name != "nt":
        pytest.skip("The PowerShell scripts are for Windows")
    if not (bash() if request.param == "bash" else shutil.which(request.param)) or (request.param == "bash" and sys.platform == "darwin"):
        pytest.skip(f"{request.param} is not available")
    return request.param


@pytest.fixture
def deployment(tmp_path, shell):
    # A folder that Compose cannot turn into a project name, with special characters.
    return Deployment(tmp_path / "R&D [工具]" / "文档识别", tmp_path, shell)


@pytest.fixture
def windows(tmp_path):
    if os.name != "nt" or not shutil.which("powershell"):
        pytest.skip("Windows PowerShell is not available")
    return Deployment(tmp_path / "R&D [工具]" / "文档识别", tmp_path, "powershell")


@pytest.fixture
def web():
    """A WebUI that wants the token. Its runtime can be changed by the test."""
    class Handler(http.server.BaseHTTPRequestHandler):
        runtime = {"controlAvailable": True, "exclusivityViolation": False, "operation": {"state": "idle", "message": ""},
                   "runningModelIds": ["ovisocr2"], "readyModelIds": ["ovisocr2"], "models": {}}
        later = None  # What the next answer about the runtime says instead.

        def do_GET(self):
            allowed = self.path in ("/healthz", "/readyz") or self.headers.get("Authorization") == f"Bearer {TOKEN}"
            body = json.dumps(self.runtime if allowed else {"detail": "no"}).encode()
            self.send_response(200 if allowed else 401)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            if allowed and self.path == "/api/model-runtime" and self.later:
                type(self).runtime, type(self).later = self.later, None

        def log_message(self, *_):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.handler = Handler
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def old_container(image="pandocr-web:latest", **labels):
    return {"image": image, "status": "running",
            "labels": {f"com.docker.compose.{key.replace('_', '.', 1) if key.startswith('project_') else key}": value
                       for key, value in labels.items()}}


def test_build_and_deploy_create_the_default_models(deployment):
    built = deployment.run("build")
    assert built.returncode == 0, built.text
    assert deployment.calls("pull") == [["pull", "paddleocr-vlm-server", "paddleocr-vl-api"]]
    build, = deployment.calls("build")
    assert sorted(build[1:]) == ["navidc-ocr-api", "paddleocr-ocr-api", "pandocr-office-converter", "pandocr-web"]

    deployed = deployment.run("deploy")
    assert deployed.returncode == 0, deployed.text
    create, start = deployment.calls("up")
    assert {"--no-start", "--force-recreate", "pandocr-controller", "paddleocr-vlm-server", "navidc-ocr-api"} <= set(create)
    assert {"--wait", "--no-recreate"} <= set(start) and not {"paddleocr-vlm-server", "paddleocr-ocr-api"} & set(start)
    assert "import urllib.request" in deployment.state["stdin"]
    assert f"http://localhost:{deployment.ports['PANDOCR_WEB_PORT']}" in deployed.text
    token = (deployment.root / "tmp/pandocr-runtime.env").read_text(encoding="utf-8").split("=")[1].strip()
    assert len(token) >= 32 and token not in built.text + deployed.text


@pytest.mark.parametrize("script, step", [("build", "pull"), ("build", "build paddle"), ("build", "build pandocr"), ("deploy", "--no-start"),
                                          ("deploy", "--wait"), ("deploy", "exec"), ("test-connection", "readyz")])
def test_failures_are_reported_with_an_exit_status(deployment, script, step):
    deployment.write(fail=[step])
    result = deployment.run(script)
    if step.startswith("build") and result.returncode == 0:
        assert not any(step in " ".join(call) for call in deployment.calls("build"))  # Another order of the services.
        return
    assert result.returncode != 0, result.text
    assert "complete" not in result.text
    if step in ("pull", "--no-start"):
        assert not deployment.calls("build", "pandocr-web") and not deployment.calls("--wait")


@pytest.mark.parametrize("gpu, changed, expected", [
    (RTX_5070, False, "env.txt"), (RTX_4090, False, "env.docker"), (RTX_4090, True, "env.txt"), (RTX_5070, True, None), (None, False, "env.txt"),
])
def test_the_environment_file_fits_the_gpu(deployment, gpu, changed, expected):
    deployment.write(gpus=[gpu] if gpu else [])
    if changed:  # As old instructions told owners of RTX 30/40 cards to do.
        shutil.copy(deployment.root / "env.docker", deployment.root / "env.txt")
    result = deployment.run("build")
    if expected is None:
        assert result.returncode != 0 and "Blackwell" in result.text
        return
    assert result.returncode == 0, result.text
    call = next(call for call in deployment.state["calls"] if "build" in call)
    assert Path(call[call.index("--env-file") + 1]).name == expected
    # An explicit file always wins.
    deployment.write(calls=[])
    assert deployment.run("build", "env.docker").returncode == 0
    call = next(call for call in deployment.state["calls"] if "build" in call)
    assert Path(call[call.index("--env-file") + 1]).name == "env.docker"


def test_an_upgrade_keeps_the_settings_and_models_of_the_deployment(deployment):
    used = deployment.root / "tmp" / "windows-one-click.env"
    used.parent.mkdir()
    used.write_text("UNLIMITED_OCR_BACKEND=sglang\nPANDOCR_ACTIVE_MODEL_ON_START=ovisocr2\n", encoding="utf-8")
    label = str(used)
    if deployment.shell == "bash" and os.name == "nt":  # The path as Git Bash sees it.
        label = subprocess.run([bash(), "-c", 'cd "$1" && pwd', "-", str(used.parent)],
                               capture_output=True, encoding="utf-8").stdout.strip() + "/" + used.name
    ours = {"project": "paddleocr-local"}
    deployment.write(containers={
        "pandocr-web": old_container(**ours, service="pandocr-web", project_environment_file=label),
        "ovisocr2-api": old_container("pandocr-ovisocr3:latest", **ours, service="ovisocr2-api"),
    })
    for script in ("build", "deploy"):
        result = deployment.run(script)
        assert result.returncode == 0, result.text
    assert not deployment.calls("pull")
    assert sorted(deployment.calls("build")[0][1:]) == ["ovisocr2-api", "pandocr-office-converter", "pandocr-web"]
    assert "paddleocr-vlm-server" not in deployment.calls("up")[0] and not deployment.calls("rm")
    call = next(call for call in deployment.state["calls"] if "build" in call)
    assert Path(call[call.index("--env-file") + 1]).name == "windows-one-click.env"


def test_containers_of_an_older_copy_are_replaced(deployment):
    deployment.write(containers={
        "pandocr-web": old_container(project="old", service="pandocr-web", project_working_dir=os.path.abspath("/old-copy")),
        "ovisocr2-api": old_container("pandocr-ovisocr3:latest"),  # Created by a controller that set no labels.
        "paddleocr-ocr-api": old_container(project="paddleocr-local", service="paddleocr-ocr-api"),
    })
    result = deployment.run("deploy")
    assert result.returncode == 0, result.text
    assert sorted(call[-1] for call in deployment.calls("rm")) == ["ovisocr2-api", "pandocr-web"]
    assert "old-copy" in result.text and "Copy that folder" in result.text


@pytest.mark.parametrize("container", [old_container("postgres:18"), old_container(project="other", service="database")])
def test_containers_of_others_are_never_removed(deployment, container):
    deployment.write(containers={"pandocr-web": container})
    result = deployment.run("deploy")
    assert result.returncode != 0 and "does not belong" in result.text
    assert not deployment.calls("rm") and not deployment.calls("up")


def test_an_old_compose_version_is_refused_at_the_start(deployment):
    deployment.write(compose="2.29.7-desktop.1")
    result = deployment.run("deploy")
    assert result.returncode != 0 and "2.32.2" in result.text and not deployment.calls("up")


def test_doctor_names_what_is_missing(deployment, web):
    if deployment.shell != "bash":
        pytest.skip("Bash only")
    result = deployment.run("scripts/doctor", PANDOCR_WEB_PORT=str(web.server_port))
    assert result.returncode == 0, result.text
    assert f"[OK] WebUI: running at http://127.0.0.1:{web.server_port}" in result.text
    assert f"[OK] OvisOCR3: port {deployment.ports['OVISOCR3_API_PORT']} is free" in result.text
    assert deployment.root.joinpath("env.txt").as_posix().split("/")[-2] in result.text

    deployment.write(compose="2.20.0", gpus=[])
    result = deployment.run("scripts/doctor")
    assert result.returncode == 1
    assert "[FAIL] Docker Compose 2.20.0 is too old." in result.text
    assert "[WARN] No NVIDIA GPU found." in result.text
    assert not (deployment.root / "tmp").exists()


def test_compose_passes_options_through(deployment):
    result = deployment.run("scripts/compose", "logs", "-f", "--tail=5", "pandocr-web")
    assert result.returncode == 0, result.text
    assert deployment.calls("logs") == [["logs", "-f", "--tail=5", "pandocr-web"]]
    deployment.write(fail=["logs"])
    assert deployment.run("scripts/compose", "logs").returncode != 0


def test_connection_check_uses_the_configured_port(deployment, web):
    port = str(web.server_address[1])
    result = deployment.run("test-connection", PANDOCR_WEB_PORT=port)
    assert result.returncode == 0, result.text
    assert deployment.calls("exec")[0][-1] == "--require-model"


# --- Windows one-click script ---------------------------------------------------------------


def test_one_click_deploys_with_a_token_and_another_port(windows, web):
    settings = windows.root / "env.txt"
    settings.write_text(settings.read_text(encoding="utf-8").replace("PANDOCR_API_TOKEN=", f"PANDOCR_API_TOKEN={TOKEN}")
                        .replace("PANDOCR_WEB_PORT=8000", f"PANDOCR_WEB_PORT={web.server_address[1]}"), encoding="utf-8")
    del windows.environment["PANDOCR_WEB_PORT"]
    # The port is in use, by our own container.
    windows.write(containers={
        "pandocr-web": {**old_container(project="paddleocr-local", service="pandocr-web"), "port": str(web.server_address[1])},
        "pandocr-controller": old_container(), "pandocr-office-converter": old_container(),
    } | {name: {**value, "labels": {"com.docker.compose.project": "paddleocr-local"}} for name, value in {
        "pandocr-controller": old_container(), "pandocr-office-converter": old_container()}.items()})
    result = windows.run("one-click", "-Model", "ovisocr3")
    assert result.returncode == 0, result.text
    order = [next(word for word in ("config", "build", "run", "down", "--no-start", "start") if word in call)
             for call in windows.calls("compose") if "version" not in call]
    assert order == ["config", "build", "run", "down", "--no-start", "start"], "The GPU is checked before the old deployment is removed"
    assert f"http://localhost:{web.server_address[1]}" in result.text

    refused = windows.run("one-click", "-Model", "ovisocr3", PANDOCR_API_TOKEN="another-token")
    assert refused.returncode == 1 and "refused the API token" in refused.text


def test_one_click_asks_for_the_model_when_nobody_can_answer(windows):
    """It failed later with "You cannot call a method on a null-valued expression"."""
    result = windows.run("one-click")
    assert result.returncode == 1 and "-Model paddleocr-vl-1.8" in result.text
    assert not [call for call in windows.calls("compose") if "down" in call or "build" in call]


def test_one_click_waits_until_documents_are_accepted(windows, web):
    windows.environment |= {"PANDOCR_WEB_PORT": str(web.server_address[1]), "PANDOCR_API_TOKEN": TOKEN}
    windows.write(containers={name: {**old_container(project="paddleocr-local"), "port": str(web.server_address[1])}
                              for name in ("pandocr-web", "pandocr-controller", "pandocr-office-converter")})
    web.handler.later = web.handler.runtime
    # The model answers already, but the controller is still checking it.
    web.handler.runtime = {**web.handler.runtime, "operation": {"state": "switching", "message": "Switching to ovisocr2"}}
    result = windows.run("one-click", "-Model", "ovisocr3")
    assert result.returncode == 0, result.text
    assert result.text.index("switching: Switching to ovisocr2") < result.text.index("OvisOCR3 is ready.")


def test_one_click_reports_what_stops_the_deployment(windows, web):
    windows.environment |= {"PANDOCR_WEB_PORT": str(web.server_address[1]), "PANDOCR_API_TOKEN": TOKEN}
    blocked = windows.run("one-click", "-Model", "ovisocr3")
    assert blocked.returncode == 1 and "PANDOCR_WEB_PORT" in blocked.text and not windows.calls("build")
    windows.write(containers={name: {**old_container(project="paddleocr-local"), "port": str(web.server_address[1])}
                              for name in ("pandocr-web", "pandocr-controller", "pandocr-office-converter")})
    web.handler.runtime = {**web.handler.runtime, "readyModelIds": [], "operation": {"state": "error", "message": "Not enough memory."}}
    failed = windows.run("one-click", "-Model", "ovisocr3")
    assert failed.returncode == 1 and "[FAILED] Not enough memory." in failed.text and "Recent logs: ovisocr2-api" in failed.text


@pytest.mark.parametrize("arguments, services, first", [
    (["-Models", "4"], ["ovisocr2-api"], "ovisocr2"),
    (["-Models", "5,1", "-ActiveModel", "1"], ["hpd-parsing-server", "hpd-parsing-api", "paddleocr-vlm-server", "paddleocr-vl-api"], "paddleocr-vl-1.8"),
    (["-Models", "core"], ["paddleocr-vlm-server", "paddleocr-vl-api", "paddleocr-ocr-api"], "paddleocr-vl-1.8"),
    (["-Model", "navidc"], ["navidc-ocr-api"], "navidc-ocr"),
    (["-Models", "3"], ["unlimited-ocr-sglang", "unlimited-ocr-api"], "unlimited-ocr"),
    (["-Model", "3", "-Backend", "transformers"], ["unlimited-ocr-api"], "unlimited-ocr"),
])
def test_one_click_selection_uses_the_numbers_of_the_menu(windows, arguments, services, first):
    result = windows.run("one-click", "-DryRun", *arguments)
    assert result.returncode == 0, result.text
    listed = re.search(r"Services to create: (.*)", result.text)[1].strip().split(", ")
    assert listed == ["pandocr-controller", "pandocr-office-converter", "pandocr-web", *services]
    values = dict(line.split("=", 1) for line in (windows.root / "tmp/windows-one-click.env").read_text(encoding="utf-8").splitlines()
                  if "=" in line and not line.startswith("#"))
    assert values["PANDOCR_ACTIVE_MODEL_ON_START"] == first
    assert not windows.calls("build") and not windows.calls("down")


@pytest.mark.parametrize("model, gpus, state, message", [
    ("7", [RTX_5070], {}, "Unknown model"),
    ("3", [{**RTX_5070, "memory.total": 8192}], {}, "12GB-or-larger|11264 MiB"),
    ("3", [RTX_2080], {}, "sm80"),
    ("6", [{**RTX_2080, "compute_cap": "7.0", "memory.total": 12288}], {}, "sm75"),
    ("6", [RTX_5070], {"cuda": "12.6"}, "Update the driver"),
    ("4", [{**RTX_5070, "memory.free": 900}], {}, "900 MiB free"),
    ("4", [], {}, "nvidia-smi failed"),
])
def test_one_click_names_an_unsuitable_gpu_before_any_download(windows, model, gpus, state, message):
    windows.write(gpus=gpus, **state)
    result = windows.run("one-click", "-Model", model)
    assert result.returncode == 1 and re.search(message, result.text), result.text
    assert not windows.calls("pull") and not windows.calls("build") and not windows.calls("down")


def test_one_click_can_be_repeated_while_its_model_runs(windows):
    windows.write(gpus=[{**RTX_5070, "memory.free": 900}],
                  containers={"ovisocr2-api": old_container(project="paddleocr-local", service="ovisocr2-api")})
    result = windows.run("one-click", "-Model", "ovisocr3", "-DryRun")
    assert result.returncode == 0 and "occupies VRAM" in result.text, result.text


def test_one_click_picks_a_gpu_that_can_run_the_model(windows):
    windows.write(gpus=[{**RTX_2080, "memory.free": 8000}, {**RTX_4090, "memory.free": 7900}])
    result = windows.run("one-click", "-Model", "1", "-DryRun")
    assert "Selected GPU 1:" in result.text, result.text
    # Docker offers another card: nothing is removed.
    windows.write(visible=["GPU-aaaa"], calls=[])
    result = windows.run("one-click", "-Model", "1", "-GpuId", "1")
    assert result.returncode == 1 and "another GPU" in result.text and not windows.calls("down")
