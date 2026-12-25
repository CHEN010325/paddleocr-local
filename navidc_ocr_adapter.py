"""NaviDC-OCR adapter.

The adapter keeps the model-specific two-step layout/extraction pipeline in an
isolated service.  The WebUI only sees the same markdown/images/layout result
shape as the other document parsers.
"""

from __future__ import annotations

import asyncio
import base64
import copy
import io
import json
import logging
import math
import os
import subprocess
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from PIL import Image
from ocr_pages import (
    RequestLog, configure_logging,
    check_engine, input_file_type, load_image, page_count as pdf_page_count, render_pages, resolve_file_type,
    pinned_model, run_inference, stop_if_disconnected,
)


LOG_LEVEL = os.getenv("NAVIDC_OCR_LOG_LEVEL", "INFO")
configure_logging(LOG_LEVEL)
logger = logging.getLogger("navidc-ocr-adapter")

MODEL_NAME = os.getenv("NAVIDC_OCR_MODEL_NAME", "StarDoc-AI/NaviDC-OCR")
MODEL_REVISION = os.getenv(
    "NAVIDC_OCR_MODEL_REVISION",
    "c7179051a52a0a54a549388de89c6aa715cfd0af",
)
MODEL_SOURCE_REVISION = os.getenv(
    "NAVIDC_OCR_SOURCE_REVISION",
    "737e185c7b74288091cd4395ea80c14b1f71422b",
)
DTYPE_NAME = os.getenv("NAVIDC_OCR_DTYPE", "bfloat16").strip().lower()
BACKEND = os.getenv("NAVIDC_OCR_BACKEND", "vllm-async-engine").strip().lower()
MAX_TOKENS = max(128, int(os.getenv("NAVIDC_OCR_MAX_TOKENS", "4096")))
PDF_DPI = max(36, int(os.getenv("NAVIDC_OCR_PDF_DPI", "200")))
MAX_PAGES = max(1, int(os.getenv("NAVIDC_OCR_MAX_PAGES_PER_REQUEST", "50")))
MAX_RENDER_PIXELS = max(1_000_000, int(os.getenv("NAVIDC_OCR_MAX_RENDER_PIXELS", "60000000")))
MAX_IMAGE_EDGE = max(512, int(os.getenv("NAVIDC_OCR_MAX_IMAGE_EDGE", "8000")))
MAX_CONCURRENCY = max(1, int(os.getenv("NAVIDC_OCR_MAX_CONCURRENCY", "8")))
MAX_MODEL_LEN = max(4096, int(os.getenv("NAVIDC_OCR_MAX_MODEL_LEN", "32768")))
GPU_MEMORY_UTILIZATION = os.getenv("NAVIDC_OCR_GPU_MEMORY_UTILIZATION", "").strip() or "auto"
GPU_MEMORY_TARGET_MIB = 10240
# Weights, picture encoder and one request of 32768 tokens. With less, vLLM does not start.
GPU_MEMORY_FULL_MIB = 9728

def gpu_limits() -> dict:
    """What vLLM may use. "auto" takes what the model needs, not 90 percent of any card.

    A GPU without room for the largest pictures gets smaller limits instead of
    a service that never starts.
    """
    command = ["nvidia-smi", "--query-gpu=memory.total,memory.free", "--format=csv,noheader,nounits"]
    if device := os.getenv("PANDOCR_GPU_DEVICE_ID"):
        command.append(f"--id={device}")
    output = subprocess.run(command, capture_output=True, text=True, check=True, timeout=60).stdout
    total, free = (float(value) for value in output.splitlines()[0].split(","))
    if GPU_MEMORY_UTILIZATION != "auto":
        share = min(0.98, max(0.1, float(GPU_MEMORY_UTILIZATION)))
    else:
        # vLLM refuses to start when its share is not free.
        wanted = min(GPU_MEMORY_TARGET_MIB, free - 512, total * 0.9)
        share = max(0.1, math.floor(wanted / total * 1000) / 1000)
    limits = {"gpu_memory_utilization": share, "max_model_len": MAX_MODEL_LEN}
    if share * total < GPU_MEMORY_FULL_MIB:
        # 6.4 megapixels are an A4 page at 250 dpi, more than PDF_DPI asks for.
        limits["max_model_len"] = min(MAX_MODEL_LEN, 16384)
        limits["mm_processor_kwargs"] = {"max_pixels": 8192 * 28 * 28}
    logger.info("GPU limits for %d of %d MiB: %s", share * total, total, limits)
    return limits


PARSER = None
PARSER_ERROR: str | None = None
PARSER_LOCK = asyncio.Lock()
INFERENCE_LOCK = asyncio.Lock()

