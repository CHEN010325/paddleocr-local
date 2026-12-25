"""Real small PDF fixtures exercise memory bounds, ownership and page order."""

import base64
import io
import tarfile
from unittest.mock import AsyncMock

import fitz
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image

import hpd_parsing_adapter as hpd
import navidc_ocr_adapter as navi
import ovisocr2_adapter as ovis
import server
import unlimited_ocr_adapter as unlimited
from ovisocr3_tasks import page_hash


def pdf(pages=3, *, locked=False):
    with fitz.open() as doc:
        for index in range(pages):
            page = doc.new_page(width=96, height=72)
            page.insert_text((4, 32), f"Page {index + 1}")
        args = dict(encryption=fitz.PDF_ENCRYPT_AES_256, owner_pw="test", user_pw="test") if locked else {}
        return doc.tobytes(**args)


def payload(content):
    return {"file": base64.b64encode(content).decode(), "fileType": 0}


@pytest.mark.parametrize("module", [ovis, hpd, navi, unlimited])
@pytest.mark.parametrize("content", [b"%PDF-incomplete", pdf(locked=True)], ids=["truncated", "encrypted"])
def test_adapters_reject_unreadable_pdf_as_a_client_error(module, content, monkeypatch):
    if hasattr(module, "get_parser"):
        monkeypatch.setattr(module, "get_parser", AsyncMock(return_value=object()))
    r = TestClient(module.app, raise_server_exceptions=False).post("/ocr", json=payload(content))
    assert r.status_code == 400, r.text


@pytest.mark.parametrize("module", [ovis, hpd, navi])
def test_large_page_is_reduced_before_pixmap_allocation(module, monkeypatch):
    content = pdf(1)
    calls = []
    orig = fitz.Page.get_pixmap

    def record(page, **options):
        calls.append(options)
        return orig(page, **options)

    monkeypatch.setattr(fitz.Page, "get_pixmap", record)
    monkeypatch.setattr(module, "MAX_RENDER_PIXELS", 100, raising=False)
    pages = module.load_pages(content, 0) if module is hpd else module.render_pdf(content)
    page, = pages
    with page:
        # The whole page in its own proportions, never a crop or an error.
        assert 50 < page.width * page.height <= 100
        assert abs(page.width / page.height - 96 / 72) < 0.2
    assert len(calls) == 1


def test_ovis_structured_pdf_releases_each_raster_before_inference_on_the_next_page(monkeypatch):
    previous = []

    def infer(parser, images, prompt):
        if previous:
            with pytest.raises(ValueError):
                previous[-1].getpixel((0, 0))
        previous.append(images[0])
        return '[{"category":"text","bbox":[10,10,300,90],"content":"body"}]'

    monkeypatch.setattr(ovis, "get_parser", AsyncMock(return_value=object()))
    monkeypatch.setattr(ovis, "infer_task", infer)
    monkeypatch.setattr(ovis, "PDF_DPI", 72)
    document = pdf()
    response = TestClient(ovis.app).post("/ocr", json=dict(payload(document), task="document_structured"))
    assert response.status_code == 200, response.text
    pages = response.json()["layoutParsingResults"]
    assert len(previous) == len(pages) == 3
    assert [p["pageIndex"] for p in pages] == [0, 1, 2]
    assert response.json()["markdown"] == "body\n\n---\n\nbody\n\n---\n\nbody"
    with fitz.open(stream=document, filetype="pdf") as doc:
        for page, result in zip(doc, pages, strict=True):
            pix = page.get_pixmap()
            with Image.frombytes("RGB", (pix.width, pix.height), pix.samples) as image:
                assert result["sourceHash"] == page_hash(image)
    with pytest.raises(ValueError):
        previous[-1].getpixel((0, 0))


def test_navi_splits_large_raster_batches_and_preserves_global_page_numbers(monkeypatch):
    groups = []

    class Parser:
        async def parse_batch_async(self, images):
            groups.append(list(images))
            return [[{"type": "image", "bbox": [0, 0, 1, 1]}] for _ in images]

    monkeypatch.setattr(navi, "get_parser", AsyncMock(return_value=Parser()))
    monkeypatch.setattr(navi, "MAX_RENDER_PIXELS", 96 * 72 * 2)
    monkeypatch.setattr(navi, "PDF_DPI", 72)
    result = TestClient(navi.app).post("/ocr", json=payload(pdf()))
    assert result.status_code == 200, result.text
    assert [len(group) for group in groups] == [2, 1]
    assert [p["pageIndex"] for p in result.json()["layoutParsingResults"]] == [0, 1, 2]
    assert len(result.json()["images"]) == 3
    for group in groups:
        for image in group:
            with pytest.raises(ValueError):
                image.getpixel((0, 0))


