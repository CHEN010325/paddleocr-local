import asyncio
import base64
import json
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def managed(monkeypatch):
    import server

    monkeypatch.setattr(server, "API_TOKEN", "")
    monkeypatch.setattr(server, "ENGINE_SETTINGS", None)
    monkeypatch.setattr(server, "MODEL_CATALOG_IDS", ["pp-ocrv6", "ovisocr2"])
    monkeypatch.setattr(server, "MAX_REQUEST_BYTES", 2 * 1024 * 1024)
    monkeypatch.setattr(server, "MAX_HTTP_BODY_BYTES", 4 * 1024 * 1024)
    runner = AsyncMock(return_value={"markdown": "recognised"})
    monkeypatch.setattr(server, "run_ppocrv6_request", runner)
    monkeypatch.setattr(server, "run_ovisocr2_request", runner)
    return server, TestClient(server.app, raise_server_exceptions=False), runner


def test_file_limit_applies_to_decoded_input_equally_for_both_transports(managed, monkeypatch):
    server, client, runner = managed
    monkeypatch.setattr(server, "MAX_REQUEST_BYTES", 12)
    for size, expected in [(12, 200), (13, 413)]:
        content = b"A" * size
        encoded = "data:image/png;base64," + base64.b64encode(content).decode()
        data = {"modelId": "pp-ocrv6", "fileType": "1"}
        binary = client.post("/api/parse", files={"file": ("test.png", content)}, data=data)
        assert binary.status_code == expected
        response = client.post("/api/parse", json=dict(data, image=encoded))
        assert response.status_code == expected, response.text
    assert runner.await_count == 2


@pytest.mark.parametrize(
    "key,value",
    [
        ("fileType", "not a number"),
        ("fileType", "42"),
        ("minPixels", "3.1"),
        ("temperature", "NaN"),
        ("topP", "inf"),
        ("useChartRecognition", "maybe"),
    ],
)
def test_invalid_controls_rejected_consistently_before_model_acquisition(managed, key, value):
    _, client, runner = managed
    fields = {"modelId": "pp-ocrv6", key: value}
    form = client.post("/api/parse", files={"file": ("x.png", b"image")}, data=fields)
    assert form.status_code == 422, form.text
    payload = client.post("/api/parse", json=dict(fields, image="aW1hZ2U="))
    assert payload.status_code == 422, payload.text
    runner.assert_not_awaited()


def test_empty_or_invalid_payloads_rejected_before_model_acquisition(managed):
    _, client, runner = managed
    for image in ["invalid!", "data:image/png;base64,", ""]:
        r = client.post("/api/parse", json={"modelId": "pp-ocrv6", "image": image})
        assert r.status_code == 400, r.text
    r = client.post("/api/parse", files={"file": ("empty.png", b"")}, data={"modelId": "pp-ocrv6"})
    assert r.status_code == 400
    runner.assert_not_awaited()


def test_multipage_reconstruction_accepts_over_one_mib_of_json_on_both_services(managed, monkeypatch):
    import ovisocr2_adapter as adapter

    _, client, runner = managed
    pages = [{"pageIndex": i, "rawOutput": "line " * 3300} for i in range(65)]
    fields = {
        "modelId": "ovisocr3",
        "task": "document_auto",
        "enhanceOnly": "true",
        "fileType": "0",
        "pageResults": json.dumps(pages),
    }
    assert len(fields["pageResults"]) > 1024 * 1024
    files = {"file": ("doc.pdf", b"%PDF-1.7", "application/pdf")}
    response = client.post("/api/parse", files=files, data=fields)
    assert response.status_code == 200, response.text
    parsed, content = runner.await_args.args
    assert content == b"%PDF-1.7" and parsed.enhanceOnly and parsed.pageResults == pages
    assert parsed.modelId == "ovisocr2"

    async def process(request, data, kind):
        assert data == b"%PDF-1.7" and kind == 0
        assert json.loads((await request.form())["pageResults"]) == pages
        return {"ok": True}

    monkeypatch.setattr(adapter, "run_task_request", process)
    direct = TestClient(adapter.app).post("/ocr", files=files, data=fields)
    assert direct.status_code == 200 and direct.json() == {"ok": True}