FORMULA_TYPES = {"equation", "equation_block", "formula"}
VISUAL_TYPES = {"image", "chart", "seal", "char"}
DEFAULT_IGNORE_LABELS: set[str] = set()


def decode_file_payload(value: str) -> bytes:
    encoded = value.split("base64,", 1)[1] if "base64," in value else value
    try:
        return base64.b64decode(encoded, validate=True)
    except Exception as error:
        raise HTTPException(status_code=400, detail="Invalid base64 file payload") from error


def parse_ignore_labels(value: Any) -> list[str]:
    if value is None:
        return []
    values = list(value) if isinstance(value, list) else [value]
    labels: list[str] = []
    for item in values:
        if isinstance(item, str):
            try:
                parsed = json.loads(item)
                if isinstance(parsed, list):
                    values.extend(parsed)
                    continue
            except Exception:
                pass
        label = str(item).strip().lower()
        if label and label not in labels:
            labels.append(label)
    return labels


async def read_input(request: Request) -> tuple[bytes, int | None, list[str]]:
    content_type = request.headers.get("content-type", "")
    if "multipart/form-data" in content_type:
        async with request.form(max_files=1) as form:
            upload = form.get("file")
            if not upload or not hasattr(upload, "read"):
                raise HTTPException(status_code=400, detail="Missing multipart field: file")
            file_type = input_file_type(form.get("fileType"))
            return await upload.read(), file_type, parse_ignore_labels(form.getlist("markdownIgnoreLabels"))
    try:
        payload = await request.json()
    except Exception as error:
        raise HTTPException(status_code=400, detail="Invalid JSON payload") from error
    if not isinstance(payload, dict):
        raise HTTPException(422, "Expected an OCR request object")
    raw_file = payload.get("file") or payload.get("image")
    if not raw_file:
        raise HTTPException(status_code=400, detail="Missing JSON field: file")
    file_type = input_file_type(payload.get("fileType"))
    return decode_file_payload(str(raw_file)), file_type, parse_ignore_labels(payload.get("markdownIgnoreLabels"))


def render_pdf(file_bytes: bytes, start_page=0) -> list[Image.Image]:
    return render_pages(file_bytes, dpi=PDF_DPI, max_pages=MAX_PAGES, max_pixels=MAX_RENDER_PIXELS,
                        start=start_page, max_edge=MAX_IMAGE_EDGE, batch_pixels=MAX_RENDER_PIXELS)


def prepare_images(file_bytes: bytes, file_type: int | None) -> tuple[list[Image.Image], int]:
    resolved_type = resolve_file_type(file_bytes, file_type)
    pages = render_pdf(file_bytes) if resolved_type == 0 else [load_image(file_bytes, MAX_RENDER_PIXELS, MAX_IMAGE_EDGE)]
    if not pages:
        raise HTTPException(status_code=400, detail="Input contains no pages")
    return pages, resolved_type


def _dtype_name():
    aliases = {"fp16": "float16", "half": "float16", "float": "float32",
               "fp32": "float32", "bf16": "bfloat16"}
    dtype = aliases.get(DTYPE_NAME, DTYPE_NAME)
    if dtype not in {"auto", "float16", "float32", "bfloat16"}:
        raise RuntimeError(f"Unsupported NAVIDC_OCR_DTYPE: {DTYPE_NAME}")
    return dtype


class OutputTruncated(RuntimeError):
    """The model reached its output limit before the content was complete."""


def report_truncation(model):
    """Make Transformers report what vLLM reports as ``finish_reason=length``."""
    generate = model.generate

    def checked(*args, **kwargs):
        output = generate(*args, **kwargs)
        limit = kwargs.get("max_new_tokens")
        prompt = kwargs["input_ids"].shape[-1]
        if limit is None:
            prompt, limit = 0, kwargs.get("max_length")
        stops = model.generation_config.eos_token_id
        stops = set(stops if isinstance(stops, (list, tuple)) else [stops])
        if limit is not None and any(
                len(ids) - prompt >= limit and ids[-1] not in stops for ids in output.cpu().tolist()):
            raise OutputTruncated("The output was truncated due to length limit.")
        return output

    model.generate = checked


async def engine_result(work):
    """Await a vLLM call and restart the service when the engine itself has died."""
    try:
        return await work
    except Exception as error:
        check_engine(error)
        raise