def test_navi_does_not_silently_zip_away_a_missing_page():
    with Image.new("RGB", (20, 20)) as image, pytest.raises(HTTPException) as error:
        navi.build_response([image, image], [[]])
    assert error.value.status_code == 502


@pytest.mark.parametrize(
    "service",
    ["navidc-ocr-api", "hpd-parsing-api", "ovisocr2-api", "unlimited-ocr-api", "unlimited-ocr-sglang"],
)
def test_dynamic_deploy_includes_every_adapter_pdf_dependency(service):
    data = server.make_docker_build_context(service)
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        assert "ocr_pages.py" in archive.getnames()
        assert "ocr_pages.py" in archive.extractfile("Dockerfile").read().decode()


@pytest.mark.parametrize("module", [hpd, navi, unlimited])
@pytest.mark.parametrize("body", [[], {"file": "eA==", "fileType": "bad"}, {"image": "eA==", "fileType": 3}])
def test_bad_direct_model_request_is_consistently_a_client_error(module, body):
    response = TestClient(module.app, raise_server_exceptions=False).post("/ocr", json=body)
    assert response.status_code in {400, 422}


def test_hpd_rejects_a_truncated_page_before_assembling_the_document():
    import asyncio
    import httpx
    from types import SimpleNamespace

    async def run():
        with Image.new("RGB", (40, 40)) as page:
            response = httpx.Response(
                200, json={"choices": [{"message": {"content": "incomplete"}, "finish_reason": "length"}]}
            )
            client = SimpleNamespace(post=AsyncMock(return_value=response))
            await hpd.parse_page(client, page, asyncio.Semaphore(1))

    with pytest.raises(HTTPException) as exc:
        asyncio.run(run())
    assert exc.value.status_code == 502


def test_navi_label_options_and_invalid_coordinates_do_not_corrupt_results():
    labels = ['["Header","footnote"]', "Footer", "header"]
    original = list(labels)
    assert set(navi.parse_ignore_labels(labels)) == {"header", "footnote", "footer"}
    assert labels == original
    for bad in ([float("inf"), 0, 1, 1], [float("nan"), 1, 2, 3], [[], [], [], []], [0, 1, 2]):
        assert navi.block_bbox({"bbox": bad}, 16, 12) is None
    assert navi.block_bbox({"bbox": [[0.1, 0.2], [0.8, 0.9]]}, 100, 100) == [10, 20, 80, 90]


def test_request_cancellation_does_not_release_or_close_in_flight_inference(monkeypatch):
    import asyncio
    import threading
    import httpx

    started, resume = threading.Event(), threading.Event()
    observed = []

    def infer(_, images, prompt):
        started.set()
        assert resume.wait(4)
        observed.append(images[0].getpixel((0, 0)))
        return "text"

    async def exercise():
        lock = asyncio.Lock()
        monkeypatch.setattr(ovis, "INFERENCE_LOCK", lock)
        monkeypatch.setattr(ovis, "get_parser", AsyncMock(return_value=object()))
        monkeypatch.setattr(ovis, "infer_task", infer)
        buffer = io.BytesIO()
        with Image.new("RGB", (8, 8), "white") as image:
            image.save(buffer, format="PNG")
        data = {"image": base64.b64encode(buffer.getvalue()).decode(), "task": "plain_ocr", "fileType": 1}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=ovis.app), base_url="http://test"
        ) as client:
            task = asyncio.create_task(client.post("/ocr", json=data))
            try:
                assert await asyncio.to_thread(started.wait, 4)
                task.cancel()
                await asyncio.sleep(0.025)
                assert lock.locked()
                # A disconnect followed by application shutdown may cancel
                # the same request twice while its native worker still runs.
                task.cancel()
                await asyncio.sleep(0.025)
                assert lock.locked()
            finally:
                resume.set()
                with pytest.raises(asyncio.CancelledError):
                    await task
            assert not lock.locked()
        assert observed == [(255, 255, 255)]

    asyncio.run(exercise())


