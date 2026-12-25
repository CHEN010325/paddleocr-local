"""Run the real macOS launchers in a disposable project.

Python, curl, ps and kill are stand-ins, so this works on every system. A started
service is a file in procs/ that holds its command.
"""
import http.server
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from shells import bash

PROJECT = Path(__file__).resolve().parents[1]
TOKEN = "test-credential"
HOOKS = r"""
uname() { if [[ "$1" == -s ]]; then echo Darwin; else echo arm64; fi; }
sleep() { SECONDS=$((SECONDS + $1)); if [[ -n "${MOCK_AFTER_SLEEP:-}" ]]; then eval "$MOCK_AFTER_SLEEP"; fi; }
brew() { echo unexpected-install >> trace; return 1; }
curl() {
    local argument header=""
    for argument in "$@"; do
        [[ "$argument" != *controller-secret* ]] || { echo token-in-arguments >> trace; return 1; }
        if [[ "$argument" == @- ]]; then read -r header; fi
    done
    echo "curl $argument ${header:+with a header}" >> trace
    [[ "${MOCK_HEALTH:-ok}" == ok ]]
}
ps() { cat "procs/$3" 2>/dev/null; }
kill() {
    local signal="" pid
    if [[ "$1" == -* ]]; then signal="$1"; shift; fi
    if [[ "$signal" == -0 ]]; then [[ -f "procs/$1" ]]; return; fi
    for pid in "$@"; do
        echo "kill $signal $(cat "procs/$pid" 2>/dev/null)" >> trace
        if [[ ! -f procs/stubborn || "$signal" == -9 && ! -f procs/immortal ]]; then rm -f "procs/$pid"; fi
    done
}
"""
PYTHON = r"""#!/usr/bin/env bash
echo "python $0 $*" >> trace
case "$1 ${2:-}" in
    "-c "*version_info*) echo "${MOCK_PYTHON_VERSION:-3.13}" ;;
    "-c "*secrets*) echo controller-secret ;;
    "-c "*_base_executable*) echo ./bin/bootstrap ;;
    "-m venv") [[ "$3" == --clear ]] && rm -rf "$4"; mkdir -p "$4/bin"; touch "$4/pyvenv.cfg"; cp "$0" "$4/bin/python" ;;
    "scripts/check-mlx-runtime.py "*) [[ -f "$(dirname "$0")/installed" ]] ;;
    "-m pip") if [[ "$3" == install ]]; then touch "$(dirname "$0")/installed"; fi ;;
    "scripts/macos_services.py launch")
        log="$3" port="$5"; shift 6
        if [[ -f "procs/port-$port" ]]; then echo "Port $port is already used" >&2; exit 1; fi
        echo "started" > "$log"
        pid=$(($(cat procs/last 2>/dev/null || echo 4000) + 1)); echo "$pid" > procs/last
        if [[ "${MOCK_HEALTH:-ok}" != dead ]]; then echo "$*" > "procs/$pid"; fi
        echo "launch $*" >> trace
        env | grep -E '^(STARTUP|SERVICE_TIMEOUT|PROBE)' | sed 's/^/launch-env /' >> trace
        echo "$pid" ;;
    "scripts/macos_services.py "*) exec "$REAL_PYTHON" "$@" ;;
    "- "*) exec "$REAL_PYTHON" "$@" ;;
esac
"""
SERVICES = {
    "paddleocr-vl-1.8": ["macos_mlx_vlm_server.py", "-m paddlex --serve"],
    "pp-ocrv6": ["-m paddlex --serve --pipeline pipeline_config_ocr_v6.yaml"],
    "unlimited-ocr": ["unlimited_ocr_adapter:app"],
    "ovisocr3": ["ovisocr2_adapter:app"],
    "hpd-parsing": ["hpd_parsing_macos_server:app", "hpd_parsing_adapter:app"],
}


