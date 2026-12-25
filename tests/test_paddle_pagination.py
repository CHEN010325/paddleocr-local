"""Do not let a successful HTTP response silently discard PDF pages."""

import asyncio
import base64
import copy
import io
import json
import math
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


def test_ppocr_pages_carry_the_size_their_positions_refer_to():
    def page(angle=None):
        pruned = {"rec_texts": ["a"], "rec_scores": [1.0], "rec_boxes": [[3000, 10, 3900, 60]]}
        if angle is not None:
            pruned["doc_preprocessor_res"] = {"model_settings": {"use_doc_unwarping": False}, "angle": angle}
        return {"prunedResult": pruned, "inputImage": None}

    def sizes(results, info):
        pages = server.parse_ppocr_response({"result": {"ocrResults": results, "dataInfo": info}})
        return [(item.get("width"), item.get("height")) for item in pages["layoutParsingResults"]]

    # A photo is returned scaled down, so only the reported size is right.
    assert sizes([page()], {"type": "image", "width": 4000, "height": 3000}) == [(4000, 3000)]
    info = {"type": "pdf", "numPages": 3, "pages": [{"width": 400, "height": 600}] * 3}
    assert sizes([page(0), page(90), page(180)], info) == [(400, 600), (600, 400), (400, 600)]
    for unknown in (None, {}, {"pages": [None]}, {"width": "4000", "height": 3000}, {"width": 0, "height": 5}):
        assert sizes([page()], unknown) == [(None, None)]


def tilted_table(degrees, columns=((0, 200), (400, 90), (700, 300), (1000, 80)), rows=4, height=30):
    """What PP-OCR returns for a table on a page turned by some degrees."""
    cos, sin = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    cells = []
    for row in range(rows):
        for column, (left, width) in enumerate(columns):
            top = 100 + row * 60
            corners = ((left, top), (left + width, top), (left + width, top + height), (left, top + height))
            poly = [[round(x * cos - y * sin + 90), round(x * sin + y * cos + 90)] for x, y in corners]
            cells.append((f"r{row}c{column}", poly))
    # PP-OCR sorts by the upper left corner and swaps neighbours less than ten pixels apart.
    cells.sort(key=lambda cell: (cell[1][0][1], cell[1][0][0]))
    for last in range(len(cells) - 1):
        for at in range(last, -1, -1):
            (_, one), (_, two) = cells[at], cells[at + 1]
            if abs(two[0][1] - one[0][1]) >= 10 or two[0][0] >= one[0][0]:
                break
            cells[at], cells[at + 1] = cells[at + 1], cells[at]
    polys = [poly for _, poly in cells]
    return {
        "rec_texts": [text for text, _ in cells],
        "rec_scores": [int(text[1]) + int(text[3]) / 10 for text, _ in cells],
        "rec_polys": polys,
        "rec_boxes": [[min(x for x, _ in p), min(y for _, y in p), max(x for x, _ in p), max(y for _, y in p)]
                      for p in polys],
    }


@pytest.mark.parametrize("degrees", [-3, -1.3, 1.3, 3])
def test_the_rows_of_a_tilted_photo_are_read_from_left_to_right(degrees):
    expected = [f"r{row}c{column}" for row in range(4) for column in range(4)]
    pruned = tilted_table(degrees)
    # Rows that slope down a little are still sorted correctly by PP-OCR.
    assert (pruned["rec_texts"] == expected) == (degrees == 1.3)
    place = dict(zip(pruned["rec_texts"], pruned["rec_boxes"], strict=True))
    page = server.parse_ppocr_response({"result": {"ocrResults": [{"prunedResult": pruned}]}})["layoutParsingResults"][0]
    assert page["markdown"]["text"].split("\n") == expected
    # Corrections are stored by position, so every list has to keep the same order.
    assert page["prunedResult"]["rec_texts"] == [line["text"] for line in page["ocrLines"]] == expected
    for line in page["ocrLines"]:
        assert line["box"] == place[line["text"]]
        assert line["score"] == int(line["text"][1]) + int(line["text"][3]) / 10