class NaviDCOCRParser:
    def __init__(self) -> None:
        logger.info("Loading NaviDC-OCR %s at revision %s", MODEL_NAME, MODEL_REVISION)
        if BACKEND not in {"vllm-async-engine", "transformers"}:
            raise RuntimeError(f"Unsupported NAVIDC_OCR_BACKEND: {BACKEND}")
        self.engine = None
        dtype = _dtype_name()
        from NaviOCR.vlm_utils.NaviOCR_client import (
            DEFAULT_PROMPTS,
            DEFAULT_SAMPLING_PARAMS,
            NaviOCRClient,
        )
        import NaviOCR.config as config

        config.LAYOUT_MODE = os.getenv("NAVIDC_OCR_LAYOUT_MODE", "Detection")
        config.MAX_PIXELS = MAX_RENDER_PIXELS
        sampling_params = copy.deepcopy(DEFAULT_SAMPLING_PARAMS)
        prompts = dict(DEFAULT_PROMPTS)
        for settings in (prompts, sampling_params):
            # The layout step calls a formula "equation". This version of the client
            # looks for that name, does not find it, and asks for plain text instead.
            if "formula" in settings:
                settings.setdefault("equation", settings["formula"])
        for task, params in sampling_params.items():
            # The layout step lists every region of the page. It may use the
            # whole context, because a shorter list would drop regions.
            if task != "layout":
                params.max_new_tokens = MAX_TOKENS
        if BACKEND == "vllm-async-engine":
            # This is the backend used by the official NaviDC-OCR README. It
            # overlaps region extraction requests instead of stepping through
            # them serially with generate() calls in Transformers.
            from vllm.engine.arg_utils import AsyncEngineArgs
            from vllm.v1.engine.async_llm import AsyncLLM
            self.engine = AsyncLLM.from_engine_args(AsyncEngineArgs(
                model=pinned_model(MODEL_NAME, MODEL_REVISION),
                # Every request has one new picture. Room for videos and for
                # pictures seen before would only take memory.
                limit_mm_per_prompt={"image": 1, "video": 0},
                mm_processor_cache_gb=0,
                dtype=dtype,
                trust_remote_code=True,
                # vLLM prepares its graphs for every batch up to this size.
                max_num_seqs=MAX_CONCURRENCY,
                **gpu_limits(),
                # Docker Desktop reads a mounted file ten times faster in one go
                # than through the usual memory map.
                safetensors_load_strategy="eager",
            ))
            try:
                self.client = NaviOCRClient(
                    backend=BACKEND,
                    vllm_async_llm=self.engine,
                    prompts=prompts,
                    sampling_params=sampling_params,
                    max_concurrency=MAX_CONCURRENCY,
                    use_tqdm=False,
                )
            except BaseException:
                self.close()
                raise
        else:
            import torch
            from transformers import AutoProcessor
            if not torch.cuda.is_available():
                raise RuntimeError("NaviDC-OCR requires a CUDA-enabled GPU")
            try:
                from transformers import AutoModelForImageTextToText as model_class
            except ImportError:
                from transformers import AutoModelForVision2Seq as model_class
            processor = AutoProcessor.from_pretrained(
                MODEL_NAME, revision=MODEL_REVISION, trust_remote_code=True, use_fast=True
            )
            model = model_class.from_pretrained(
                MODEL_NAME, revision=MODEL_REVISION, trust_remote_code=True,
                torch_dtype=dtype if dtype == "auto" else getattr(torch, dtype), low_cpu_mem_usage=True,
            ).to("cuda")
            model.eval()
            report_truncation(model)
            self.client = NaviOCRClient(
                backend=BACKEND, model=model, processor=processor,
                prompts=prompts, sampling_params=sampling_params,
                batch_size=1, max_concurrency=1, use_tqdm=False,
            )
        # The client accepts cut-off output by default and only prints a warning.
        self.client.client.allow_truncated_content = False

    def close(self):
        if self.engine is not None:
            engine, self.engine = self.engine, None
            engine.shutdown()

    def parse(self, image: Image.Image) -> list[dict[str, Any]]:
        return [block_to_dict(block) for block in self.client.two_step_extract(image)]

    async def parse_async(self, image: Image.Image) -> list[dict[str, Any]]:
        if BACKEND == "vllm-async-engine":
            blocks = await engine_result(self.client.aio_two_step_extract(image))
        else:
            blocks = await run_inference(self.client.two_step_extract, image)
        return [block_to_dict(block) for block in blocks]

    async def parse_batch_async(self, images: list[Image.Image]) -> list[list[dict[str, Any]]]:
        """Run the official NaviDC-OCR multi-page batch path.

        The WebUI's "pages per batch" setting controls how many PDF pages are
        sent in one request.  Preserve the one-page mode, but when a request
        contains multiple pages use NaviOCRClient's batch API so layout and
        extraction requests can be scheduled across the whole page group.
        """
        if not images:
            return []
        if len(images) == 1:
            return [await self.parse_async(images[0])]
        if BACKEND == "vllm-async-engine":
            blocks_by_page = await engine_result(self.client.aio_batch_two_step_extract(images=images))
        else:
            blocks_by_page = await run_inference(self.client.batch_two_step_extract, images=images)
        return [
            [block_to_dict(block) for block in blocks]
            for blocks in blocks_by_page
        ]


