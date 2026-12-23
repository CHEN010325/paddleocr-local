"""Run the real Bash launchers in a disposable project with fake native services."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest


PROJECT = Path(__file__).resolve().parents[1]


def executable(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/usr/bin/env bash\n" + text + "\n", encoding="utf-8", newline="\n")
    path.chmod(0o755)


def bash_executable():
    if os.name == "nt":
        git = Path(shutil.which("git"))
        for path in [git.parent / "bash.exe", git.parents[1] / "bin/bash.exe"]:
            if path.is_file():
                return str(path)
    return shutil.which("bash")


@pytest.fixture
def launch(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for path in (PROJECT / "scripts").glob("*.sh"):
        shutil.copyfile(path, scripts / path.name)
    shutil.copyfile(PROJECT / "requirements.txt", tmp_path / "requirements.txt")
    executable(
        tmp_path / "test-hooks",
        r"""
uname() { if [[ "$1" == "-s" ]]; then echo Darwin; else echo arm64; fi; }
curl() { printf 'curl %s\n' "$*" >> trace; [[ "$MOCK_HEALTH" == ok ]]; }
sleep() { SECONDS=$((SECONDS + 1)); }
brew() { echo unexpected-install >> trace; return 1; }
ps() { echo 'python -m uvicorn macos_controller:app'; }
kill() {
    if [[ "$1" == -0 ]]; then [[ "$2" == 4567 && ! -f stopped ]]; return; fi
    printf 'kill %s\n' "$*" >> trace
    touch stopped
}
""",
    )
    executable(
        tmp_path / "bin" / "python3",
        r"""
echo system-python >> trace
exit 44
""",
    )
    executable(
        tmp_path / "bin" / "bootstrap",
        r"""
echo "invoked $0 $*" >> trace
if [[ "$1" == -c ]]; then
    case "$2" in
        *version_info*) echo 3.12 ;;
        *secrets*) echo controller-secret ;;
    esac
elif [[ "$1" == -m && "$2" == venv ]]; then
    mkdir -p "$3/bin"
    cp "$0" "$3/bin/python"
    chmod +x "$3/bin/python"
elif [[ "$1" == - && "$#" == 4 ]]; then
    echo "controller $0 $PADDLE_OCR_SERVICE_URL $UNLIMITED_OCR_SERVICE_URL $HPD_PARSING_SERVICE_URL $OVISOCR2_SERVICE_URL" >> trace
    cat >/dev/null
    echo 4567
elif [[ "$1" == - ]]; then
    cat >/dev/null
