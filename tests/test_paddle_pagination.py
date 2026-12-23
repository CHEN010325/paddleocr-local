"""Do not let a successful HTTP response silently discard PDF pages."""

import asyncio
import base64
import io
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException
from pypdf import PdfReader, PdfWriter

import server


def pdf(count):
    stream = io.BytesIO()
    with PdfWriter() as writer:
        for index in range(count):
            writer.add_blank_page(width=200 + index, height=300)
        writer.write(stream)
    return stream.getvalue()


def install_service(monkeypatch, respond):
    release = AsyncMock()
    monkeypatch.setattr(server, "acquire_ocr_slot", AsyncMock(return_value="lease"))
    monkeypatch.setattr(server, "release_ocr_slot", release)
    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(server.httpx, "AsyncClient", lambda **kwargs: client)
    return release


def pp_page(index, local=0):
    return {"prunedResult": {"page_index": local, "rec_texts": [f"P{index}"]}}


@pytest.mark.parametrize("count", [1, 10, 11, 23])
def test_ppocr_preserves_page_order_across_paddlex_default_limit(monkeypatch, count):
    calls = []

    def serve(request):
        payload = json.loads(request.content)
        assert payload["fileType"] == 0
        assert payload["visualize"] is False
        doc = PdfReader(io.BytesIO(base64.b64decode(payload["file"])))
        calls.append(len(doc.pages))
        # Default PaddleX serving stops *successfully* after the first ten images.
        pages = [pp_page(int(page.mediabox.width) - 200, local) for local, page in enumerate(doc.pages[:10])]
        return httpx.Response(200, json={"result": {"ocrResults": pages}})

    release = install_service(monkeypatch, serve)
    result = asyncio.run(server.run_ppocrv6_request(server.OCRRequest(visualize=False), pdf(count)))
    pages = result["layoutParsingResults"]
    assert len(pages) == count
    assert [p["page_index"] for p in pages] == list(range(count))
    assert [p["prunedResult"]["page_index"] for p in pages] == list(range(count))
    assert result["markdown"] == "\n\n".join(f"P{i}" for i in range(count))
    assert sum(calls) == count and max(calls) <= 10
    release.assert_awaited_once_with("lease")


@pytest.mark.parametrize("run", ["run_ocr_request", "run_ppocrv6_request"])
@pytest.mark.parametrize("returned", [1, 3])
def test_missing_and_extra_pages_rejected_with_one_lease_release(monkeypatch, run, returned):
    def serve(request):
        return httpx.Response(
            200,
            json={
                "result": {
                    "ocrResults": [pp_page(n) for n in range(returned)],
                    "layoutParsingResults": [{"markdown": {"text": "page"}}] * returned,
                }
            },
        )

    release = install_service(monkeypatch, serve)
    with pytest.raises(HTTPException) as caught:
        asyncio.run(getattr(server, run)(server.OCRRequest(fileType=0), pdf(2)))
    assert caught.value.status_code == 502
    assert str(returned) in caught.value.detail and "2" in caught.value.detail
    release.assert_awaited_once_with("lease")


def test_vl_keeps_native_multibatch_input_intact(monkeypatch):
    data = pdf(48)
    calls = []

    def serve(request):
        payload = json.loads(request.content)
        calls.append(payload["useLayoutDeform"])
        assert base64.b64decode(payload["file"]) == data
        pages = [{"markdown": {"text": str(i)}} for i in range(48)]
        return httpx.Response(200, json={"result": {"layoutParsingResults": pages}})

    release = install_service(monkeypatch, serve)
    result = asyncio.run(
        server.run_ocr_request(server.OCRRequest(useLayoutDeform=True), base64.b64encode(data).decode())
    )
    assert calls == [True]
    assert len(result["layoutParsingResults"]) == 48
    release.assert_awaited_once_with("lease")