def test_the_order_of_other_pages_is_left_to_ppocr():
    upright = {"rec_texts": ["second", "first", "third"],
               "rec_polys": [[[0, y], [400, y], [400, y + 30], [0, y + 30]] for y in (100, 0, 200)]}
    sideways = {"rec_texts": ["a", "b", "c"],
                "rec_polys": [[[x, 0], [x + 100, 400], [x + 70, 410], [x - 30, 10]] for x in (300, 0, 600)]}
    broken = {"rec_texts": ["a", "b", "c"], "rec_polys": [[1], [2], [3]]}
    short = {**tilted_table(3), "rec_polys": tilted_table(3)["rec_polys"][:-1]}
    words = {"rec_texts": ["b", "a"], "rec_polys": tilted_table(3)["rec_polys"][:2]}
    for pruned in (upright, sideways, broken, short, words, {}):
        before = copy.deepcopy(pruned)
        server.order_tilted_lines(pruned)
        assert pruned == before


def test_ppocr_does_not_ask_for_page_pictures_unless_told_to():
    payload = server.build_ppocr_payload(server.OCRRequest(), "data", 1)
    assert payload["visualize"] is False
    assert server.build_ppocr_payload(server.OCRRequest(visualize=True), "data", 1)["visualize"] is True


def test_every_managed_model_declares_the_options_it_uses():
    catalog = {model["id"]: model["capabilities"]["parsingOptions"] for model in server.model_catalog()}
    assert "markdownIgnoreLabels" in catalog["paddleocr-vl-1.8"]
    assert catalog["pp-ocrv6"] == ["useDocUnwarping", "useDocOrientationClassify"]
    assert all(set(options) <= set(server.OCRRequest.model_fields) for options in catalog.values())


def adapter_document(request, name):
    """What the services answer: pages, images and numbers count from one."""
    payload = json.loads(request.content)
    widths = [int(page.mediabox.width) - 200 for page in PdfReader(io.BytesIO(base64.b64decode(payload["file"]))).pages]
    pages = [{
        "pageIndex": index, "page_index": index + 1, "page_count": len(widths), "task": payload.get("task"),
        "rawOutput": f"raw {number}", "sourceHash": str(number), "documentExtras": {},
        "markdown": {"text": f"P{number} ![](images/{index + 1}.jpg)", "images": {f"images/{index + 1}.jpg": f"data {number}"}},
    } for index, number in enumerate(widths)]
    images = {key: value for page in pages for key, value in page["markdown"]["images"].items()}
    return payload, {
        "task": payload.get("task"), "markdown": "\n\n---\n\n".join(page["markdown"]["text"] for page in pages),
        "images": images, "layoutParsingResults": pages, "rawOutputs": [f"raw {number}" for number in widths],
    }


def check_joined_document(result, count):
    pages = result["layoutParsingResults"]
    assert [(page["pageIndex"], page["page_index"], page["page_count"]) for page in pages] == [
        (index, index + 1, count) for index in range(count)]
    for index, page in enumerate(pages):
        (name, data), = page["markdown"]["images"].items()
        assert data == result["images"][name] == f"data {index}"
        assert page["markdown"]["text"] == f"P{index} ![]({name})"
    assert result["markdown"] == "\n\n---\n\n".join(page["markdown"]["text"] for page in pages)
    assert len(result["images"]) == count and result["rawOutputs"] == [f"raw {index}" for index in range(count)]