fi
""",
    )
    executable(scripts / "setup-macos-ovisocr2.sh", "echo model-setup >> trace")
    executable(scripts / "start-macos.sh", 'echo "web $PANDOCR_WEB_PYTHON" >> trace')
    executable(scripts / "test-macos.sh", 'echo "probe $PANDOCR_WEB_PYTHON" >> trace')

    def run(*args, script="macos-one-click.sh", **settings):
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(
                ("PANDOCR_", "OVISOCR", "PADDLE_", "HPD_PARSING_", "UNLIMITED_OCR_", "BASH_ENV")
            )
        }
        env.update(
            PYTHON_BIN="./bin/bootstrap",
            MOCK_HEALTH="ok",
            PADDLE_OCR_PORT="9302",
            UNLIMITED_OCR_API_PORT="9303",
            OVISOCR2_API_PORT="9304",
            HPD_PARSING_API_PORT="9305",
        )
        env.update(settings)
        return subprocess.run(
            [
                bash_executable(),
                "-c",
                'export BASH_ENV="$PWD/test-hooks" PATH="$PWD/bin:$PATH"; exec bash "$@"',
                "test",
                f"scripts/{script}",
                *args,
            ],
            env=env,
            cwd=tmp_path,
            capture_output=True,
            encoding="utf-8",
            timeout=35,
        )

    return run


def test_dry_run_does_not_invoke_python_or_prepare_a_token(launch, tmp_path):
    result = launch("--model", "ovisocr3", "--dry-run", "--no-open")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Selected model: ovisocr2" in result.stdout
    assert not (tmp_path / "trace").exists()
    assert not (tmp_path / "run").exists()


def test_clean_ovis_install_uses_one_web_environment_and_custom_ports(launch, tmp_path):
    result = launch("--model", "ovisocr3", "--no-open")
    assert result.returncode == 0, result.stdout + result.stderr
    log = (tmp_path / "trace").read_text()
    assert "system-python" not in log
    assert "pip install -r requirements.txt" in log
    web = next(line.split(" ", 1)[1] for line in log.splitlines() if line.startswith("web "))
    assert web.endswith("/bin/python") and f"probe {web}" in log
    assert f"controller {web}" in log
    for port in (9302, 9303, 9304, 9305):
        assert f"http://127.0.0.1:{port}/ocr" in log
    assert (tmp_path / "run/macos-controller.token").read_text() == "controller-secret"
    assert (tmp_path / "logs/macos-controller.log").is_file()
    if os.name != "nt":
        assert (tmp_path / "run/macos-controller.token").stat().st_mode & 0o077 == 0


def test_controller_is_reused_until_its_settings_change(launch, tmp_path):
    for settings in ({}, {}, {"PANDOCR_MACOS_CONTROLLER_PORT": "9531"}):
        result = launch("--model", "ovisocr3", "--no-open", **settings)
        assert result.returncode == 0, result.stdout + result.stderr
    trace = (tmp_path / "trace").read_text()
    assert trace.count("kill 4567") == 1
    assert trace.count("\ncontroller ") == 2
    assert "http://127.0.0.1:9531/health" in trace


def test_web_startup_detects_rotated_credentials_without_writing_them(launch, tmp_path):
    import sys

    shutil.copyfile(PROJECT / "scripts/start-macos.sh", tmp_path / "scripts/start-macos.sh")
    executable(tmp_path / ".venv-ovisocr3-macos/bin/python", "cat >/dev/null; echo 4567")
    for module in ("server.py", "exporters.py", "uvicorn.py"):
        (tmp_path / module).touch()
    states = []
    for api, controller in [("alpha", "one"), ("beta", "one"), ("beta", "two")]:
        result = launch(
            script="start-macos.sh",
            PANDOCR_WEB_PYTHON=Path(sys.executable).as_posix(),
            PANDOCR_ACTIVE_MODEL_ON_START="ovisocr3",
            PANDOCR_MODEL_CONTROL="remote",
            PANDOCR_MODEL_CONTROLLER_URL="http://127.0.0.1:9531",
            PANDOCR_MODEL_CONTROLLER_TOKEN=f"controller-{controller}",
            PANDOCR_API_TOKEN=f"api-{api}",
        )
        assert result.returncode == 0, result.stdout + result.stderr
        state = (tmp_path / "run/macos-services.env").read_text()
        assert f"api-{api}" not in state and f"controller-{controller}" not in state
        states.append(state)
    assert len(set(states)) == 3


def test_unreachable_controller_prevents_false_success_and_web_start(launch, tmp_path):
    (tmp_path / "logs").mkdir()
    result = launch(
        "--model", "ovisocr2", "--no-open", PANDOCR_MODEL_CONTROLLER_TOKEN="test", MOCK_HEALTH="failed"
    )
    assert result.returncode != 0
    assert "macos-controller.log" in result.stdout + result.stderr
    assert "web " not in (tmp_path / "trace").read_text()


def test_model_only_stop_leaves_controller_and_web_full_stop_includes_controller(launch, tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    marker = run / "macos-controller.pid"
    marker.write_text("4567")
    assert launch(script="stop-macos-models.sh").returncode == 0
    assert marker.is_file() and not (tmp_path / "stopped").exists()
    assert launch(script="stop-macos.sh").returncode == 0
    assert not marker.exists() and (tmp_path / "stopped").is_file()


def test_direct_start_accepts_current_ovisocr3_model_name(launch, tmp_path):
    shutil.copyfile(PROJECT / "scripts/start-macos.sh", tmp_path / "scripts/start-macos.sh")
    result = launch(
        script="start-macos.sh",
        PANDOCR_ACTIVE_MODEL_ON_START="ovisocr3",
        PANDOCR_MODEL_SELECTION_CHECK_ONLY="1",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Selected macOS logical model: ovisocr2" in result.stdout


@pytest.mark.parametrize("existing", ["backend", "adapter", "none"])
def test_hpd_preserves_surviving_process_and_probes_both_ports(launch, tmp_path, existing):
    shutil.copyfile(PROJECT / "scripts/start-macos.sh", tmp_path / "scripts/start-macos.sh")
    with (tmp_path / "test-hooks").open("a", encoding="utf8", newline="\n") as stream:
        stream.write(r"""