def test_bad_direct_ovis_request_is_a_client_error():
    import ovisocr2_adapter as adapter

    client = TestClient(adapter.app, raise_server_exceptions=False)
    for request in [
        dict(json=[]),
        dict(json={"file": "eA==", "fileType": "bad"}),
        dict(files={"file": ("x.png", b"x")}, data={"fileType": "2"}),
    ]:
        assert client.post("/ocr", **request).status_code in {400, 422}


def test_caller_cancellation_during_lease_release_does_not_block_following_jobs(monkeypatch):
    import server

    async def exercise():
        started, finish, released = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def controller(method, path):
            assert method == "DELETE" and path == "/ocr-leases/active"
            started.set()
            await finish.wait()
            released.set()

        monkeypatch.setattr(server, "MODEL_CONTROL_MODE", "remote")
        monkeypatch.setattr(server, "model_runtime_lock", asyncio.Lock())
        monkeypatch.setattr(server, "controller_api_request", controller)
        monkeypatch.setattr(server, "ocr_active_count", 1)
        monkeypatch.setattr(server, "ocr_semaphore", asyncio.Semaphore(0))
        release = asyncio.create_task(server.release_ocr_slot("active"))
        await asyncio.wait_for(started.wait(), 1)
        release.cancel()
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await release
        await asyncio.wait_for(released.wait(), 1)
        await asyncio.wait_for(server.ocr_semaphore.acquire(), 1)
        assert server.ocr_semaphore.locked() and server.ocr_active_count == 0

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "parser,field,bad_page",
    [
        ("parse_pipeline_response", "layoutParsingResults", {"markdown": {}}),
        ("parse_ppocr_response", "ocrResults", {"prunedResult": "broken"}),
    ],
)
def test_missing_or_invalid_pages_are_upstream_errors_not_successful_blank_documents(parser, field, bad_page):
    import server
    from fastapi import HTTPException

    for pages in (None, [], [bad_page], ["broken"]):
        with pytest.raises(HTTPException) as exc:
            getattr(server, parser)({"result": {field: pages}})
        assert exc.value.status_code == 502


@pytest.mark.parametrize("endpoint", ["web", "office"])
def test_cancelled_upload_cleans_partial_file_and_keeps_existing_target(endpoint, tmp_path):
    import office_converter
    import server

    destination = tmp_path / "new" / "upload.docx"
    destination.parent.mkdir()
    write = server.write_upload_to_path if endpoint == "web" else office_converter.write_upload

    async def run():
        stream = AsyncMock()
        stream.read.side_effect = [b"part", asyncio.CancelledError()]
        with pytest.raises(asyncio.CancelledError):
            await write(stream, destination)
        assert not destination.exists()
        destination.write_bytes(b"existing")
        stream.read.side_effect = [b"wrong", b""]
        with pytest.raises(FileExistsError):
            await write(stream, destination)
        assert destination.read_bytes() == b"existing"

    asyncio.run(run())


@pytest.mark.parametrize("endpoint", ["web", "office"])
def test_upload_destination_does_not_write_on_the_request_loop(endpoint, tmp_path, monkeypatch):
    import io
    import threading
    from pathlib import Path

    import office_converter
    import server
    from fastapi import UploadFile

    destination = tmp_path / "file.docx"
    write = server.write_upload_to_path if endpoint == "web" else office_converter.write_upload
    main_thread = threading.get_ident()
    opens = []
    original = Path.open

    def record_open(path, *args, **kwargs):
        if path == destination:
            opens.append(threading.get_ident())
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", record_open)
    asyncio.run(write(UploadFile(file=io.BytesIO(b"document")), destination))
    assert len(opens) == 1 and main_thread not in opens
    assert destination.read_bytes() == b"document"