def test_unlimited_checks_budget_before_anchors_and_accepts_exact_limit(monkeypatch):
    calls = []
    monkeypatch.setattr(unlimited, "extract_pdf_page_texts", lambda data: calls.append(data) or [])
    content = pdf(2)
    monkeypatch.setattr(unlimited, "MAX_RENDER_PIXELS", 96 * 72 * 2 - 1)
    with pytest.raises(HTTPException) as exc:
        unlimited.prepare_image_pages_and_texts(content, 0, 72)
    assert exc.value.status_code == 413 and not calls
    monkeypatch.setattr(unlimited, "MAX_RENDER_PIXELS", 96 * 72 * 2)
    images, _ = unlimited.prepare_image_pages_and_texts(content, 0, 72)
    assert len(images) == 2 and calls == [content]


def test_unlimited_does_not_send_invalid_or_oversized_image_to_backend(monkeypatch):
    buf = io.BytesIO()
    with Image.new("RGB", (10, 11)) as image:
        image.save(buf, format="PNG")
    monkeypatch.setattr(unlimited, "MAX_RENDER_PIXELS", 109)
    generate = AsyncMock(return_value=("output", {}))
    monkeypatch.setattr(unlimited, "generate_markdown", generate)
    client = TestClient(unlimited.app, raise_server_exceptions=False)
    assert client.post("/ocr", files={"file": ("input.png", b"not an image")}).status_code == 400
    generate.assert_not_awaited()
    assert client.post("/ocr", files={"file": ("input.png", buf.getvalue())}).status_code == 200
    (pages, _, _), _ = generate.await_args
    with Image.open(io.BytesIO(pages[0])) as image:
        assert image.width * image.height <= 109


def test_cached_crosspage_replay_enforces_same_pixel_budget(monkeypatch):
    import ovisocr3_crosspage as crosspage

    monkeypatch.setenv("OVISOCR3_MAX_RENDER_PIXELS", "1")
    records = [dict(pageIndex=0, task="document_structured", rawOutput="[]")]
    pages = crosspage.PDFPages(pdf(1), records, "document_structured", dpi=72, max_pages=1)
    # One pixel cannot be the page that was recognised.
    with pytest.raises(HTTPException, match="source pixels"):
        list(pages)


@pytest.mark.parametrize("start, end", [(-1, 1), (1, 1), (2, 1), (0, 3)])
def test_pdf_slice_rejects_out_of_range_windows_instead_of_clamping(start, end):
    import ocr_pages

    with pytest.raises(HTTPException) as error:
        ocr_pages.pdf_slice(pdf(2), start, end)
    assert error.value.status_code == 400


def test_failing_later_page_frees_earlier_rasters(monkeypatch):
    import ocr_pages

    with fitz.open() as doc:
        doc.new_page(width=72, height=72)
        doc.new_page(width=144, height=144)
        content = doc.tobytes()
    rasters = []
    frombytes = Image.frombytes

    def remember(*args, **kwargs):
        if rasters:
            raise RuntimeError("damaged page")
        image = frombytes(*args, **kwargs)
        rasters.append(image)
        return image

    monkeypatch.setattr(Image, "frombytes", remember)
    with pytest.raises(HTTPException) as error:
        ocr_pages.render_pages(content, dpi=72, max_pages=2, max_pixels=72 * 72)
    assert error.value.status_code == 400
    assert len(rasters) == 1
    with pytest.raises(ValueError):
        rasters[0].getpixel((0, 0))


def test_disconnect_wins_even_if_native_worker_fails_during_cleanup():
    import asyncio
    import threading
    import ocr_pages

    started, finish = threading.Event(), threading.Event()
    errors = []

    def infer():
        started.set()
        assert finish.wait(5)
        raise RuntimeError("native inference failed")

    async def run():
        loop = asyncio.get_running_loop()
        loop.set_exception_handler(lambda _loop, context: errors.append(context))
        task = asyncio.create_task(ocr_pages.run_inference(infer))
        try:
            assert await asyncio.to_thread(started.wait, 5)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
        finally:
            finish.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 5)
        await asyncio.sleep(0)

    asyncio.run(run())
    assert errors == []