kill() { [[ "$1" == -0 && ( "$2" == 5678 || "$2" == 6789 ) ]]; }
ps() {
    case "$*" in
      *5678*) echo 'python -m uvicorn hpd_parsing_macos_server:app' ;;
      *6789*) echo 'python -m uvicorn hpd_parsing_adapter:app' ;;
    esac
}
""")
    executable(
        tmp_path / ".venv-hpd-parsing-macos/bin/python",
        r"""
cat >/dev/null
echo "launch $* ${HPD_PARSING_BACKEND:-unset} ${HPD_PARSING_MAX_TOKENS:-unset}" >> trace
case "$*" in
  *hpd_parsing_macos_server:app*) echo 5678 ;;
  *hpd_parsing_adapter:app*) echo 6789 ;;
esac
""",
    )
    run = tmp_path / "run"
    run.mkdir()
    if existing == "backend":
        (run / "hpd-parsing-backend.pid").write_text("5678\n")
    if existing == "adapter":
        (run / "hpd-parsing.pid").write_text("6789\n")
    result = launch(
        script="start-macos.sh",
        PANDOCR_SKIP_WEB="1",
        HPD_PARSING_BACKEND_PORT="9318",
        PANDOCR_ACTIVE_MODEL_ON_START="hpd-parsing",
        STARTUP_TIMEOUT_SECONDS="1",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    trace = (tmp_path / "trace").read_text(encoding="utf8")
    launches = [line for line in trace.splitlines() if line.startswith("launch ")]
    assert sum("hpd_parsing_macos_server:app" in line for line in launches) == (existing != "backend")
    assert sum("hpd_parsing_adapter:app" in line for line in launches) == (existing != "adapter")
    assert all(line.endswith("transformers-mps 4096") for line in launches)
    assert ":9318/health" in trace and ":9305/health" in trace


def test_native_service_check_uses_selected_python_with_authorization(launch, tmp_path):
    import sys
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    observed = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            observed.append((self.path, self.headers.get("Authorization")))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"data":[{"id":"pp-ocrv6"}]}')

    shutil.copyfile(PROJECT / "scripts/test-macos.sh", tmp_path / "scripts/test-macos.sh")
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as fake_server:
        thread = threading.Thread(target=fake_server.serve_forever, daemon=True)
        thread.start()
        try:
            result = launch(
                script="test-macos.sh",
                PANDOCR_WEB_PYTHON=Path(sys.executable).as_posix(),
                PANDOCR_ENABLE_PADDLEOCR_VL="0",
                PANDOCR_ENABLE_PPOCRV6="1",
                PANDOCR_API_TOKEN="test-credential",
                PANDOCR_PORT=str(fake_server.server_port),
                NO_PROXY="127.0.0.1",
            )
        finally:
            fake_server.shutdown()
            thread.join()
    assert result.returncode == 0, result.stdout + result.stderr
    assert observed == [("/api/models", "Bearer test-credential")]
    assert "test-credential" not in result.stdout + result.stderr