@pytest.mark.parametrize(
    "error,status", [("timeout", 504), ("invalid-json", 502), ("connection", 502), ("service", 422)]
)
def test_failed_later_batch_never_returns_partial_success(monkeypatch, error, status):
    requests = []

    def serve(request):
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(200, json={"result": {"ocrResults": [pp_page(n) for n in range(10)]}})
        if error == "timeout":
            raise httpx.ReadTimeout("read timed out")
        if error == "connection":
            raise httpx.ConnectError("connection failed")
        return httpx.Response(200 if error == "invalid-json" else 422, text="private upstream data")

    release = install_service(monkeypatch, serve)
    with pytest.raises(HTTPException) as caught:
        asyncio.run(server.run_ppocrv6_request(server.OCRRequest(fileType=0), pdf(11)))
    assert caught.value.status_code == status
    assert "private upstream data" not in caught.value.detail
    release.assert_awaited_once_with("lease")


DOCUMENT_ADAPTERS = [
    ("run_hpd_parsing_request", "ENABLE_HPD_PARSING"),
    ("run_navidc_ocr_request", "ENABLE_NAVIDC_OCR"),
    ("run_ovisocr2_request", "ENABLE_OVISOCR2"),
    ("run_unlimited_ocr_request", "ENABLE_UNLIMITED_OCR"),
]


def model_result(n):
    return {
        "markdown": "body",
        "images": {},
        "layoutParsingResults": [{"markdown": {"text": f"p{i}"}} for i in range(n)],
    }


@pytest.mark.parametrize("runner,enabled", DOCUMENT_ADAPTERS)
@pytest.mark.parametrize(
    "case,status",
    [
        ("short", 502),
        ("invalid", 502),
        ("empty", 502),
        ("shape", 502),
        ("redirect", 502),
        ("timeout", 504),
        ("disconnect", 502),
        ("refused", 413),
        ("ok", 200),
    ],
)
def test_document_adapter_failures_and_pdf_counts(monkeypatch, runner, enabled, case, status):
    def respond(request):
        assert json.loads(request.content)["fileType"] == 0
        if case == "timeout":
            raise httpx.ReadTimeout("private-data")
        if case == "disconnect":
            raise httpx.ConnectError("private-data")
        if case == "invalid":
            return httpx.Response(200, text="private-data")
        if case == "redirect":
            return httpx.Response(307, text="private-data")
        if case == "refused":
            return httpx.Response(413, text="private-data")
        if case == "shape":
            return httpx.Response(200, json={"markdown": "private-data", "layoutParsingResults": [None, {}]})
        return httpx.Response(200, json=model_result({"short": 1, "empty": 0, "ok": 2}[case]))

    monkeypatch.setattr(server, enabled, True)
    monkeypatch.setattr(server, "MODEL_CONTROL_MODE", "none")
    release = install_service(monkeypatch, respond)
    call = getattr(server, runner)(server.OCRRequest(), pdf(2))
    if status == 200:
        assert len(asyncio.run(call)["layoutParsingResults"]) == 2
    else:
        with pytest.raises(HTTPException) as error:
            asyncio.run(call)
        assert error.value.status_code == status
        assert "private-data" not in error.value.detail
    release.assert_awaited_once_with("lease")


def test_ovis_document_only_reconstruction_has_no_new_pages(monkeypatch):
    result = dict(model_result(0), task="document_auto", enhancement={"crossPageTables": []})
    monkeypatch.setattr(server, "ENABLE_OVISOCR2", True)
    release = install_service(monkeypatch, lambda _: httpx.Response(200, json=result))
    request = server.OCRRequest(task="document_auto", enhanceOnly=True)
    assert asyncio.run(server.run_ovisocr2_request(request, pdf(2))) == result
    release.assert_awaited_once_with("lease")


