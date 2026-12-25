"""The Python helpers of the macOS launchers, with real processes and ports."""
import asyncio
import importlib.util
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def services(tmp_path, monkeypatch):
    module = load("macos_services")
    monkeypatch.setattr(module, "ROOT", tmp_path)
    return module


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_launch_starts_a_process_and_keeps_the_previous_log(services, tmp_path, capfd, monkeypatch):
    monkeypatch.setenv("PANDOCR_MACOS_LOCK_OWNER", "1")
    code = "import os; print('new', os.getcwd(), os.getenv('PANDOCR_MACOS_LOCK_OWNER'))"
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs/web.log").write_text("old")
    services.launch("logs/web.log", "127.0.0.1", str(free_port()), "PANDOCR_PORT", sys.executable, "-c", code)
    assert int(capfd.readouterr().out) > 0
    deadline = time.monotonic() + 30
    while "None" not in (text := (tmp_path / "logs/web.log").read_text()) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert text.split() == ["new", *str(tmp_path).split(), "None"]
    assert (tmp_path / "logs/web.log.1").read_text() == "old"


@pytest.mark.parametrize("host", ["127.0.0.1", "0.0.0.0"])
def test_launch_refuses_a_port_that_is_in_use(services, tmp_path, host):
    with socket.create_server(("127.0.0.1", 0)) as server, pytest.raises(SystemExit) as error:
        services.launch("logs/web.log", host, str(server.getsockname()[1]), "PANDOCR_PORT", sys.executable, "-V")
    assert "already used by" in str(error.value) and "PANDOCR_PORT=" in str(error.value)
    assert not (tmp_path / "logs").exists()


def test_the_state_follows_imports_settings_and_the_model(services, tmp_path, monkeypatch):
    for name in list(os.environ):
        if name.startswith((*services.MODEL_SETTINGS, "PANDOCR_")):
            monkeypatch.delenv(name)
    (tmp_path / "scripts").mkdir()
    for name, text in {"server.py": "import os\nif True:\n    from exporters import x", "exporters.py": "import server",
                       "ovisocr2_adapter.py": "import json", "unused.py": ""}.items():
        (tmp_path / name).write_text(text)
    monkeypatch.setenv("PANDOCR_ACTIVE_MODEL_ON_START", "ovisocr2")
    assert [path.name for path in services.source_files(["server.py"])] == ["exporters.py", "server.py"]
    first = {kind: services.state(kind) for kind in ("web", "models")}

    def changed():
        return {kind for kind in first if services.state(kind) != first[kind]}

    (tmp_path / "unused.py").write_text("changed")
    assert changed() == set()
    (tmp_path / "exporters.py").write_text("changed = 1")
    assert changed() == {"web"}
    (tmp_path / "exporters.py").write_text("import server")
    for name, kinds in {"PANDOCR_API_TOKEN": {"web"}, "OVISOCR2_PDF_DPI": {"web", "models"},
                        "PANDOCR_MACOS_CONTROLLER_PORT": {"web"}, "PANDOCR_MACOS_LOCK_OWNER": set()}.items():
        monkeypatch.setenv(name, "9")
        assert changed() == kinds, name
        monkeypatch.delenv(name)
    monkeypatch.setenv("PANDOCR_ACTIVE_MODEL_ON_START", "pp-ocrv6")
    assert changed() == {"models"}


def test_the_code_of_every_model_exists():
    module = load("macos_services")
    for entries in module.MODEL_CODE.values():
        for entry in entries:
            assert list(ROOT.glob(entry)), entry
    ovis = {path.name for path in module.source_files(module.MODEL_CODE["ovisocr2"])}
    assert {"ovisocr2_adapter.py", "ovisocr3_config.py", "ocr_pages.py", "manifest.json"} <= ovis


@pytest.mark.parametrize("backend", ["mlx", "native"])
def test_both_backends_get_the_same_pipeline_with_page_correction(services, tmp_path, monkeypatch, backend):
    for name, value in {"MLX_HOST": "127.0.0.1", "MLX_PORT": "9111", "MLX_MODEL": "local/model"}.items():
        monkeypatch.setenv(name, value)
    template = "pipeline_config_macos_mlx.template.yaml"
    (tmp_path / template).write_bytes((ROOT / template).read_bytes())
    services.pipeline(template, "out.yaml", backend)
    config = yaml.safe_load((tmp_path / "out.yaml").read_text(encoding="utf-8"))
    assert config["use_doc_preprocessor"] is True  # Otherwise the two switches in the page make requests fail.
    assert config["SubPipelines"]["DocPreprocessor"]["use_doc_unwarping"] is True
    engine = config["SubModules"]["VLRecognition"]["genai_config"]
    assert engine == {"backend": "native"} if backend == "native" else (
        engine["server_url"] == "http://127.0.0.1:9111/" and engine["client_kwargs"] == {"model_name": "local/model"})