def create_parser() -> NaviDCOCRParser:
    return NaviDCOCRParser()


async def get_parser() -> NaviDCOCRParser:
    global PARSER, PARSER_ERROR
    if PARSER is not None:
        return PARSER
    async with PARSER_LOCK:
        if PARSER is not None:
            return PARSER
        PARSER_ERROR = None
        try:
            PARSER = await asyncio.to_thread(create_parser)
            return PARSER
        except Exception as error:
            PARSER_ERROR = str(error) or error.__class__.__name__
            logger.exception("Failed to load NaviDC-OCR")
            raise


def block_bbox(block: dict[str, Any], width: int, height: int) -> list[int] | None:
    raw = block.get("bbox")
    if not isinstance(raw, (list, tuple)):
        return None
    try:
        values = [float(item) for point in raw for item in (point if isinstance(point, (list, tuple)) else [point])]
    except (TypeError, ValueError):
        return None
    if len(values) not in (4, 8) or not all(math.isfinite(value) for value in values):
        return None
    if len(values) == 8:
        xs, ys = values[0::2], values[1::2]
        values = [min(xs), min(ys), max(xs), max(ys)]
    x1, y1, x2, y2 = values[:4]
    # NaviDC-OCR emits normalized coordinates in [0, 1].
    if max(abs(x1), abs(y1), abs(x2), abs(y2)) <= 1.5:
        x1, x2 = x1 * width, x2 * width
        y1, y2 = y1 * height, y2 * height
    x1, x2 = sorted((round(x1), round(x2)))
    y1, y2 = sorted((round(y1), round(y2)))
    return [max(0, min(width, x1)), max(0, min(height, y1)), max(0, min(width, x2)), max(0, min(height, y2))]


def block_to_dict(block: Any) -> dict[str, Any]:
    if isinstance(block, dict):
        return block
    return {
        "type": getattr(block, "type", "unknown"),
        "bbox": getattr(block, "bbox", None),
        "content": getattr(block, "content", "") or "",
        "angle": getattr(block, "angle", None),
    }


def crop_region(image: Image.Image, bbox: list[int]) -> str | None:
    x1, y1, x2, y2 = bbox
    if x2 <= x1 or y2 <= y1:
        return None
    output = io.BytesIO()
    image.crop((x1, y1, x2, y2)).save(output, format="JPEG", quality=92)
    return base64.b64encode(output.getvalue()).decode("ascii")


def format_content(block_type: str, content: str) -> str:
    content = content.strip()
    if not content:
        return ""
    if block_type == "title" and not content.startswith("#"):
        return f"# {content}"
    if block_type in FORMULA_TYPES:
        if content.startswith(("$", r"\(", r"\[")):
            return content
        return f"$$\n{content}\n$$"
    if block_type == "code" and not content.startswith("```"):
        return f"```\n{content}\n```"
    return content


def build_page_response(
    image: Image.Image,
    blocks: list[dict[str, Any]],
    page_index: int,
    ignore_labels: set[str] | None = None,
) -> tuple[str, dict[str, str], dict[str, Any]]:
    width, height = image.size
    page_images: dict[str, str] = {}
    markdown_parts: list[str] = []
    render_blocks: list[dict[str, Any]] = []
    visual_index = 0
    ignore_labels = ignore_labels or set()
    for block in blocks:
        block_type = str(block.get("type") or "unknown").lower()
        bbox = block_bbox(block, width, height)
        content = str(block.get("content") or "").strip()
        block_content = format_content(block_type, content)
        if block_type in VISUAL_TYPES and bbox:
            encoded = crop_region(image, bbox)
            if encoded:
                visual_index += 1
                path = f"ocr_images/navidc_p{page_index + 1}_{block_type}_{visual_index}.jpg"
                page_images[path] = encoded
                if block_content:
                    block_content = f"![{block_type}]({path})\n\n{block_content}"
                else:
                    block_content = f"![{block_type}]({path})"
        if block_content and block_type not in ignore_labels:
            markdown_parts.append(block_content)
        render_blocks.append({
            "block_label": block_type,
            "block_content": block_content,
            "block_bbox": bbox,
        })
    markdown = "\n\n".join(markdown_parts).strip()
    result = {
        "parser": "navidc-ocr",
        "pageIndex": page_index,
        "width": width,
        "height": height,
        "markdown": {"text": markdown, "images": page_images},
        "parsing_res_list": render_blocks,
        "rawBlocks": copy.deepcopy(blocks),
    }
    return markdown, page_images, result


