"""Logging, health checks and settings that operators rely on."""

import importlib
import logging
import re
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import ocr_pages


@pytest.fixture
def server():
    module = importlib.import_module("server")
    with patch.dict(module.readiness_cache, {"checked_at": -1000.0, "problems": []}):
        yield module


@pytest.fixture
def web(server):
    return TestClient(server.app)


# --- logs ----------------------------------------------------------------------------


def test_every_response_names_its_request(web):
    generated = web.get("/healthz").headers["x-request-id"]
    assert re.fullmatch(r"[0-9a-f]{12}", generated)
    assert web.get("/healthz", headers={"X-Request-ID": "from-proxy_1"}).headers["x-request-id"] == "from-proxy_1"
    forged = web.get("/healthz", headers={"X-Request-ID": "x ERROR forged line"}).headers["x-request-id"]
    assert re.fullmatch(r"[0-9a-f]{12}", forged)


def test_calls_to_the_model_services_carry_the_request_id(server):
    token = ocr_pages._request_id.set("abc123")
    try:
        client = server.internal_client(1)
        assert client.headers["x-request-id"] == "abc123"
    finally:
        ocr_pages._request_id.reset(token)
    assert "x-request-id" not in server.internal_client(1).headers


def access(method, path, status):
    return logging.LogRecord(
        "uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d', ("127.0.0.1", method, path, "1.1", status), None,
    )


@pytest.mark.parametrize("record, shown", [
    (access("GET", "/api/model-runtime", 200), False),
    (access("GET", "/health?x=1", 200), False),
    (access("GET", "/readyz", 503), True),
    (access("POST", "/api/ocr", 200), True),
    (logging.LogRecord("pandocr", logging.INFO, "", 0, "text", None, None), True),
])
def test_successful_polling_is_not_logged(record, shown):
    assert ocr_pages._LogContext().filter(record) is shown
    assert record.request_id == "-"


@pytest.fixture
def root_logger():
    root = logging.getLogger()
    level, handlers = root.level, [(handler, handler.formatter, list(handler.filters)) for handler in root.handlers]
    yield root
    root.setLevel(level)
    for handler, formatter, filters in handlers:
        handler.setFormatter(formatter)
        handler.filters = filters


def test_log_lines_have_a_time_and_a_level(root_logger):
    handler = logging.StreamHandler()
    root_logger.addHandler(handler)
    try:
        ocr_pages.configure_logging("warning")
        ocr_pages.configure_logging("warning")
        assert root_logger.level == logging.WARNING and len(handler.filters) == 1
        record = logging.LogRecord("pandocr", logging.WARNING, "", 0, "full disk", None, None)
        handler.filter(record)
        assert re.fullmatch(r"\d{4}-\d\d-\d\dT[\d:]{8}[+-]\d{4} WARNING \[-\] pandocr: full disk", handler.format(record))
        ocr_pages.configure_logging("loud")
        assert root_logger.level == logging.INFO
    finally:
        root_logger.removeHandler(handler)


# --- health ------------------------------------------------------------------------------


def test_ready_needs_storage_but_no_running_model(server, web):
    assert web.get("/healthz").json() == {"status": "ok"}
    with patch.object(server, "MODEL_CONTROL_MODE", "none"):
        ready = web.get("/readyz")
        assert ready.status_code == 200 and ready.json()["problems"] == []
        server.readiness_cache["checked_at"] = -1000.0
        with patch.object(server, "check_task_storage", side_effect=OSError("read-only")):
            failed = web.get("/readyz")
        assert failed.status_code == 503 and failed.json()["problems"] == ["task storage is not writable"]
        # Probes every few seconds do not write to the disk each time.
        with patch.object(server, "check_task_storage") as check:
            assert web.get("/readyz").status_code == 503
        check.assert_not_called()


@pytest.mark.parametrize("answer, problem", [
    ({"return_value": {"status": "ok"}}, None),
    ({"return_value": {"status": "error"}}, "reports a problem"),
    ({"side_effect": HTTPException(401, "Invalid controller token")}, "not usable"),
])
def test_ready_needs_the_controller_when_one_is_configured(server, web, answer, problem):
    with patch.object(server, "MODEL_CONTROL_MODE", "remote"), patch.object(server, "controller_api_request", AsyncMock(**answer)):
        response = web.get("/readyz")
    assert response.status_code == (503 if problem else 200)
    assert problem is None or problem in response.json()["problems"][0]


def test_the_api_description_is_readable_when_documentation_is_enabled(server, web):
    with patch.object(server, "API_TOKEN", "secret"):
        assert web.get("/api/openapi.json").status_code == 401
        with patch.object(server, "ENABLE_API_DOCS", True):
            assert web.get("/api/openapi.json").status_code == 200
            assert web.get("/api/tasks").status_code == 401