@pytest.mark.parametrize("case", ["short", "missing", "malformed", "valid", "timeout", "failure"])
def test_stream_requires_valid_final_and_releases_once(monkeypatch, case):
    monkeypatch.setattr(server, "MODEL_CONTROL_MODE", "none")

    def upstream(request):
        if case == "timeout":
            raise httpx.ReadTimeout("private-data")
        frames = [json.dumps({"type": "progress", "markdown": "p1"})]
        if case in {"short", "valid"}:
            final = {"type": "final", "result": model_result(2 if case == "valid" else 1)}
            text = "<|det|>title [2, 3, 10, 20]<|/det|>Heading"
            final["result"]["markdown"] = text
            final["result"]["layoutParsingResults"][0]["markdown"]["text"] = text
            final["result"]["extra"] = "kept"
            frames.extend([json.dumps(final), json.dumps(final)])
        if case == "malformed":
            frames.append("private-data")
        if case == "failure":
            frames.append(json.dumps({"type": "error", "detail": "retry"}))
        return httpx.Response(200, text="\n".join(frames))

    release = install_service(monkeypatch, upstream)

    async def exercise():
        return [
            json.loads(line)
            async for line in server.stream_unlimited_ocr_events(server.OCRRequest(), pdf(2), "lease")
        ]

    events = asyncio.run(exercise())
    assert [e["type"] for e in events if e["type"] in ("final", "error")] == [
        "final" if case == "valid" else "error"
    ]
    assert "private-data" not in str(events)
    if case == "valid":
        result = events[-1]["result"]
        assert result["markdown"] == result["layoutParsingResults"][0]["markdown"]["text"] == "# Heading"
        assert result["extra"] == "kept"
    release.assert_awaited_once_with("lease")


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"error": "failed"},
        {"markdown": ["p1"]},
        {"text": {"status": "ok"}},
        {"result": 0},
        {"markdown": None},
        {"markdown": "p1", "layoutParsingResults": {}},
        {"markdown": "p1", "images": []},
        {"markdown": "p1", "layoutParsingResults": [{"markdown": {}}]},
        {"markdown": "p1", "layoutParsingResults": [{"markdown": {"text": None}}]},
        {"markdown": "p1", "layoutParsingResults": [{"markdown": {"text": "p1", "images": 1}}]},
    ],
)
def test_unlimited_malformed_success_is_not_a_blank_or_stringified_document(monkeypatch, body):
    monkeypatch.setattr(server, "ENABLE_UNLIMITED_OCR", True)
    monkeypatch.setattr(server, "MODEL_CONTROL_MODE", "none")
    release = install_service(monkeypatch, lambda _: httpx.Response(200, json=body))
    with pytest.raises(HTTPException) as error:
        asyncio.run(server.run_unlimited_ocr_request(server.OCRRequest(), pdf(1)))
    assert error.value.status_code == 502
    release.assert_awaited_once_with("lease")


@pytest.mark.parametrize("key", ["markdown", "text", "result"])
@pytest.mark.parametrize("text", ["", "legacy"])
def test_unlimited_single_string_responses_still_support_blank_pages(key, text):
    result = server.parse_unlimited_ocr_response({key: text})
    assert result["markdown"] == result["layoutParsingResults"][0]["markdown"]["text"] == text


