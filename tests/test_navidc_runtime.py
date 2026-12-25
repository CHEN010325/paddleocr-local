"""Exercise NaviOCR's pinned two-step client contracts without a CUDA model."""

import asyncio
import base64
import io
import sys
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import fitz
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image

import navidc_ocr_adapter as adapter


def png():
    stream = io.BytesIO()
    with Image.new("L", (120, 80), "white") as page:
        page.save(stream, format="PNG")
    return stream.getvalue()


def document():
    with fitz.open() as doc:
        for _ in range(2):
            doc.new_page(width=36, height=72)
        return doc.tobytes()


@pytest.fixture
def runtime(monkeypatch):
    single = [NS(type="header", content="top"), NS(type="text", bbox=[0.25, 0.5, 0.75, 0.8], content="body")]
    batch = [[{"type": "title", "content": "Heading"}], [{"type": "equation", "content": "$a$"}]]
    client = NS(
        two_step_extract=Mock(return_value=single),
        aio_two_step_extract=AsyncMock(return_value=single),
        batch_two_step_extract=Mock(return_value=batch),
        aio_batch_two_step_extract=AsyncMock(return_value=batch),
        # The published client starts with True and only prints a warning.
        client=NS(allow_truncated_content=True),
    )
    config = NS()
    engine = Mock()
    vllm = NS(from_engine_args=Mock(return_value=engine))
    torch = NS(cuda=NS(is_available=lambda: True), float16="half", float32="single", bfloat16="bf")
    api = NS(
        DEFAULT_PROMPTS={"text": "OCR", "formula": "LaTeX"},
        DEFAULT_SAMPLING_PARAMS={"text": NS(max_new_tokens=256), "formula": NS(max_new_tokens=128)},
        NaviOCRClient=Mock(return_value=client),
    )
    hf = NS(AutoModelForImageTextToText=Mock(), AutoProcessor=Mock())
    for name, module in {
        "NaviOCR": NS(config=config),
        "NaviOCR.config": config,
        "NaviOCR.vlm_utils": NS(),
        "NaviOCR.vlm_utils.NaviOCR_client": api,
        "torch": torch,
        "transformers": hf,
        "vllm.engine.arg_utils": NS(AsyncEngineArgs=NS),
        "vllm.v1.engine.async_llm": NS(AsyncLLM=vllm),
    }.items():
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setattr(adapter, "gpu_limits", lambda: {"gpu_memory_utilization": 0.5, "max_model_len": 32768})
    monkeypatch.setattr(adapter, "pinned_model", lambda name, revision: f"/models/{name}@{revision}")
    monkeypatch.setattr(adapter, "PARSER", None)
    monkeypatch.setattr(adapter, "PARSER_ERROR", None)
    monkeypatch.setattr(adapter, "PARSER_LOCK", asyncio.Lock())
    monkeypatch.setattr(adapter, "INFERENCE_LOCK", asyncio.Lock())
    monkeypatch.setattr(adapter, "BACKEND", "vllm-async-engine")
    monkeypatch.setattr(adapter, "MAX_TOKENS", 2048)
    monkeypatch.setattr(adapter, "DTYPE_NAME", "fp16")
    return NS(client=client, vllm=vllm, engine=engine, api=api, config=config, torch=torch, hf=hf)


@pytest.mark.parametrize("backend", ["vllm-async-engine", "transformers"])
def test_startup_single_and_batch_dispatch_and_shutdown(runtime, monkeypatch, backend):
    monkeypatch.setattr(adapter, "BACKEND", backend)
    monkeypatch.setenv("NAVIDC_OCR_LAYOUT_MODE", "Detection")
    with TestClient(adapter.app) as client:
        assert client.get("/health").json()["backend"] == backend
        assert runtime.client.client.allow_truncated_content is False
        kwargs = runtime.api.NaviOCRClient.call_args.kwargs
        assert kwargs["sampling_params"]["text"].max_new_tokens == 2048
        assert runtime.api.DEFAULT_SAMPLING_PARAMS["text"].max_new_tokens == 256
        assert runtime.config.LAYOUT_MODE == "Detection"
        # The regions of the layout step are named "equation".
        assert kwargs["prompts"] == {"text": "OCR", "formula": "LaTeX", "equation": "LaTeX"}
        assert kwargs["sampling_params"]["equation"].max_new_tokens == 2048
        assert "equation" not in runtime.api.DEFAULT_PROMPTS
        result = client.post(
            "/ocr",
            files={"file": ("x.png", png())},
            data={"fileType": "1", "markdownIgnoreLabels": '["header_image"]'},
        )
        assert result.status_code == 200, result.text
        assert result.json()["markdown"] == "body"
        page = result.json()["layoutParsingResults"][0]
        assert page["parsing_res_list"][1]["block_bbox"] == [30, 40, 90, 64]
        assert page["rawBlocks"][0]["content"] == "top"
        pdf = client.post("/ocr", json={"file": base64.b64encode(document()).decode()})
        assert pdf.json()["markdown"] == "# Heading\n\n---\n\n$a$"
        assert [page["pageIndex"] for page in pdf.json()["layoutParsingResults"]] == [0, 1]
        if backend == "vllm-async-engine":
            engine = runtime.vllm.from_engine_args.call_args.args[0]
            assert engine.max_num_seqs == kwargs["max_concurrency"] == 8
            assert engine.max_model_len == 32768
        if backend == "transformers":
            model = runtime.hf.AutoModelForImageTextToText.from_pretrained
            assert model.call_args.kwargs["torch_dtype"] == "half"
            assert model.call_args.kwargs["revision"] == adapter.MODEL_REVISION
            model.return_value.to.assert_called_once_with("cuda")
            runtime.client.two_step_extract.assert_called_once()
            runtime.client.batch_two_step_extract.assert_called_once()
        else:
            args = runtime.vllm.from_engine_args.call_args.args[0]
            assert args.model == f"/models/{adapter.MODEL_NAME}@{adapter.MODEL_REVISION}" and args.dtype == "float16"
            assert args.limit_mm_per_prompt == {"image": 1, "video": 0}
            assert kwargs["vllm_async_llm"] is runtime.engine
            runtime.client.aio_two_step_extract.assert_awaited_once()
            runtime.client.aio_batch_two_step_extract.assert_awaited_once()
    assert adapter.PARSER is None
    if backend == "vllm-async-engine":
        runtime.engine.shutdown.assert_called_once_with()
    assert client.get("/health").status_code == 503