def build_response(
    pages: list[Image.Image],
    parsed: list[list[dict[str, Any]]],
    ignore_labels: set[str] | None = None,
    *,
    page_offset: int = 0,
) -> dict[str, Any]:
    if len(pages) != len(parsed):
        raise HTTPException(502, "NaviDC-OCR returned the wrong page count")
    markdown_pages: list[str] = []
    all_images: dict[str, str] = {}
    results: list[dict[str, Any]] = []
    for page_index, (image, blocks) in enumerate(zip(pages, parsed, strict=True), start=page_offset):
        markdown, images, result = build_page_response(image, blocks, page_index, ignore_labels)
        if markdown:
            markdown_pages.append(markdown)
        all_images.update(images)
        results.append(result)
    return {
        "markdown": "\n\n---\n\n".join(markdown_pages),
        "images": all_images,
        "layoutParsingResults": results,
        "model": MODEL_NAME,
        "modelRevision": MODEL_REVISION,
        "fileType": 0,
    }


@asynccontextmanager
async def lifespan(_: FastAPI):
    global PARSER
    parser = await get_parser()
    try:
        yield
    finally:
        PARSER = None
        parser.close()


app = FastAPI(title="NaviDC-OCR Adapter", version="0.1.0", lifespan=lifespan)
app.add_middleware(RequestLog, level=LOG_LEVEL)


@app.get("/health")
async def health() -> dict[str, Any]:
    if PARSER is None:
        raise HTTPException(status_code=503, detail=PARSER_ERROR or "NaviDC-OCR is loading")
    return {
        "status": "ok",
        "model": MODEL_NAME,
        "modelRevision": MODEL_REVISION,
        "sourceRevision": MODEL_SOURCE_REVISION,
        "backend": BACKEND,
        "modelLoaded": True,
    }


@app.post("/ocr")
async def ocr(request: Request) -> dict[str, Any]:
    file_bytes, file_type, requested_ignore_labels = await read_input(request)
    aliases = {
        "number": "page_number",
        "header_image": "header",
        "footer_image": "footer",
        "footnote": "page_footnote",
    }
    ignore_labels = {aliases.get(label, label) for label in requested_ignore_labels}
    # Match the WebUI's default parsing settings for direct/API callers too.
    # An explicit non-empty list (including one produced by the UI) overrides
    # these defaults when the user disables a switch.
    if not requested_ignore_labels:
        ignore_labels.update(DEFAULT_IGNORE_LABELS)
    resolved_type = resolve_file_type(file_bytes, file_type)
    total = await asyncio.to_thread(pdf_page_count, file_bytes, MAX_PAGES) if resolved_type == 0 else 1
    response = {"markdown": "", "images": {}, "layoutParsingResults": [], "model": MODEL_NAME,
                "modelRevision": MODEL_REVISION, "fileType": resolved_type}
    parts = []
    offset = 0
    async with INFERENCE_LOCK:
        while offset < total:
            await stop_if_disconnected(request)
            if resolved_type == 0:
                pages = await asyncio.to_thread(render_pdf, file_bytes, offset)
            else:
                pages, _ = await asyncio.to_thread(prepare_images, file_bytes, resolved_type)
            if not pages:
                raise HTTPException(400, "Input contains no pages")
            try:
                parser = await get_parser()
                try:
                    parsed = await parser.parse_batch_async(pages)
                except Exception as error:
                    if "truncated" not in str(error):
                        raise
                    where = f"page {offset + 1}" if len(pages) == 1 else f"pages {offset + 1}-{offset + len(pages)}"
                    raise HTTPException(
                        502, f"NaviDC-OCR reached its output limit on {where}, so content would be missing. "
                             "Increase NAVIDC_OCR_MAX_TOKENS.") from error
                group = build_response(pages, parsed, ignore_labels, page_offset=offset)
            finally:
                for page in pages:
                    page.close()
            if group["markdown"]:
                parts.append(group["markdown"])
            response["images"].update(group["images"])
            response["layoutParsingResults"].extend(group["layoutParsingResults"])
            offset += len(pages)
    response["markdown"] = "\n\n---\n\n".join(parts)
    logger.info("Parsed %d page(s) with NaviDC-OCR", total)
    return response