def free_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def script(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    path.chmod(0o755)


class Mac:
    def __init__(self, root):
        self.root = root
        (root / "scripts").mkdir(parents=True)
        (root / "procs").mkdir()
        for path in [*(PROJECT / "scripts").glob("*macos*"), PROJECT / "requirements.txt", PROJECT / "scripts/doctor.sh",
                     PROJECT / "pipeline_config_macos_mlx.template.yaml", PROJECT / "pipeline_config_ocr_v6.yaml"]:
            shutil.copyfile(path, root / path.relative_to(PROJECT))
        script(root / "scripts/test-macos.sh", 'echo "checked $PANDOCR_ACTIVE_MODEL_ON_START" >> trace\n')
        script(root / "test-hooks", HOOKS)
        script(root / "bin/bootstrap", PYTHON)
        for name, text in {"server": "import exporters", "macos_controller": "import server", "exporters": "",
                           "ovisocr2_adapter": "from ovisocr3_config import X", "ovisocr3_config": "X = 1"}.items():
            (root / f"{name}.py").write_text(text + "\n", encoding="utf-8")

    def run(self, name="macos-one-click", *arguments, **environment):
        clean = {key: value for key, value in os.environ.items() if not key.startswith(
            ("PANDOCR_", "OVISOCR", "PADDLE", "PPOCR", "MLX_", "HPD_PARSING_", "UNLIMITED_OCR_", "HF_", "BASH_ENV", "PYTHON"))}
        result = subprocess.run(
            [bash(), "-c", 'export BASH_ENV="$PWD/test-hooks" PATH="$PWD/bin:$PATH"; exec bash "$@"',
             "test", f"scripts/{name}.sh", *arguments],
            cwd=self.root, capture_output=True, encoding="utf-8", timeout=100,
            env={**clean, "PYTHON_BIN": "./bin/bootstrap", "REAL_PYTHON": Path(sys.executable).as_posix(), **environment})
        result.text = result.stdout + result.stderr
        return result

    def start(self, model="ovisocr3", *arguments, **environment):
        (self.root / "trace").write_text("", encoding="utf-8")
        return self.run("macos-one-click", "--model", model, "--no-open", *arguments, **environment)

    @property
    def trace(self):
        path = self.root / "trace"
        return path.read_text(encoding="utf-8") if path.exists() else ""

    @property
    def launched(self):
        return [line for line in self.trace.splitlines() if line.startswith("launch ")]

    @property
    def running(self):
        return [path.read_text(encoding="utf-8").strip() for path in sorted((self.root / "procs").glob("4*"))]


@pytest.fixture
def mac(tmp_path):
    if not bash():
        pytest.skip("Bash is not available")
    return Mac(tmp_path / "Paddle OCR")


def test_a_dry_run_changes_nothing(mac):
    before = sorted(mac.root.rglob("*"))
    result = mac.run("macos-one-click", "--model", "ovisocr3", "--dry-run")
    assert result.returncode == 0, result.text
    assert "Selected model: ovisocr2" in result.text and "OvisOCR3 backend: mlx" in result.text
    assert sorted(mac.root.rglob("*")) == before


def test_doctor_checks_every_environment_and_service(mac):
    ports = {name: str(free_port()) for name in (
        "PANDOCR_PORT", "PANDOCR_MACOS_CONTROLLER_PORT", "PADDLEX_PORT", "PADDLE_OCR_PORT", "UNLIMITED_OCR_API_PORT",
        "OVISOCR2_API_PORT", "HPD_PARSING_API_PORT", "HPD_PARSING_BACKEND_PORT", "MLX_PORT")}
    before = sorted(mac.root.rglob("*"))
    result = mac.run("doctor", PYTHON_BIN="", **ports)
    assert [path for path in sorted(mac.root.rglob("*")) if path.name != "trace"] == before
    for port in ports.values():
        assert f"port {port} is free" in result.text
    for label in ("PaddleOCR-VL", "PP-OCRv6", "Unlimited-OCR-2", "OvisOCR3", "HPD-Parsing"):
        assert f"[OK] {label}: not installed" in result.text

    assert mac.start("hpd-parsing").returncode == 0
    (mac.root / ".venv-hpd-parsing-macos/bin/installed").unlink()
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        ports["HPD_PARSING_API_PORT"] = str(listener.getsockname()[1])
        result = mac.run("doctor", MOCK_HEALTH="loading", **ports)
    assert "[OK] WebUI: .venv-web-macos" in result.text
    assert "[WARN] HPD-Parsing: " in result.text and "to repair it" in result.text
    assert f"port {ports['HPD_PARSING_API_PORT']} is in use, but /health does not answer" in result.text


@pytest.mark.parametrize("model", SERVICES)
def test_a_first_start_runs_the_page_the_controller_and_one_model(mac, model):
    ports = {"PADDLEX_PORT": "9301", "PADDLE_OCR_PORT": "9302", "UNLIMITED_OCR_API_PORT": "9303",
             "OVISOCR2_API_PORT": "9304", "HPD_PARSING_API_PORT": "9305", "PANDOCR_PORT": "9300"}
    result = mac.start(model, **ports)
    assert result.returncode == 0, result.text
    expected = ["macos_controller:app", *SERVICES[model], "server.py"]
    assert len(mac.launched) == len(expected), mac.launched
    assert all(part in line for part, line in zip(expected, mac.launched, strict=True))
    assert "-u PANDOCR_API_TOKEN -u PANDOCR_MODEL_CONTROLLER_TOKEN" in mac.launched[1]
    assert "curl http://127.0.0.1:9300/healthz" in mac.trace and "with a header" in mac.trace
    port = ports[{"paddleocr-vl-1.8": "PADDLEX_PORT", "pp-ocrv6": "PADDLE_OCR_PORT", "ovisocr3": "OVISOCR2_API_PORT",
                  "unlimited-ocr": "UNLIMITED_OCR_API_PORT", "hpd-parsing": "HPD_PARSING_API_PORT"}[model]]
    assert f"--port {port}" in " ".join(mac.launched) and f"curl http://127.0.0.1:{port}/health" in mac.trace
    # The short limit of the controller must not reach the models that it starts later.
    assert "STARTUP_TIMEOUT_SECONDS=30" not in mac.trace
    assert "unexpected-install" not in mac.trace and "token-in-arguments" not in mac.trace
    token = mac.root / "run/macos-controller.token"
    assert token.read_text() == "controller-secret" and (os.name == "nt" or token.stat().st_mode & 0o077 == 0)
    assert not (mac.root / "run/macos-launcher.lock").exists()

    again = mac.start(model, **ports)
    assert again.returncode == 0 and again.text.count("already running") == len(expected), again.text
    assert not mac.launched and "kill" not in mac.trace and "pip install" not in mac.trace


def test_only_what_changed_is_started_again(mac):
    assert mac.start().returncode == 0

    def restarted(**environment):
        result = mac.start(**environment)
        assert result.returncode == 0, result.text
        assert len(mac.running) == 3
        return [name for name in ("macos_controller", "ovisocr2_adapter", "server.py")
                if any(name in line for line in mac.launched)]

    (mac.root / "exporters.py").write_text("VERSION = 2\n")  # As git pull does. The page and the controller import it.
    assert restarted() == ["macos_controller", "server.py"]
    (mac.root / "ovisocr3_config.py").write_text("X = 2\n")
    assert "ovisocr2_adapter" in restarted()
    assert restarted(PANDOCR_API_TOKEN="another") == ["macos_controller", "server.py"]
    assert restarted(PANDOCR_API_TOKEN="another", OVISOCR2_PDF_DPI="240") == ["macos_controller", "ovisocr2_adapter", "server.py"]
    states = "".join(path.read_text() for path in (mac.root / "run").glob("*.state"))
    assert "another" not in states and "secret" not in states


def test_a_model_that_was_selected_in_the_page_stays_loaded(mac):
    assert mac.start("ovisocr3").returncode == 0
    controller = next(line for line in mac.running if "macos_controller" in line)
    assert controller
    # What macos_controller.py does: stop the models, then start another one beside the page.
    assert mac.run("stop-macos-models").returncode == 0
    settings = {"PANDOCR_MACOS_BACKEND": "mlx", "PANDOCR_ACTIVE_MODEL_ON_START": "pp-ocrv6", "PANDOCR_SKIP_WEB": "1"}
    script(mac.root / ".venv-macos/bin/python", PYTHON)
    script(mac.root / ".venv-macos/bin/installed", "")
    result = mac.run("start-macos", **settings)
    assert result.returncode == 0 and "Keeping existing" in result.text, result.text
    before = mac.running
    assert len(before) == 3 and "paddlex" in before[-1]
    result = mac.start("pp-ocrv6")
    assert result.returncode == 0, result.text
    assert mac.running == before and not mac.launched

    result = mac.start("ovisocr3")
    assert result.returncode == 0 and "non-selected macOS model is still running" in result.text
    assert not any("paddlex" in line for line in mac.running)


def test_a_used_port_is_reported(mac):
    (mac.root / "procs/port-8000").touch()
    result = mac.start()
    assert result.returncode != 0 and "Port 8000 is already used" in result.text
    assert "deployment failed" in result.text and "ready:" not in result.text
    assert not (mac.root / "run/pandocr-web.pid").exists()


@pytest.mark.parametrize("health, message", [("dead", "exited before becoming ready"), ("failed", "within 30s")])
def test_nothing_else_starts_without_the_controller(mac, health, message):
    result = mac.start(MOCK_HEALTH=health)
    assert result.returncode != 0
    assert message in result.text and "logs/macos-controller.log" in result.text and "started" in result.text
    assert "deployment failed" in result.text and "doctor.sh" in result.text
    assert len(mac.launched) == 1


def test_an_answer_of_another_program_is_not_our_service(mac):
    # The process ends after it lost the race for the port, while the winner answers.
    hooks = (mac.root / "test-hooks").read_text(encoding="utf-8")
    script(mac.root / "test-hooks", hooks.replace("[[ \"${MOCK_HEALTH:-ok}\" == ok ]]", "rm -f procs/4*"))
    result = mac.start()
    assert result.returncode != 0 and "exited before becoming ready" in result.text


def test_broken_and_forced_environments_are_made_again(mac):
    assert mac.start().returncode == 0
    broken = mac.root / ".venv-ovisocr3-macos/bin/python"
    script(broken, "#!/no/such/python\n")
    result = mac.start()
    assert result.returncode == 0, result.text
    assert "-m venv --clear .venv-ovisocr3-macos" in mac.trace and ".venv-web-macos" not in \
        "".join(line for line in mac.trace.splitlines() if "-m venv" in line)
    result = mac.start("ovisocr3", "--force-setup")
    assert result.returncode == 0 and mac.trace.count("-m venv --clear") == 2, result.text


def test_a_folder_with_other_files_is_never_cleared(mac):
    (mac.root / "documents").mkdir()
    (mac.root / "documents/thesis.txt").write_text("mine")
    result = mac.start(OVISOCR2_MACOS_VENV="documents")
    assert result.returncode != 0 and "not a virtual environment" in result.text
    assert (mac.root / "documents/thesis.txt").read_text() == "mine"


def test_launchers_wait_for_each_other_and_a_full_stop_wins(mac):
    lock = mac.root / "run/macos-launcher.lock"
    lock.mkdir(parents=True)
    (mac.root / "procs/4900").write_text("bash scripts/macos-one-click.sh")
    (mac.root / "procs/4901").write_text("bash scripts/start-macos.sh")
    script(lock / "pids", "4900\n4901\n")
    result = mac.start()
    assert result.returncode != 0 and "process 4900" in result.text and "make mac-down" in result.text
    assert not mac.launched
    result = mac.run("stop-macos")
    assert result.returncode == 0 and not mac.running, result.text
    assert not lock.exists()

    lock.mkdir()  # Of a launcher that was killed; its number now belongs to another program.
    script(lock / "pids", "4900\n")
    (mac.root / "procs/4900").write_text("/Applications/Preview.app")
    result = mac.start()
    assert result.returncode == 0, result.text
    assert "Preview.app" in mac.running[-1]


def test_stop_ends_everything_and_leaves_other_programs_alone(mac):
    assert mac.start("hpd-parsing").returncode == 0
    assert len(mac.running) == 4
    pid = (mac.root / "run/pandocr-web.pid").read_text().strip()
    (mac.root / f"procs/{pid}").write_text("vim server-notes.txt")
    result = mac.run("stop-macos")
    assert result.returncode == 0 and "belongs to another program" in result.text
    assert mac.running == ["vim server-notes.txt"]
    assert [path.name for path in (mac.root / "run").iterdir()] == ["macos-controller.token"]


def test_a_model_that_does_not_stop_prevents_the_next_one(mac):
    assert mac.start("ovisocr3").returncode == 0
    (mac.root / "procs/stubborn").touch()
    result = mac.start("pp-ocrv6")
    assert result.returncode == 0 and "Force stopping OvisOCR3" in result.text, result.text
    (mac.root / "procs/immortal").touch()
    result = mac.start("ovisocr3")
    assert result.returncode != 0 and "refusing to start another model" in result.text
    assert not any("ovisocr2" in line for line in mac.launched)


def test_hpd_keeps_the_half_that_still_runs(mac):
    assert mac.start("hpd-parsing").returncode == 0
    pid = (mac.root / "run/hpd-parsing.pid").read_text().strip()
    (mac.root / f"procs/{pid}").unlink()
    assert mac.start("hpd-parsing").returncode == 0
    assert len(mac.launched) == 1 and "hpd_parsing_adapter:app" in mac.launched[0]


@pytest.mark.parametrize("environment, model", [
    ({}, "paddleocr-vl-1.8"),
    ({"PANDOCR_ACTIVE_MODEL_ON_START": "ovisocr3"}, "ovisocr2"),
    ({"PANDOCR_ENABLE_PPOCRV6": "1"}, "pp-ocrv6"),
    ({"PANDOCR_ENABLE_PPOCRV6": "1", "PANDOCR_ENABLE_OVISOCR2": "on"}, None),
    ({"PANDOCR_ENABLE_PPOCRV6": "0"}, None),
    ({"PANDOCR_ENABLE_PPOCRV6": "1", "PANDOCR_ACTIVE_MODEL_ON_START": "hpd-parsing"}, None),
    ({"PANDOCR_ACTIVE_MODEL_ON_START": "navidc-ocr"}, None),
    ({"PANDOCR_ACTIVE_MODEL_ON_START": "ovisocr3", "OVISOCR2_BACKEND": "vllm"}, None),
])
def test_exactly_one_model_is_selected(mac, environment, model):
    result = mac.run("start-macos", PANDOCR_MODEL_SELECTION_CHECK_ONLY="1", **environment)
    assert (result.returncode == 0) == bool(model), result.text
    if model:
        assert f"Selected macOS logical model: {model}\n" in result.stdout


def test_the_check_uses_the_token_and_the_addresses_of_the_settings(mac):
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get("Authorization")))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"data": [{"id": "pp-ocrv6"}]}).encode())

        def log_message(self, *_):
            pass

    shutil.copyfile(PROJECT / "scripts/test-macos.sh", mac.root / "scripts/test-macos.sh")
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = str(server.server_port)
        options = {"PANDOCR_HOST": "0.0.0.0", "PANDOCR_PORT": port, "PADDLE_OCR_PORT": port, "PANDOCR_API_TOKEN": TOKEN,
                   "OVISOCR2_API_PORT": port, "PANDOCR_WEB_PYTHON": Path(sys.executable).as_posix()}
        good = mac.run("test-macos", PANDOCR_ACTIVE_MODEL_ON_START="pp-ocrv6", **options)
        bad = mac.run("test-macos", PANDOCR_ACTIVE_MODEL_ON_START="ovisocr3", **options)
        server.shutdown()
    assert good.returncode == 0, good.text
    assert seen[:3] == [("/healthz", None), ("/api/models", f"Bearer {TOKEN}"), ("/health", None)]
    assert bad.returncode != 0 and "OvisOCR3 is missing" in bad.text
    assert TOKEN not in good.text + bad.text