@pytest.mark.parametrize("encoding", ["multipart", "json"])
def test_vl18_one_recognition_pass_preserves_source_pages_during_restructuring(
    monkeypatch, encoding, tmp_path
):
    import exporters
    from fastapi.testclient import TestClient

    document = pdf(2)
    options = {"restructurePages": True, "mergeTables": True, "relevelTitles": False}
    calls = []

    def upstream(request):
        data = json.loads(request.content)
        calls.append(data)
        merged = data.get("restructurePages") or request.url.path.endswith("/restructure-pages")
        texts = ["Alpha Beta", ""] if merged else ["Alpha", "Beta"]
        pages = []
        for idx, text in enumerate(texts):
            block = {"block_label": "table", "block_content": text, "block_bbox": [0, 0, 120, 60]}
            pages.append(
                {
                    "prunedResult": {"width": 200, "height": 300, "parsing_res_list": [block]},
                    "markdown": {"text": text, "images": {"image.png": f"p{idx}"}},
                }
            )
        if merged:
            assert request.url.path in ("/v1/layout-parsing", "/v1/restructure-pages")
        else:
            pages[0]["inputImage"] = "original"
        return httpx.Response(200, json={"result": {"layoutParsingResults": pages}})

    monkeypatch.setattr(server, "PADDLE_SERVICE_URL", "http://paddle/v1/layout-parsing")
    monkeypatch.setattr(server, "MODEL_CATALOG_ENV", "")
    monkeypatch.setattr(server, "MODEL_CONTROL_MODE", "none")
    release = install_service(monkeypatch, upstream)
    client = TestClient(server.app)
    if encoding == "multipart":
        response = client.post(
            "/api/parse",
            data={"modelId": "paddleocr-vl-1.8", **options},
            files={"file": ("example.pdf", document, "application/pdf")},
        )
    else:
        response = client.post(
            "/api/parse",
            json={
                "modelId": "paddleocr-vl-1.6",
                "image": base64.b64encode(document).decode(),
                **options,
            },
        )
    assert response.status_code == 200, response.text
    result = response.json()
    pages = result["layoutParsingResults"]
    assert len(pages) == 2 and result["markdown"].strip() == "Alpha Beta"
    task = {"mimeType": "application/pdf", "markdown": result["markdown"], "ocrResults": pages}
    path = tmp_path / "scanned.pdf"
    path.write_bytes(document)
    searchable = PdfReader(io.BytesIO(exporters.build_searchable_pdf(task, path)))
    assert [p.extract_text().strip() for p in searchable.pages] == ["Alpha", "Beta"]
    assert len(calls) == 2 and base64.b64decode(calls[0]["file"]) == document
    assert not calls[0].get("restructurePages") and not calls[0]["formatBlockContent"]
    assert "file" not in calls[1] and calls[1]["concatenatePages"] is False
    assert calls[1]["mergeTables"] and calls[1]["relevelTitles"] is False
    assert calls[1]["pages"][1]["markdownImages"] == {"image.png": "p1"}
    assert pages[0]["inputImage"] == "original"
    assert options.keys().isdisjoint(server.build_ppocr_payload(server.OCRRequest(**options), "eA==", 0))
    assert options.keys().isdisjoint(server.build_pipeline_payload(server.OCRRequest(), "eA==", 0))
    release.assert_awaited_once_with("lease")


@pytest.mark.parametrize(
    "failure", ["missing-pruned", "missing-pages", "bad-blocks", "postprocessor-short", "unavailable"]
)
def test_invalid_vl18_restructuring_fails_without_publishing_a_partial_result(monkeypatch, failure):
    urls = []

    def respond(request):
        urls.append(str(request.url))
        postprocess = len(urls) == 2
        if postprocess and failure == "unavailable":
            return httpx.Response(404)
        count = 1 if postprocess and failure == "postprocessor-short" else 2
        result = model_result(count)
        if failure != "missing-pruned":
            for page in result["layoutParsingResults"]:
                page["prunedResult"] = {"parsing_res_list": ["bad"] if failure == "bad-blocks" else []}
        if failure == "missing-pages":
            result["layoutParsingResults"].pop()
        return httpx.Response(200, json={"result": result})

    monkeypatch.setattr(server, "PADDLE_SERVICE_URL", "http://paddle/v3/layout-parsing/?region=1")
    release = install_service(monkeypatch, respond)
    with pytest.raises(HTTPException) as error:
        asyncio.run(server.run_ocr_request(server.OCRRequest(restructurePages=True), pdf(2)))
    assert error.value.status_code == 502
    if failure in {"unavailable", "postprocessor-short"}:
        assert urls[-1] == "http://paddle/v3/restructure-pages?region=1"
    else:
        assert len(urls) == 1
    release.assert_awaited_once_with("lease")
