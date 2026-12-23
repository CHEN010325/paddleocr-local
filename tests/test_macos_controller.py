"""Exercise the native controller over ASGI without launching Apple runtimes."""

import importlib
import os
import subprocess
import sys
import threading
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def controller(tmp_path, monkeypatch):
    # The controller and Web normally import server in two different processes.
    with patch.dict(
        os.environ,
        {
            "PANDOCR_MODEL_CONTROLLER_TOKEN": "test-macos-controller",
            "PANDOCR_MODEL_CONTROL": "none",
            "PANDOCR_ENGINE_CONFIG": "",
            "PANDOCR_TASK_DATA_DIR": str(tmp_path / "tasks"),
            "PANDOCR_ACTIVE_MODEL_ON_START": "unlimited-ocr",
            "UNLIMITED_OCR_SUPPORTED_BACKENDS": "transformers",
            "UNLIMITED_OCR_BACKEND": "transformers",
            "PANDOCR_MACOS_VENV": str(tmp_path / "paddle"),
            "PANDOCR_MACOS_BACKEND": "mlx",
            "OVISOCR2_MACOS_VENV": str(tmp_path / "ovis"),
            "HPD_PARSING_MACOS_VENV": str(tmp_path / "not-installed"),
        },
    ):
        with patch.dict(sys.modules):
            sys.modules.pop("server", None)
            sys.modules.pop("macos_controller", None)
            module = importlib.import_module("macos_controller")
            for name in ("paddle", "ovis"):
                executable = tmp_path / name / "bin" / "python"
                executable.parent.mkdir(parents=True)
                executable.touch(mode=0o755)
            for command in ("paddlex", "mlx_vlm.server", "activate"):
                (tmp_path / "paddle" / "bin" / command).touch(mode=0o755)
            active = ["unlimited-ocr"]

            async def runtime_status(model_id):
                running = model_id == active[0]
                return {
                    "id": model_id,
                    "running": running,
                    "ready": running,
                    "state": "ready" if running else "unknown",
                    "containers": [],
                }

            monkeypatch.setattr(module.server, "model_runtime_status", runtime_status)
            calls = []

            def run(command, *, env, **kwargs):
                calls.append(command[-1])
                if command[-1].endswith("start-macos.sh"):
                    active[0] = env["PANDOCR_ACTIVE_MODEL_ON_START"]
                    assert env["PANDOCR_SKIP_WEB"] == "1"
                    assert (
                        sum(
                            env[key] == "1"
                            for key in env
                            if key.startswith("PANDOCR_ENABLE_")
                            and key not in {"PANDOCR_ENABLE_API_DOCS", "PANDOCR_ENABLE_NAVIDC_OCR"}
                        )
                        == 1
                    )
                return subprocess.CompletedProcess(command, 0)

            monkeypatch.setattr(module.subprocess, "run", run)
            with TestClient(module.app, headers={"X-Pandocr-Controller-Token": module.TOKEN}) as client:
                yield module, client, calls


def test_macos_backend_contract_is_authenticated_and_matches_web(controller):
    module, client, calls = controller
    for path in ["/health", "/model-runtime", "/unlimited-ocr/backend"]:
        assert client.get(path, headers={"X-Pandocr-Controller-Token": ""}).status_code == 401
    assert client.get("/health").json()["controlAvailable"]
    response = client.get("/unlimited-ocr/backend")
    assert response.status_code == 200
    assert response.json()["backend"] == "transformers"
    assert response.json()["supportedBackends"] == ["transformers"]
    assert response.json()["runtime"]["ready"]
    assert client.post("/unlimited-ocr/backend", json={"backend": "sglang"}).status_code == 400
    assert client.post("/unlimited-ocr/backend", json={"backend": "transformers"}).status_code == 200
    assert calls == []