@pytest.mark.parametrize("headers, status", [
    ({"host": "127.0.0.1:8111"}, 200),
    ({"host": "localhost:8111"}, 200),
    ({"host": "[::1]:8111"}, 200),
    ({"host": "models.lan:8111"}, 200),
    ({"host": "127.0.0.1:8111", "sec-fetch-site": "none"}, 200),  # The address was typed into a browser.
    ({"host": "127.0.0.1:8111", "origin": "https://evil.example"}, 403),
    ({"host": "127.0.0.1:8111", "origin": "null"}, 403),
    ({"host": "127.0.0.1:8111", "sec-fetch-site": "cross-site"}, 403),
    ({"host": "evil.example:8111"}, 403),  # DNS rebinding.
    ({"host": "127.0.0.1.evil.example"}, 403),
    ({}, 403),
])
def test_the_model_server_is_closed_to_web_pages(headers, status):
    module = load("macos_mlx_vlm_server")
    reached, sent = [], []

    async def app(scope, receive, send):
        reached.append(scope)
        await send({"type": "http.response.start", "status": 200, "headers": []})

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "headers": [(name.encode(), value.encode()) for name, value in headers.items()]}
    asyncio.run(module.LocalProgramsOnly(app, "models.lan")(scope, None, send))
    assert sent[0]["status"] == status and bool(reached) == (status == 200)
    assert all(name != b"access-control-allow-origin" for name, _ in sent[0]["headers"])


def test_the_check_runs_before_the_server_answers_for_all_origins(tmp_path):
    """The package allows any origin. A copy of its structure shows that ours comes first."""
    package = tmp_path / "mlx_vlm"
    (package / "server").mkdir(parents=True)
    (package / "__init__.py").touch()
    (package / "server/__init__.py").write_text(
        "from . import app as _app_module\nfor _n in dir(_app_module):\n"
        "    if not _n.startswith('__'): globals()[_n] = getattr(_app_module, _n)\n")
    (package / "server/app.py").write_text(
        "from fastapi import FastAPI\nfrom fastapi.middleware.cors import CORSMiddleware\napp = FastAPI()\n"
        "app.add_middleware(CORSMiddleware, allow_origins=['*'], allow_methods=['*'])\n"
        "@app.get('/v1/models')\ndef models(): return {}\n")
    (package / "server/cli.py").write_text(
        "def main():\n    from fastapi.testclient import TestClient\n    import mlx_vlm.server as server\n"
        "    client = TestClient(server.app, base_url='http://127.0.0.1')\n"
        "    page = {'Origin': 'https://evil.example', 'Access-Control-Request-Method': 'POST'}\n"
        "    print(client.get('/v1/models').status_code, client.options('/v1/models', headers=page).status_code)\n")
    result = subprocess.run([sys.executable, str(ROOT / "scripts/macos_mlx_vlm_server.py"), "--host", "127.0.0.1"],
                            env={**os.environ, "PYTHONPATH": str(tmp_path)}, capture_output=True, text=True)
    assert result.stdout.split() == ["200", "403"], result.stderr


@pytest.mark.parametrize("arguments, own_host", [([], "127.0.0.1"), (["--host", "models.lan"], "models.lan")])
def test_the_model_server_knows_its_own_name(monkeypatch, arguments, own_host):
    module = load("macos_mlx_vlm_server")
    app, cli = Mock(), Mock()
    monkeypatch.setitem(sys.modules, "mlx_vlm.server.app", Mock(app=app))
    monkeypatch.setattr(module, "import_module", lambda name: cli)
    monkeypatch.setattr(sys, "argv", ["server", *arguments])
    module.main()
    app.add_middleware.assert_called_once_with(module.LocalProgramsOnly, own_host=own_host)
    cli.main.assert_called_once()


def test_pages_cannot_open_a_socket_to_the_model_server():
    sent = []

    async def send(message):
        sent.append(message)

    scope = {"type": "websocket", "headers": [(b"host", b"[::1]:8111"), (b"origin", b"https://evil.example")]}
    asyncio.run(load("macos_mlx_vlm_server").LocalProgramsOnly(None)(scope, None, send))
    assert sent[0]["type"] == "websocket.close" and sent[0]["code"] == 1008