def test_incomplete_startup_releases_engine_and_keeps_health_unready(runtime):
    runtime.api.NaviOCRClient.side_effect = RuntimeError("initialization failed")
    with pytest.raises(RuntimeError, match="initialization"):
        asyncio.run(adapter.get_parser())
    runtime.engine.shutdown.assert_called_once()
    assert adapter.PARSER_ERROR == "initialization failed"
    assert TestClient(adapter.app).get("/health").status_code == 503
    runtime.api.NaviOCRClient.side_effect = None

    async def retry_concurrently():
        first, second = await asyncio.gather(adapter.get_parser(), adapter.get_parser())
        assert first is second and adapter.PARSER_ERROR is None
        assert await first.parse_batch_async([]) == []
        with Image.new("RGB", (8, 8)) as image:
            assert first.parse(image)[1]["content"] == "body"

    asyncio.run(retry_concurrently())
    assert runtime.api.NaviOCRClient.call_count == 2


def test_configuration_validation_and_legacy_transformers(runtime, monkeypatch):
    monkeypatch.setattr(adapter, "BACKEND", "unknown")
    with pytest.raises(RuntimeError, match="BACKEND"):
        adapter.create_parser()
    monkeypatch.setattr(adapter, "BACKEND", "transformers")
    monkeypatch.setattr(runtime.torch.cuda, "is_available", lambda: False)
    with pytest.raises(RuntimeError, match="CUDA"):
        adapter.create_parser()
    monkeypatch.setattr(runtime.torch.cuda, "is_available", lambda: True)
    runtime.hf.AutoModelForVision2Seq = runtime.hf.AutoModelForImageTextToText
    del runtime.hf.AutoModelForImageTextToText
    for value, expected in [("float", "single"), ("bfloat16", "bf"), ("auto", "auto")]:
        monkeypatch.setattr(adapter, "DTYPE_NAME", value)
        adapter.create_parser()
        assert runtime.hf.AutoModelForVision2Seq.from_pretrained.call_args.kwargs["torch_dtype"] == expected
    monkeypatch.setattr(adapter, "DTYPE_NAME", "typo")
    with pytest.raises(RuntimeError, match="DTYPE"):
        adapter.create_parser()


def test_input_errors_and_empty_results(runtime, monkeypatch):
    client = TestClient(adapter.app)
    for body in [
        dict(content=b"{"),
        dict(json={"image": "%%%"}),
        dict(json={}),
        dict(json={"file": "eA=="}),
        dict(files={"other": ("x", b"x")}),
    ]:
        assert client.post("/ocr", **body).status_code == 400
    monkeypatch.setattr(adapter, "MAX_IMAGE_EDGE", 60)
    pages, kind = adapter.prepare_images(png(), None)
    assert pages[0].size == (60, 40) and kind == 1
    pages[0].close()
    pages, kind = adapter.prepare_images(document(), None)
    assert len(pages) == 2 and kind == 0
    for page in pages:
        page.close()
    monkeypatch.setattr(adapter, "render_pdf", lambda *args: [])
    with pytest.raises(HTTPException, match="no pages"):
        adapter.prepare_images(document(), None)
    assert client.post("/ocr", files={"file": ("test.pdf", document())}).status_code == 400
    runtime.client.aio_two_step_extract.return_value = []
    result = client.post("/ocr", files={"file": ("test.png", png())})
    assert result.json()["markdown"] == "" and len(result.json()["layoutParsingResults"]) == 1


def test_geometry_and_crops_are_clipped_to_page():
    assert adapter.block_bbox({"bbox": ["?", 0, 1, 1]}, 20, 30) is None
    assert adapter.block_bbox({"bbox": [[-1, 3], [8, 40], [12, 25], [14, 16]]}, 20, 30) == [0, 3, 14, 30]
    with Image.new("RGB", (16, 16), "white") as page:
        text, images, _ = adapter.build_page_response(
            page,
            [
                {"type": "image", "bbox": [0, 0, 0, 0]},
                {"type": "image", "bbox": [0, 0, 1, 1]},
            ],
            2,
        )
        assert len(images) == 1 and "p3_image_1.jpg" in text
    assert adapter.parse_ignore_labels([123, "", "TEXT", "text"]) == ["123", "text"]
