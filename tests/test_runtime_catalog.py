"""Real startup configuration, isolated from the other application imports."""

import importlib
import os
import sys
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def load(tmp_path):
    def configured(catalog, **overrides):
        settings = {
            "PANDOCR_ENGINE_CONFIG": "",
            "PANDOCR_MODEL_CATALOG": catalog,
            "PANDOCR_MODEL_CONTROL": "none",
            "PANDOCR_TASK_DATA_DIR": str(tmp_path),
            "PANDOCR_API_TOKEN": "",
            "PANDOCR_ENABLE_OVISOCR2": "1",
            "PANDOCR_ENABLE_UNLIMITED_OCR": "1",
            "PANDOCR_ENABLE_HPD_PARSING": "1",
            "PANDOCR_ENABLE_NAVIDC_OCR": "1",
        }
        with patch.dict(sys.modules), patch.dict(os.environ, {**settings, **overrides}):
            sys.modules.pop("server", None)
            return importlib.import_module("server")

    return configured


def test_cpu_only_catalog_is_authoritative_for_routes_runtime_and_leases(load):
    server = load("pp-ocrv6")
    server.fetch_http_health = AsyncMock(return_value=(False, {}))
    client = TestClient(server.app)
    assert [m["id"] for m in client.get("/api/models").json()["data"]] == ["pp-ocrv6"]
    assert list(client.get("/api/model-runtime").json()["models"]) == ["pp-ocrv6"]
    assert server.fetch_http_health.await_count == 1
    assert not server.ENABLE_OVISOCR2 and not server.ENABLE_HPD_PARSING
    assert not server.ENABLE_UNLIMITED_OCR and not server.ENABLE_NAVIDC_OCR
    for route in (
        "paddleocr-vl-1.6",
        "paddleocr-vl-1.8",
        "unlimited-ocr",
        "ovisocr3",
        "hpd-parsing",
        "navidc-ocr",
    ):
        response = client.post("/api/" + route, json={"image": "eA=="})
        assert response.status_code in (400, 404), (route, response.text)
    assert server.fetch_http_health.await_count == 1


def test_ovis3_startup_alias_matches_catalog_and_unified_requests(load):
    server = load("pp-ocrv6,ovisocr3,ovisocr2", PANDOCR_ACTIVE_MODEL_ON_START="ovisocr3")
    assert server.MODEL_CATALOG_IDS == ["pp-ocrv6", "ovisocr2"]
    assert server.DEFAULT_RUNTIME_MODEL_ID == "ovisocr2"
    assert server.ModelSwitchRequest(modelId="ovisocr3").modelId == "ovisocr2"
    server.run_ovisocr2_request = AsyncMock(return_value={"markdown": "ok"})
    client = TestClient(server.app)
    assert client.post("/api/parse", json={"image": "eA=="}).json() == {"markdown": "ok"}


def test_remote_lifecycle_cannot_switch_or_deploy_hidden_models(load):
    server = load("pp-ocrv6", PANDOCR_MODEL_CONTROL="remote")
    server.controller_api_request = AsyncMock(return_value={})
    client = TestClient(server.app)
    for action in ("switch", "deploy"):
        result = client.post("/api/model-runtime/" + action, json={"modelId": "navidc-ocr"})
        assert result.status_code == 400, result.text
    server.controller_api_request.assert_not_awaited()


def test_invalid_remote_controller_json_is_a_gateway_error(load):
    server = load(
        "pp-ocrv6", PANDOCR_MODEL_CONTROL="remote", PANDOCR_MODEL_CONTROLLER_URL="http://controller"
    )
    with patch.object(
        httpx.AsyncClient, "request", AsyncMock(return_value=httpx.Response(200, content=b"not-json"))
    ):
        client = TestClient(server.app, raise_server_exceptions=False)
        assert client.get("/api/model-runtime").status_code == 502