# --- settings -----------------------------------------------------------------------------


@pytest.mark.parametrize("text, value, warned", [("", 7, False), (" 12 ", 12, False), ("12x", 7, True), ("nan", 7, True)])
def test_unreadable_numbers_are_reported_by_name(server, monkeypatch, caplog, text, value, warned):
    monkeypatch.setenv("PANDOCR_EXAMPLE", text)
    with caplog.at_level("WARNING"):
        assert server.parse_nonnegative_float_env("PANDOCR_EXAMPLE", "7") == value
    assert ("PANDOCR_EXAMPLE" in caplog.text) is warned


def test_page_limits_survive_a_typing_error(server, caplog):
    assert server.whole_number("OVISOCR3_MAX_PAGES_PER_REQUEST", "20", 50) == 20
    assert server.whole_number("OVISOCR3_MAX_PAGES_PER_REQUEST", "20 pages", 50) == 50
    assert "OVISOCR3_MAX_PAGES_PER_REQUEST" in caplog.text


@pytest.mark.parametrize("layout", ["detached", "loose", "packed", "unknown", "none"])
def test_the_commit_of_a_checkout_is_found(server, tmp_path, layout):
    git = tmp_path / ".git"
    if layout != "none":
        (git / "refs/heads").mkdir(parents=True)
        (git / "HEAD").write_text("abc\n" if layout == "detached" else "ref: refs/heads/main\n")
        (git / "packed-refs").write_text("# pack-refs\n" + ("abc refs/heads/main\n" if layout == "packed" else ""))
    if layout == "loose":
        (git / "refs/heads/main").write_text("abc\n")
    assert server.checkout_commit(tmp_path) == ("" if layout in ("unknown", "none") else "abc")


def test_the_source_digest_ignores_line_endings(server, tmp_path):
    digests = []
    for newline in (b"\n", b"\r\n"):
        (tmp_path / "server.py").write_bytes(b"a" + newline)
        server.source_digest.cache_clear()
        with patch.object(server, "PROJECT_ROOT", tmp_path):
            digests.append(server.source_digest())
    server.source_digest.cache_clear()
    assert digests[0] == digests[1] != server.source_digest()


def test_models_the_user_runs_without_a_controller_may_run_together(server):
    statuses = {name: {"running": True, "ready": True} for name in ("paddleocr-vl-1.8", "pp-ocrv6")}
    import asyncio
    with patch.object(server, "model_control_available", lambda: False):
        for shared in (True, False):
            with patch.object(server, "MODELS_SHARE_ONE_GPU", shared):
                assert asyncio.run(server.runtime_exclusivity_snapshot(statuses))["exclusivityViolation"] is shared


# --- controller -----------------------------------------------------------------------------


@pytest.mark.parametrize("token, supplied, status", [
    ("a" * 32, "a" * 32, 200), ("a" * 32, "b", 401), ("a" * 32, "", 401), ("a" * 32, "ü", 401),
    ("", "x", 503), ("local-dev-controller-token", "local-dev-controller-token", 503),
])
def test_the_controller_refuses_unknown_and_published_tokens(token, supplied, status):
    controller = importlib.import_module("controller")
    with (
        patch.object(controller, "CONTROLLER_TOKEN", token),
        patch.object(controller.server, "build_model_runtime_payload", AsyncMock(return_value={})),
    ):
        response = TestClient(controller.app).get(
            "/model-runtime", headers={"X-Pandocr-Controller-Token": supplied.encode("latin-1")},
        )
    assert response.status_code == status


# --- NaviDC-OCR ----------------------------------------------------------------------------


@pytest.mark.parametrize("total, free, share, small", [
    (24576, 24000, 0.416, False), (12288, 12000, 0.833, False), (8192, 7900, 0.9, True), (16303, 8000, 0.459, True),
])
def test_navidc_takes_the_memory_it_needs_and_not_more_than_is_free(monkeypatch, total, free, share, small):
    adapter = importlib.import_module("navidc_ocr_adapter")
    monkeypatch.setenv("PANDOCR_GPU_DEVICE_ID", "1")
    output = SimpleNamespace(stdout=f"{total}, {free}\n")
    with patch.object(subprocess, "run", return_value=output) as run:
        limits = adapter.gpu_limits()
        assert run.call_args.args[0][-1] == "--id=1"
        assert limits["gpu_memory_utilization"] == share
        # vLLM does not start when one request with the largest picture does not fit.
        assert limits["max_model_len"] == (16384 if small else 32768)
        assert limits.get("mm_processor_kwargs") == ({"max_pixels": 6422528} if small else None)
        with patch.object(adapter, "GPU_MEMORY_UTILIZATION", "0.7"):
            assert adapter.gpu_limits()["gpu_memory_utilization"] == 0.7