def test_macos_lease_prevents_stop_until_released(controller):
    _, client, calls = controller
    lease = client.post("/ocr-leases/acquire", json={"modelId": "unlimited-ocr"}).json()
    response = client.post("/model-runtime/switch", json={"modelId": "pp-ocrv6"})
    assert response.status_code == 409
    assert calls == []
    assert client.delete("/ocr-leases/" + lease["leaseId"]).json()["released"]
    response = client.post("/model-runtime/switch", json={"modelId": "pp-ocrv6"})
    assert response.status_code == 200
    assert response.json()["activeModelId"] == "pp-ocrv6"
    assert calls == ["pp-ocrv6", "scripts/stop-macos-models.sh", "scripts/start-macos.sh"]


def test_macos_failed_import_never_stops_the_healthy_model(controller, monkeypatch):
    module, client, calls = controller
    original = module.subprocess.run

    def incompatible(command, **kwargs):
        if command[-1] == "paddleocr-vl-1.8":
            assert command[-2] == "--model"
            assert str(command[0]).endswith("python")
            raise subprocess.CalledProcessError(1, command, stderr="invalid dependency")
        return original(command, **kwargs)

    monkeypatch.setattr(module.subprocess, "run", incompatible)
    response = client.post("/model-runtime/switch", json={"modelId": "paddleocr-vl-1.6"})
    assert response.status_code == 500
    assert calls == []
    assert "invalid dependency" in response.json()["detail"]
    assert client.get("/model-runtime").json()["activeModelId"] == "unlimited-ocr"


def test_macos_rejects_lease_during_switch(controller, monkeypatch):
    module, client, _ = controller
    started, resume = threading.Event(), threading.Event()
    original = module.subprocess.run

    def pause(command, **kwargs):
        started.set()
        assert resume.wait(10)
        return original(command, **kwargs)

    monkeypatch.setattr(module.subprocess, "run", pause)
    worker = threading.Thread(
        target=client.post, args=("/model-runtime/switch",), kwargs={"json": {"modelId": "pp-ocrv6"}}
    )
    worker.start()
    try:
        assert started.wait(5)
        assert client.post("/ocr-leases/acquire", json={"modelId": "unlimited-ocr"}).status_code == 409
        assert client.post("/model-runtime/switch", json={"modelId": "ovisocr2"}).status_code == 409
    finally:
        resume.set()
        worker.join(10)
    assert client.get("/model-runtime").json()["operation"]["state"] == "ready"


def test_mac_rejects_unknown_or_uninstalled_target_before_stopping(controller):
    _, client, calls = controller
    assert client.post("/model-runtime/switch", json={"modelId": "invalid"}).status_code == 400
    assert client.post("/model-runtime/switch", json={"modelId": "hpd-parsing"}).status_code == 409
    assert calls == []


@pytest.mark.parametrize("entry", ["paddlex", "activate", "mlx_vlm.server"])
def test_missing_paddle_entrypoint_does_not_stop_working_model(controller, tmp_path, entry):
    _, client, calls = controller
    (tmp_path / "paddle" / "bin" / entry).unlink()
    response = client.post("/model-runtime/switch", json={"modelId": "paddleocr-vl-1.8"})
    assert response.status_code == 409
    assert calls == []
    assert client.get("/model-runtime").json()["activeModelId"] == "unlimited-ocr"
    if entry == "mlx_vlm.server":
        assert client.post("/model-runtime/switch", json={"modelId": "pp-ocrv6"}).status_code == 200


def test_mac_failure_is_reported_and_switch_can_be_retried(controller, monkeypatch):
    module, client, _ = controller

    def fail(command, **_):
        raise subprocess.CalledProcessError(1, command)

    with monkeypatch.context() as context:
        context.setattr(module.subprocess, "run", fail)
        assert client.post("/model-runtime/switch", json={"modelId": "pp-ocrv6"}).status_code == 500
        assert client.get("/model-runtime").json()["operation"]["state"] == "error"
    assert client.post("/model-runtime/switch", json={"modelId": "ovisocr3"}).status_code == 200
    assert client.get("/model-runtime").json()["activeModelId"] == "ovisocr2"