@pytest.mark.parametrize("function, model_id", [
    ("run_hpd_parsing_request", "hpd-parsing"), ("run_navidc_ocr_request", "navidc-ocr"),
])
def test_long_documents_are_sent_in_parts_the_service_accepts(monkeypatch, function, model_id):
    sizes = []

    def serve(request):
        _, document = adapter_document(request, model_id)
        sizes.append(len(document["layoutParsingResults"]))
        return httpx.Response(200, json=document)

    release = install_service(monkeypatch, serve)
    monkeypatch.setattr(server, "ENABLE_" + model_id.upper().replace("-", "_"), True)
    monkeypatch.setattr(server, "document_page_limit", lambda _: 3)
    result = asyncio.run(getattr(server, function)(server.OCRRequest(), pdf(8)))
    assert sizes == [3, 3, 2]
    check_joined_document(result, 8)
    server.acquire_ocr_slot.assert_awaited_once()  # Another model cannot take over in the middle.
    release.assert_awaited_once()


def test_an_error_names_the_pages_of_the_document(monkeypatch):
    calls = []

    def serve(request):
        calls.append(request)
        if len(calls) == 2:
            return httpx.Response(502, json={"detail": "Page 1 was truncated"})
        return httpx.Response(200, json=adapter_document(request, "")[1])

    install_service(monkeypatch, serve)
    monkeypatch.setattr(server, "ENABLE_HPD_PARSING", True)
    monkeypatch.setattr(server, "document_page_limit", lambda _: 2)
    with pytest.raises(HTTPException) as error:
        asyncio.run(server.run_hpd_parsing_request(server.OCRRequest(), pdf(5)))
    assert error.value.status_code == 502
    assert error.value.detail.startswith("Pages 3-4: ") and "truncated" in error.value.detail


@pytest.mark.parametrize("outcome", ["joined", "nothing to join", "failed", "too long"])
def test_ovis_joins_tables_across_the_parts(monkeypatch, outcome):
    requests = []

    def serve(request):
        payload, document = adapter_document(request, "ovisocr2")
        requests.append(payload)
        if not payload["enhanceOnly"]:
            assert payload["crossPageTables"] is False
            return httpx.Response(200, json=document)
        assert [page["pageIndex"] for page in payload["pageResults"]] == list(range(5))
        assert [page["rawOutput"] for page in payload["pageResults"]] == [f"raw {index}" for index in range(5)]
        if outcome == "failed":
            return httpx.Response(500, json={"detail": "no renderer"})
        tables = [{"pages": [1, 2]}] if outcome == "joined" else []
        return httpx.Response(200, json={
            "task": payload["task"], "markdown": "One table", "images": {"table.png": "x"}, "layoutParsingResults": [],
            "enhancement": {"status": "complete", "crossPageTables": tables, "warnings": []},
        })

    install_service(monkeypatch, serve)
    monkeypatch.setattr(server, "ENABLE_OVISOCR2", True)
    monkeypatch.setattr(server, "document_page_limit", lambda _: 2)
    monkeypatch.setitem(server.OVISOCR3_PAGE_LIMITS, "maxDocumentPages", 4 if outcome == "too long" else 400)
    result = asyncio.run(server.run_ovisocr2_request(server.OCRRequest(), pdf(5)))
    assert len(requests) == (3 if outcome == "too long" else 4)
    if outcome == "joined":
        assert result["markdown"] == "One table" and result["images"].pop("table.png") == "x"
        result["markdown"] = result.pop("originalMarkdown")
    else:
        assert "originalMarkdown" not in result
    check_joined_document(result, 5)
    assert result["enhancement"]["status"] == ("partial" if outcome in ("failed", "too long") else "complete")
    assert bool(result["enhancement"]["warnings"]) is (outcome in ("failed", "too long"))


def test_page_limits_come_from_the_catalog(monkeypatch):
    monkeypatch.setattr(server, "model_catalog", lambda: [
        {"id": "a", "recommendedPdfBatchSize": 5, "capabilities": {"maxPages": 50}},
        {"id": "b", "capabilities": {"maxPages": 40}}, {"id": "c", "capabilities": {}},
    ])
    assert [server.document_page_limit(name) for name in "abcd"] == [5, 40, None, None]
