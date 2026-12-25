import base64
import asyncio
import contextlib
import copy
import io
import json
import logging
import os
import queue
import re
import tempfile
import threading
import time
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anyio
import httpx
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse
from PIL import Image, ImageDraw, ImageFont

from ocr_pages import (
    RequestLog, configure_logging,
    input_file_type, load_image, on_pdf_worker, render_pngs, resolve_file_type, until_disconnected,
)

logger = logging.getLogger("pandocr.unlimited_ocr")
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
configure_logging(LOG_LEVEL)


def parse_bool_env(name: str, default: str = "0") -> bool:
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "on"}


SGLANG_URL = os.getenv("UNLIMITED_OCR_SGLANG_URL", "http://unlimited-ocr-sglang:10000").rstrip("/")
SERVED_MODEL_NAME = os.getenv("UNLIMITED_OCR_SERVED_MODEL_NAME", "Unlimited-OCR-2")
KNOWN_BACKENDS = {"transformers", "sglang"}
SUPPORTED_BACKENDS = {
    item.strip().lower()
    for item in os.getenv("UNLIMITED_OCR_SUPPORTED_BACKENDS", "transformers,sglang").split(",")
    if item.strip().lower() in KNOWN_BACKENDS
} or {"transformers"}


def normalize_backend(value: Any, fallback: str = "transformers") -> str:
    backend = str(value or fallback).strip().lower()
    if backend not in SUPPORTED_BACKENDS:
        fallback_backend = str(fallback or "").strip().lower()
        if fallback_backend in SUPPORTED_BACKENDS:
            return fallback_backend
        supported = ", ".join(sorted(SUPPORTED_BACKENDS))
        raise HTTPException(status_code=400, detail=f"Unsupported Unlimited-OCR-2 backend. Use one of: {supported}.")
    return backend


def read_persisted_backend(default: str) -> str:
    settings_path = os.getenv("PANDOCR_RUNTIME_SETTINGS_FILE", "").strip()
    if not settings_path:
        return default
    try:
        path = Path(settings_path)
        if not path.exists():
            return default
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(data, dict):
            return normalize_backend(data.get("unlimitedOcrBackend"), default)
    except Exception:
        logger.warning("Failed to read runtime settings: %s", settings_path, exc_info=True)
    return default


DEFAULT_BACKEND = read_persisted_backend(normalize_backend(os.getenv("UNLIMITED_OCR_BACKEND", "transformers")))
BACKEND = DEFAULT_BACKEND
MODEL_NAME = os.getenv("UNLIMITED_OCR_MODEL_NAME", "baidu/Unlimited-OCR-2")
DEFAULT_MODEL_REVISIONS = {
    "baidu/Unlimited-OCR-2": "9cf077c4b206e0e2a31879df937b0b0bcba3661c",
}
MODEL_REVISION = os.getenv("UNLIMITED_OCR_MODEL_REVISION", DEFAULT_MODEL_REVISIONS.get(MODEL_NAME, "main"))
REQUEST_TIMEOUT = float(os.getenv("UNLIMITED_OCR_REQUEST_TIMEOUT", "1200"))
PDF_DPI = int(os.getenv("UNLIMITED_OCR_PDF_DPI", "300"))
SGLANG_PDF_DPI = int(os.getenv("UNLIMITED_OCR_SGLANG_PDF_DPI", "96"))
MAX_PAGES_PER_REQUEST = int(os.getenv("UNLIMITED_OCR_MAX_PAGES_PER_REQUEST", "50"))
MAX_RENDER_PIXELS = int(os.getenv("UNLIMITED_OCR_MAX_RENDER_PIXELS", "60000000"))
PDF_MAX_DIMENSION = int(os.getenv("UNLIMITED_OCR_PDF_MAX_DIMENSION", "2048"))
SINGLE_IMAGE_MODE = os.getenv("UNLIMITED_OCR_SINGLE_IMAGE_MODE", "gundam")
MULTI_IMAGE_MODE = os.getenv("UNLIMITED_OCR_MULTI_IMAGE_MODE", "base")
SGLANG_PDF_MAX_DIMENSION = int(os.getenv("UNLIMITED_OCR_SGLANG_PDF_MAX_DIMENSION", "1120"))
SINGLE_PROMPT = os.getenv("UNLIMITED_OCR_SINGLE_PROMPT", "Multi page parsing.")
MULTI_PROMPT = os.getenv("UNLIMITED_OCR_MULTI_PROMPT", "Multi page parsing.")
NO_REPEAT_NGRAM_SIZE = int(os.getenv("UNLIMITED_OCR_NO_REPEAT_NGRAM_SIZE", "35"))
SINGLE_NGRAM_WINDOW = int(os.getenv("UNLIMITED_OCR_SINGLE_NGRAM_WINDOW", "128"))
MULTI_NGRAM_WINDOW = int(os.getenv("UNLIMITED_OCR_MULTI_NGRAM_WINDOW", "1024"))
MAX_TOKENS = int(os.getenv("UNLIMITED_OCR_MAX_TOKENS", "28672"))
STREAM_HEARTBEAT_SECONDS = float(os.getenv("UNLIMITED_OCR_STREAM_HEARTBEAT_SECONDS", "20"))
STREAM_RENDER_MIN_CHAR_DELTA = 24
STREAM_RENDER_MAX_INTERVAL_SECONDS = 0.25
STREAM_GUARD_MIN_CHAR_DELTA = 128
STREAM_RENDER_BOUNDARY_SUFFIXES = (".", "\n", "。", "！", "？", "；", "，", "<|/det|>")
TRANSFORMERS_SINGLE_BASE_SIZE = int(os.getenv("UNLIMITED_OCR_TRANSFORMERS_SINGLE_BASE_SIZE", "1024"))
TRANSFORMERS_SINGLE_IMAGE_SIZE = int(os.getenv("UNLIMITED_OCR_TRANSFORMERS_SINGLE_IMAGE_SIZE", "640"))
TRANSFORMERS_MPS_OOM_RETRY = parse_bool_env("UNLIMITED_OCR_TRANSFORMERS_MPS_OOM_RETRY", "1")
TRANSFORMERS_MPS_OOM_RETRY_IMAGE_SIZE = int(os.getenv("UNLIMITED_OCR_TRANSFORMERS_MPS_OOM_RETRY_IMAGE_SIZE", "640"))
TRANSFORMERS_MPS_OOM_RETRY_MAX_TOKENS = int(
    os.getenv("UNLIMITED_OCR_TRANSFORMERS_MPS_OOM_RETRY_MAX_TOKENS", str(min(MAX_TOKENS, 4096)))
)
SGLANG_MAX_TOKENS = int(os.getenv("UNLIMITED_OCR_SGLANG_MAX_TOKENS", "28672"))
CONTEXT_LENGTH = int(os.getenv("UNLIMITED_OCR_CONTEXT_LENGTH", "32768"))
MAX_PAGE_TOKENS = int(os.getenv("UNLIMITED_OCR_MAX_PAGE_TOKENS", "20000"))
PAGE_TOKEN_ID = 128827
SGLANG_CONTEXT_TOKEN_RESERVE = int(os.getenv("UNLIMITED_OCR_SGLANG_CONTEXT_TOKEN_RESERVE", "128"))
ENABLE_DEGENERATION_GUARD = os.getenv("UNLIMITED_OCR_ENABLE_DEGENERATION_GUARD", "1").strip().lower() not in {
    "0",
    "false",
    "no",
    "off",
}
# A decoder loop never ends, but a form may repeat a line many times. Waiting for
# more repeats costs a second; stopping a good document costs the whole batch.
DEGENERATION_REPEAT_THRESHOLD = int(os.getenv("UNLIMITED_OCR_DEGENERATION_REPEAT_THRESHOLD", "24"))
DEGENERATION_CONSECUTIVE_REPEAT_THRESHOLD = int(
    os.getenv("UNLIMITED_OCR_DEGENERATION_CONSECUTIVE_REPEAT_THRESHOLD", "24")
)
DEGENERATION_REPEAT_MAX_EXTRA_GAP = int(os.getenv("UNLIMITED_OCR_DEGENERATION_REPEAT_MAX_EXTRA_GAP", "3"))
DEGENERATION_WINDOW_CHARS = int(os.getenv("UNLIMITED_OCR_DEGENERATION_WINDOW_CHARS", "4000"))
DEGENERATION_RETRY_NGRAM_SIZE = int(os.getenv("UNLIMITED_OCR_DEGENERATION_RETRY_NGRAM_SIZE", "8"))
DEGENERATION_RETRY_WINDOW = int(os.getenv("UNLIMITED_OCR_DEGENERATION_RETRY_WINDOW", "512"))
ENABLE_NO_REPEAT_PROCESSOR = os.getenv("UNLIMITED_OCR_ENABLE_NO_REPEAT_PROCESSOR", "1").strip().lower() not in {
    "0",
    "false",
    "no",
    "off",
}
DEFAULT_NO_REPEAT_PROCESSOR_STR = (
    os.getenv("UNLIMITED_OCR_NO_REPEAT_PROCESSOR_STR", "").strip()
    or '{"callable": "80049559000000000000008c2a73676c616e672e7372742e73616d706c696e672e637573746f6d5f6c6f6769745f70726f636573736f72948c26446565707365656b4f43524e6f5265706561744e4772616d4c6f67697450726f636573736f729493942e"}'
)
PRELOAD_TRANSFORMERS = DEFAULT_BACKEND == "transformers" and parse_bool_env("UNLIMITED_OCR_PRELOAD", "1")
TRANSFORMERS_DEVICE = os.getenv("UNLIMITED_OCR_TRANSFORMERS_DEVICE", "auto").strip().lower()
TRANSFORMERS_DTYPE = os.getenv("UNLIMITED_OCR_TRANSFORMERS_DTYPE", "auto").strip().lower()
TRANSFORMERS_ATTENTION_IMPLEMENTATION = os.getenv("UNLIMITED_OCR_ATTENTION_IMPLEMENTATION", "").strip()

NO_REPEAT_PROCESSOR_STR: str | None = None
TRANSFORMERS_TOKENIZER = None
TRANSFORMERS_MODEL = None
TRANSFORMERS_MODEL_LOCK = asyncio.Lock()
TRANSFORMERS_LOAD_TASK: asyncio.Task | None = None
TRANSFORMERS_INFERENCE_LOCK = asyncio.Lock()
TRANSFORMERS_MODEL_LOADING = False
TRANSFORMERS_MODEL_ERROR: str | None = None
TRANSFORMERS_MODEL_LOADED_AT: float | None = None
TRANSFORMERS_RUNTIME: dict[str, Any] = {}


def cleanup_torch_accelerator_cache() -> None:
    import gc

    gc.collect()
    try:
        import torch

        if torch.cuda.is_available():
            torch.cuda.empty_cache()
            with contextlib.suppress(Exception):
                torch.cuda.ipc_collect()
        if getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
            with contextlib.suppress(Exception):
                torch.mps.empty_cache()
    except Exception:
        logger.debug("Torch accelerator cache cleanup skipped", exc_info=True)


def transformers_runtime_label() -> str:
    device = TRANSFORMERS_RUNTIME.get("device") or TRANSFORMERS_DEVICE or "auto"
    dtype = TRANSFORMERS_RUNTIME.get("dtype") or TRANSFORMERS_DTYPE or "auto"
    return f"{device}/{dtype}"


def is_accelerator_oom(error: BaseException) -> bool:
    detail = str(error).lower()
    return "out of memory" in detail or "mps backend out of memory" in detail


def transformers_error_detail(error: BaseException) -> str:
    detail = str(error) or error.__class__.__name__
    # Request failures (including malformed images) do not invalidate loaded
    # weights. Only model initialization failures belong in health.modelError.

    if is_accelerator_oom(error):
        cleanup_torch_accelerator_cache()
        if "mps" in detail.lower():
            return (
                "Unlimited-OCR-2 Transformers ran out of Apple Silicon MPS memory. "
                f"Current settings: PDF_DPI={PDF_DPI}, MAX_TOKENS={MAX_TOKENS}. "
                "Retry the batch after lowering UNLIMITED_OCR_PDF_DPI or UNLIMITED_OCR_MAX_TOKENS. "
                f"Original error: {detail}"
            )
        return f"Unlimited-OCR-2 Transformers ran out of accelerator memory. Original error: {detail}"

    return detail

@contextlib.asynccontextmanager
async def lifespan(_: FastAPI):
    preload_task = None
    if PRELOAD_TRANSFORMERS:
        preload_task = asyncio.create_task(preload_transformers_components())
    try:
        yield
    finally:
        if preload_task and not preload_task.done():
            preload_task.cancel()


app = FastAPI(title="Unlimited-OCR-2 Adapter", version="0.1.0", lifespan=lifespan)
app.add_middleware(RequestLog, level=LOG_LEVEL)

# ``\s*(?:(\[...\])\s*)?`` rather than ``\s*(\[...\])?\s*``: with the box
# absent, two adjacent ``\s*`` split the same whitespace run in quadratically
# many ways before failing.  The box cannot contain ``<``, so a scan from one
# ``<|det|>`` never runs past the next tag (that made ``"<|det|>a[" * n``
# quadratic as well).
DET_BLOCK_RE = re.compile(r"<\|det\|>\s*([A-Za-z_][\w-]*)\s*(?:(\[[^\]<]*\])\s*)?<\|/det\|>(?:\s*<LEVEL(\d+)>)?")
_PARTIAL_BLOCK_HEADER_RE = re.compile(r"<BLOCK>\s*[A-Za-z_][\w-]*(?:<LEVEL\d+>)?\s*\[")
WORD_RE = re.compile(r"[A-Za-z][A-Za-z-]+|\d+")
ANCHOR_WORD_RE = re.compile(r"[A-Za-z0-9]+")
COMMON_BIBLIOGRAPHY_GRAMS = {
    "arxiv preprint arxiv",
}
COMMON_LAYOUT_GRAMS = {
    "td td td",
    "td td td td",
    "tr td td",
    "td tr td",
    "th th th",
    "li li li",
    "left left left",
    "right right right",
    "left right left",
}
COMMON_LAYOUT_WORDS = {
    "td", "tr", "th", "li", "left", "right", "text", "rowspan", "colspan",
    # Blanks and leaders of exam papers and tables of contents.
    "quad", "qquad", "hspace", "underline", "cdots", "ldots", "dots", "dotfill", "hfill",
}
_UNLIMITED_LATEX_COMMAND_RUN_RE = re.compile(
    r"(?:\\(?:left|right|middle|text|frac|begin|end)\s*){6,}",
    re.IGNORECASE,
)
SGLANG_CONTEXT_ERROR_RE = re.compile(
    r"maximum context length of\s+(\d+)\s+tokens.*?"
    r"(\d+)\s+tokens from the input messages and\s+(\d+)\s+tokens for the completion",
    re.IGNORECASE | re.DOTALL,
)
SKIP_MARKDOWN_LABELS = {"header", "footer", "number", "page_number", "page_num"}
CAPTION_LABELS = {"image_caption", "figure_caption", "table_caption"}
TITLE_LABELS = {"title", "section_title"}
IMAGE_LABELS = {"image", "figure", "picture", "chart", "img", "seal"}
UNLIMITED_OCR_COORDINATE_SIZE = 1000



def decode_base64_payload(value: str) -> bytes:
    payload = value.split("base64,", 1)[1] if "base64," in value else value
    try:
        return base64.b64decode(payload, validate=True)
    except Exception as err:
        raise HTTPException(status_code=400, detail="Invalid base64 file payload") from err


async def read_input(request: Request) -> tuple[bytes, int, str]:
    content_type = request.headers.get("content-type", "")
    if "multipart/form-data" in content_type:
        async with request.form(max_files=1) as form:
            upload = form.get("file")
            if not upload or not hasattr(upload, "read"):
                raise HTTPException(status_code=400, detail="Missing multipart field: file")
            file_type = input_file_type(form.get("fileType"))
            backend = normalize_backend(form.get("backend") or form.get("unlimitedOcrBackend"), DEFAULT_BACKEND)
            file_bytes = await upload.read()
            return file_bytes, resolve_file_type(file_bytes, file_type), backend

    try:
        payload = await request.json()
    except Exception as err:
        raise HTTPException(status_code=400, detail="Invalid JSON payload") from err

    if not isinstance(payload, dict):
        raise HTTPException(422, "Expected an OCR request object")
    raw_file = payload.get("file") or payload.get("image")
    if not isinstance(raw_file, str) or not raw_file:
        raise HTTPException(status_code=400, detail="Missing JSON field: file")
    file_bytes = decode_base64_payload(raw_file)
    backend = normalize_backend(payload.get("backend") or payload.get("unlimitedOcrBackend"), DEFAULT_BACKEND)
    return file_bytes, resolve_file_type(file_bytes, input_file_type(payload.get("fileType"))), backend


def image_bytes_to_png(file_bytes: bytes) -> bytes:
    output = io.BytesIO()
    with load_image(file_bytes, MAX_RENDER_PIXELS) as page:
        page.save(output, format="PNG")
    return output.getvalue()


def pdf_to_png_pages(file_bytes: bytes, dpi: int) -> list[bytes]:
    return render_pngs(file_bytes, dpi=dpi, max_pages=MAX_PAGES_PER_REQUEST,
                       max_pixels=MAX_RENDER_PIXELS, max_edge=PDF_MAX_DIMENSION,
                       # The model reads every page at this size.
                       min_edge=1024)


@on_pdf_worker
def extract_pdf_page_texts(file_bytes: bytes) -> list[str]:
    import fitz

    try:
        with fitz.open(stream=file_bytes, filetype="pdf") as document:
            return [normalize_anchor_text(page.get_text("text")) for page in document]
    except Exception:
        logger.debug("Failed to extract PDF text anchors", exc_info=True)
        return []


def prepare_image_pages_and_texts(
    file_bytes: bytes,
    file_type: int,
    pdf_dpi: int | None = None,
) -> tuple[list[bytes], list[str]]:
    if file_type == 0:
        pages = pdf_to_png_pages(file_bytes, int(pdf_dpi or PDF_DPI))
        return pages, extract_pdf_page_texts(file_bytes)
    if file_type == 1:
        return [image_bytes_to_png(file_bytes)], []
    raise HTTPException(status_code=400, detail="Unsupported fileType. Use 0 for PDF or 1 for image.")


def encode_image_content(image_bytes: bytes, mime: str = "image/png") -> dict:
    data = base64.b64encode(image_bytes).decode("utf-8")
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}"}}


def resize_sglang_pdf_page(image_bytes: bytes) -> bytes:
    """Bound PDF raster dimensions for SGLang's base layout mode.

    The model's PDF path is unusually sensitive to oversized raster pages:
    dense equation/algorithm pages can fall into a decoder trace even though
    the same page at the model's native layout scale parses correctly.  Keep
    the original page bytes for cropping/results; only the request image is
    resized.
    """
    limit = max(0, int(SGLANG_PDF_MAX_DIMENSION))
    if limit <= 0:
        return image_bytes
    try:
        image = Image.open(io.BytesIO(image_bytes)).convert("RGB")
        width, height = image.size
        longest = max(width, height)
        if longest <= limit:
            return image_bytes
        scale = limit / longest
        resized = image.resize(
            (max(1, round(width * scale)), max(1, round(height * scale))),
            Image.Resampling.LANCZOS,
        )
        output = io.BytesIO()
        resized.save(output, format="PNG", optimize=True)
        return output.getvalue()
    except Exception:
        logger.warning("Failed to resize PDF page for SGLang; using original bytes", exc_info=True)
        return image_bytes


def select_transformers_device(torch_module) -> str:
    requested = TRANSFORMERS_DEVICE
    if requested in {"cuda", "mps", "cpu"}:
        if requested == "cuda" and not torch_module.cuda.is_available():
            raise RuntimeError("UNLIMITED_OCR_TRANSFORMERS_DEVICE=cuda was requested, but CUDA is not available.")
        if requested == "mps" and not torch_module.backends.mps.is_available():
            raise RuntimeError("UNLIMITED_OCR_TRANSFORMERS_DEVICE=mps was requested, but MPS is not available.")
        return requested
    if requested not in {"", "auto"}:
        raise RuntimeError("UNLIMITED_OCR_TRANSFORMERS_DEVICE must be auto, cuda, mps, or cpu.")
    if torch_module.cuda.is_available():
        return "cuda"
    if torch_module.backends.mps.is_available():
        return "mps"
    return "cpu"


def select_transformers_dtype(torch_module, device: str):
    requested = TRANSFORMERS_DTYPE
    dtype_by_name = {
        "float32": torch_module.float32,
        "fp32": torch_module.float32,
        "bfloat16": torch_module.bfloat16,
        "bf16": torch_module.bfloat16,
        "float16": torch_module.float16,
        "fp16": torch_module.float16,
    }
    if requested in dtype_by_name:
        return dtype_by_name[requested]
    if requested not in {"", "auto"}:
        raise RuntimeError("UNLIMITED_OCR_TRANSFORMERS_DTYPE must be auto, float32, bfloat16, or float16.")
    if device != "cuda":
        return torch_module.float32
    if torch_module.cuda.is_bf16_supported(including_emulation=False):
        return torch_module.bfloat16
    return torch_module.float16


class _NativeImageMask:
    """Keep the pinned OCR-2 mask on the device chosen by _uocr_generate.

    The two masked_scatter_ calls append .cuda() to an already placed mask.
    Wrap only that argument, leaving PyTorch and other models untouched.
    """

    def __init__(self, tensor):
        self.tensor = tensor

    def __getitem__(self, index):
        return _NativeImageMask(self.tensor[index])

    def unsqueeze(self, axis):
        return _NativeImageMask(self.tensor.unsqueeze(axis))

    def cuda(self):
        return self.tensor


def configure_ocr2_inputs(model, device: str, dtype) -> None:
    """Align OCR-2's hard-coded BF16 image tensors with its vision weights."""
    if not hasattr(model, "_uocr_generate"):
        return

    def align_prefill(_module, args, kwargs):
        if not kwargs.get("images"):
            return None  # Per-token decoding has no image tensors.
        images = [
            (crops.to(dtype=dtype), pages.to(dtype=dtype), spatial)
            for crops, pages, spatial in kwargs["images"]
        ]
        inputs = {**kwargs, "images": images}
        if device != "cuda" and MODEL_REVISION == DEFAULT_MODEL_REVISIONS["baidu/Unlimited-OCR-2"]:
            inputs["images_seq_mask"] = _NativeImageMask(kwargs["images_seq_mask"])
        return args, inputs

    model.model.register_forward_pre_hook(align_prefill, with_kwargs=True)


def memory_for_whole_files() -> bool:
    """Whether there is room to read the weights without a memory map.

    Docker Desktop reads a mounted file ten times faster in one go. For a
    moment that takes twice the size of a file, about 10 GB in all.
    """
    try:
        available = re.search(r"^MemAvailable:\s+(\d+) kB", Path("/proc/meminfo").read_text(), re.M)
    except OSError:
        return False
    return bool(available) and int(available[1]) >= 14 * 1024 * 1024


def load_ocr2_transformers(dtype):
    import transformers

    logger.info("Loading Unlimited-OCR-2 checkpoint %s at %s", MODEL_NAME, MODEL_REVISION)
    options = {"revision": MODEL_REVISION, "use_safetensors": True}
    if TRANSFORMERS_ATTENTION_IMPLEMENTATION:
        options["attn_implementation"] = TRANSFORMERS_ATTENTION_IMPLEMENTATION
    if (MODEL_REVISION == DEFAULT_MODEL_REVISIONS["baidu/Unlimited-OCR-2"]
            and str(getattr(transformers, "__version__", "")).startswith("5.")):
        return _load_pinned_ocr2_v5(dtype, options)
    tokenizer = transformers.AutoTokenizer.from_pretrained(
        MODEL_NAME, trust_remote_code=True, revision=MODEL_REVISION
    )
    model = transformers.AutoModel.from_pretrained(
        MODEL_NAME, trust_remote_code=True, torch_dtype=dtype, **options
    )
    return tokenizer, model


def _load_pinned_ocr2_v5(dtype, options):
    """Load the pinned Transformers 4 OCR-2 code in the dedicated v5 environment."""
    import torch
    from transformers import AutoTokenizer, initialization
    from transformers.dynamic_module_utils import get_class_from_dynamic_module
    from transformers.modeling_rope_utils import ROPE_INIT_FUNCTIONS
    from transformers.utils import import_utils

    # The upstream module conditionally registers an FX trace helper. Generation
    # never traces the model. Scope the removed symbol to that import only.
    needs_fx = not hasattr(import_utils, "is_torch_fx_available")
    if needs_fx:
        import_utils.is_torch_fx_available = lambda: False
    try:
        remote = get_class_from_dynamic_module(
            "modeling_unlimitedocr.UnlimitedOCRForCausalLM", MODEL_NAME, revision=MODEL_REVISION
        )
    finally:
        if needs_fx:
            del import_utils.is_torch_fx_available

    class Config(remote.config_class):
        # The generated v5 initializer on UnlimitedOCRConfig hides the required
        # DeepseekV2Config initializer. It must set max_position_embeddings first.
        __init__ = remote.config_class.__base__.__init__

    class Model(remote):
        @classmethod
        def get_init_context(cls, *args, **kwargs):
            # Page RoPE evaluates its frequencies during construction. A meta
            # tensor has no data, so initialize the buffers on the CPU.
            contexts = super().get_init_context(*args, **kwargs)
            return [initialization.no_init_weights()] + [
                ctx for ctx in contexts if not isinstance(ctx, torch.device) or ctx.type != "meta"
            ]

        def _move_missing_keys_from_meta_to_device(self, missing_keys, *args, **kwargs):
            # v5 otherwise replaces non-persistent buffers with torch.empty_like.
            # OCR-2 never reconstructs them and will silently output repeated text.
            if missing_keys:
                raise RuntimeError(f"Unlimited-OCR-2 checkpoint has {len(missing_keys)} missing weights")

    config = Config.from_pretrained(MODEL_NAME, revision=MODEL_REVISION)
    tokenizer = AutoTokenizer.from_pretrained(
        MODEL_NAME, config=config, trust_remote_code=True, revision=MODEL_REVISION
    )
    if memory_for_whole_files():
        options = {**options, "disable_mmap": True}
    yarn = ROPE_INIT_FUNCTIONS["yarn"]

    def ocr_yarn(params, *args, **kwargs):
        # Only the pinned model passes a legacy SimpleNamespace instead of a config.
        if isinstance(params, SimpleNamespace) and hasattr(params, "rope_scaling"):
            converted = copy.copy(config)
            for attr in ("head_dim", "hidden_size", "num_attention_heads", "max_position_embeddings"):
                setattr(converted, attr, getattr(params, attr))
            converted.rope_parameters = {**params.rope_scaling, "rope_theta": params.rope_theta}
            params = converted
        return yarn(params, *args, **kwargs)

    # Model initialization is serialized by TRANSFORMERS_MODEL_LOCK.
    ROPE_INIT_FUNCTIONS["yarn"] = ocr_yarn
    try:
        model = Model.from_pretrained(MODEL_NAME, config=config, dtype=dtype, **options)
    finally:
        ROPE_INIT_FUNCTIONS["yarn"] = yarn
    return tokenizer, model


def read_a_first_page(tokenizer, model) -> None:
    """Compile the attention for this graphics card before the service reports ready.

    A service that cannot recognize anything must not look like one that can.
    """
    with Image.new("RGB", (640, 640), "white") as page, io.BytesIO() as png:
        ImageDraw.Draw(page).text((60, 60), "Unlimited-OCR-2\nfirst page", "black", ImageFont.load_default(40))
        page.save(png, "PNG")
        content = png.getvalue()
    began = time.monotonic()
    with contextlib.suppress(DegenerateGenerationError):
        run_transformers_inference_sync(tokenizer, model, [content], 1)
    logger.info("Unlimited-OCR-2 read its first page in %.1f s", time.monotonic() - began)


async def get_transformers_components():
    global TRANSFORMERS_TOKENIZER, TRANSFORMERS_MODEL, TRANSFORMERS_MODEL_LOADING, TRANSFORMERS_MODEL_ERROR
    global TRANSFORMERS_MODEL_LOADED_AT, TRANSFORMERS_RUNTIME
    global TRANSFORMERS_LOAD_TASK
    if TRANSFORMERS_TOKENIZER is not None and TRANSFORMERS_MODEL is not None:
        return TRANSFORMERS_TOKENIZER, TRANSFORMERS_MODEL

    async with TRANSFORMERS_MODEL_LOCK:
        if TRANSFORMERS_TOKENIZER is not None and TRANSFORMERS_MODEL is not None:
            return TRANSFORMERS_TOKENIZER, TRANSFORMERS_MODEL

        def load_model():
            global TRANSFORMERS_RUNTIME
            import torch

            device = select_transformers_device(torch)
            dtype = select_transformers_dtype(torch, device)
            tokenizer, model = load_ocr2_transformers(dtype)
            model = model.eval()
            logger.info("Moving Unlimited-OCR-2 weights to %s (%s)", device, dtype)
            if device == "cuda":
                model = model.cuda()
            elif device != "cpu":
                model = model.to(device)
            configure_ocr2_inputs(model, device, dtype)
            TRANSFORMERS_RUNTIME = {
                "device": device,
                "dtype": str(dtype).replace("torch.", ""),
                "attentionImplementation": TRANSFORMERS_ATTENTION_IMPLEMENTATION or None,
            }
            logger.info("Unlimited-OCR-2 weights are ready on %s", device)
            if device == "cuda":
                read_a_first_page(tokenizer, model)
            return tokenizer, model

        if TRANSFORMERS_LOAD_TASK is None or TRANSFORMERS_LOAD_TASK.done():
            TRANSFORMERS_MODEL_LOADING = True
            TRANSFORMERS_MODEL_ERROR = None

            async def load_and_publish():
                global TRANSFORMERS_TOKENIZER, TRANSFORMERS_MODEL, TRANSFORMERS_MODEL_LOADED_AT
                global TRANSFORMERS_MODEL_LOADING, TRANSFORMERS_MODEL_ERROR
                try:
                    TRANSFORMERS_TOKENIZER, TRANSFORMERS_MODEL = await asyncio.to_thread(load_model)
                    TRANSFORMERS_MODEL_LOADED_AT = time.time()
                    return TRANSFORMERS_TOKENIZER, TRANSFORMERS_MODEL
                except Exception as err:
                    TRANSFORMERS_MODEL_ERROR = str(err)
                    raise
                finally:
                    TRANSFORMERS_MODEL_LOADING = False

            TRANSFORMERS_LOAD_TASK = asyncio.create_task(load_and_publish())
            TRANSFORMERS_LOAD_TASK.add_done_callback(
                lambda task: task.exception() if not task.cancelled() else None
            )
        load_task = TRANSFORMERS_LOAD_TASK
    # Caller cancellation must not abandon a live CPU/GPU weight-copy thread.
    return await asyncio.shield(load_task)


async def preload_transformers_components(force: bool = False) -> None:
    if not force and not PRELOAD_TRANSFORMERS:
        return
    try:
        logger.info("Preloading Unlimited-OCR-2 Transformers backend: %s", MODEL_NAME)
        await get_transformers_components()
        logger.info("Unlimited-OCR-2 Transformers backend is warm")
    except Exception as err:
        logger.exception("Failed to preload Unlimited-OCR-2 Transformers backend")
        if force:
            # The controller must not wait for a model that will never be ready.
            raise HTTPException(503, f"Unlimited-OCR-2 could not be loaded: {transformers_error_detail(err)}") from err


async def unload_transformers_components() -> dict:
    global TRANSFORMERS_TOKENIZER, TRANSFORMERS_MODEL, TRANSFORMERS_MODEL_LOADING, TRANSFORMERS_MODEL_ERROR
    global TRANSFORMERS_MODEL_LOADED_AT
    global TRANSFORMERS_LOAD_TASK
    async with TRANSFORMERS_INFERENCE_LOCK:
        async with TRANSFORMERS_MODEL_LOCK:
            if TRANSFORMERS_LOAD_TASK is not None and not TRANSFORMERS_LOAD_TASK.done():
                try:
                    await asyncio.shield(TRANSFORMERS_LOAD_TASK)
                except Exception:
                    pass
            TRANSFORMERS_LOAD_TASK = None
            was_loaded = TRANSFORMERS_MODEL is not None or TRANSFORMERS_TOKENIZER is not None
            TRANSFORMERS_TOKENIZER = None
            TRANSFORMERS_MODEL = None
            TRANSFORMERS_MODEL_LOADING = False
            TRANSFORMERS_MODEL_ERROR = None
            TRANSFORMERS_MODEL_LOADED_AT = None

            cleanup_torch_accelerator_cache()
    return {"released": was_loaded, "modelLoaded": False}


def write_temp_image_files(image_pages: list[bytes], directory: str) -> list[str]:
    paths: list[str] = []
    for index, image_bytes in enumerate(image_pages):
        path = os.path.join(directory, f"page_{index + 1:04d}.png")
        with open(path, "wb") as file:
            file.write(image_bytes)
        paths.append(path)
    return paths


class DegenerateGenerationError(RuntimeError):
    """The model repeats itself without end."""


class QueueTextWriter:
    """Collect generated text, and stop the generation from the inside.

    The queue receives None when a new attempt starts over.
    """

    def __init__(self, output_queue: queue.Queue[str | None] | None = None, cancelled: threading.Event | None = None):
        self.output_queue = output_queue
        self.cancelled = cancelled
        self.parts: list[str] = []
        self._tail = ""
        self._unchecked = 0
        self._structured = False

    def reset(self) -> None:
        self.parts.clear()
        self._tail, self._unchecked, self._structured = "", 0, False
        if self.output_queue is not None:
            self.output_queue.put(None)

    def _check_repetition(self, text: str) -> None:
        self._tail = (self._tail + text)[-max(512, DEGENERATION_WINDOW_CHARS):]
        self._structured = self._structured or has_layout_marker(self._tail)
        self._unchecked += len(text)
        if self._unchecked >= 512:
            self._unchecked = 0
            reason = detect_degenerate_repetition(self._tail, structured=self._structured)
            if reason:
                raise DegenerateGenerationError(reason)

    def write(self, text: str) -> int:
        if text:
            if self.cancelled is not None and self.cancelled.is_set():
                raise RuntimeError("Unlimited-OCR-2 generation cancelled by the client")
            self.parts.append(text)
            if self.output_queue is not None:
                self.output_queue.put(text)
            self._check_repetition(text)
        return len(text or "")

    def flush(self) -> None:
        return None

    def text(self) -> str:
        return "".join(self.parts)


def is_transformers_stdout_noise(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return True
    return (
        stripped.startswith("INFO:")
        or stripped.startswith("WARNING:")
        or stripped.startswith("The attention mask")
        or stripped.startswith("Setting `pad_token_id`")
        or stripped.startswith("image:")
        or stripped.startswith("other:")
        or stripped.startswith("===============")
        or stripped.startswith("===")
        or stripped.startswith("%|")
    )


def extract_layout_text_from_transformers_stdout(stdout_text: str) -> str:
    stdout_text = normalize_layout_syntax(stdout_text)
    if "<|det|>" not in stdout_text:
        return ""

    text = stdout_text.replace("\r", "\n")
    lines = text.splitlines()
    kept: list[str] = []
    seen_layout = False
    for line in lines:
        stripped = line.strip()
        if "<|det|>" in stripped or "<PAGE>" in stripped:
            seen_layout = True
        if not seen_layout or is_transformers_stdout_noise(stripped):
            continue
        kept.append(stripped)

    cleaned = "\n".join(kept).strip()
    if "<|det|>" not in cleaned:
        return ""
    return cleaned


def should_emit_stream_progress(markdown: str, last_markdown: str, last_emit_size: int) -> bool:
    if markdown == last_markdown:
        return False
    if len(markdown) - last_emit_size >= 24:
        return True
    return markdown.endswith((".", "\n", "\u3002", "\uff01", "\uff1f", "\uff1b", "\uff0c"))


def should_render_stream_snapshot(
    raw_text: str,
    last_render_size: int,
    last_render_at: float,
    now: float | None = None,
) -> bool:
    if not raw_text:
        return False
    if len(raw_text) - last_render_size >= STREAM_RENDER_MIN_CHAR_DELTA:
        return True
    if raw_text.endswith(STREAM_RENDER_BOUNDARY_SUFFIXES):
        return True
    current = time.monotonic() if now is None else now
    return current - last_render_at >= STREAM_RENDER_MAX_INTERVAL_SECONDS


def extract_text_from_transformers_result(result: Any, output_dir: str) -> str:
    if isinstance(result, str) and result.strip():
        return result
    if isinstance(result, tuple) and result and isinstance(result[0], str):
        return result[0]
    if isinstance(result, dict):
        for key in ("markdown", "text", "result", "output"):
            value = result.get(key)
            if isinstance(value, str) and value.strip():
                return value
            if isinstance(value, dict):
                nested = value.get("text") or value.get("markdown")
                if isinstance(nested, str) and nested.strip():
                    return nested

    candidates: list[str] = []
    for root, _, files in os.walk(output_dir):
        for name in files:
            if name.lower().endswith((".md", ".markdown", ".txt", ".json")):
                candidates.append(os.path.join(root, name))
    candidates.sort(key=lambda path: os.path.getmtime(path), reverse=True)
    for path in candidates:
        try:
            content = Path(path).read_text(encoding="utf-8")
            if not content.strip():
                continue
            if path.lower().endswith(".json"):
                data = json.loads(content)
                extracted = extract_text_from_transformers_result(data, output_dir)
                if extracted:
                    return extracted
            return content
        except Exception:
            continue
    return ""


def single_image_transformers_attempts() -> list[dict[str, Any]]:
    crop_mode = SINGLE_IMAGE_MODE == "gundam"
    image_size = TRANSFORMERS_SINGLE_IMAGE_SIZE if crop_mode else max(TRANSFORMERS_SINGLE_IMAGE_SIZE, 640)
    attempts = [
        {
            "label": SINGLE_IMAGE_MODE,
            "crop_mode": crop_mode,
            "base_size": TRANSFORMERS_SINGLE_BASE_SIZE,
            "image_size": image_size,
            "max_tokens": MAX_TOKENS,
        }
    ]

    # A graphics card that is too small needs other settings, not a worse result.
    if TRANSFORMERS_MPS_OOM_RETRY and TRANSFORMERS_RUNTIME.get("device") != "cuda":
        attempts.append(
            {
                "label": "base-mps-oom-retry",
                "crop_mode": False,
                "base_size": TRANSFORMERS_MPS_OOM_RETRY_IMAGE_SIZE,
                "image_size": TRANSFORMERS_MPS_OOM_RETRY_IMAGE_SIZE,
                "max_tokens": max(1, TRANSFORMERS_MPS_OOM_RETRY_MAX_TOKENS),
            }
        )

    deduped: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for attempt in attempts:
        key = (
            attempt["crop_mode"],
            attempt["base_size"],
            attempt["image_size"],
            attempt["max_tokens"],
        )
        if key in seen:
            continue
        seen.add(key)
        deduped.append(attempt)
    return deduped


def run_transformers_inference_sync(
    tokenizer,
    model,
    image_pages: list[bytes],
    file_type: int,
    stdout_writer: QueueTextWriter | None = None,
) -> tuple[str, dict]:
    is_multi_page = len(image_pages) > 1
    try:
        with tempfile.TemporaryDirectory(prefix="unlimited_ocr_") as tmp_dir:
            image_paths = write_temp_image_files(image_pages, tmp_dir)
            output_dir = os.path.join(tmp_dir, "outputs")
            os.makedirs(output_dir, exist_ok=True)
            capture = stdout_writer or QueueTextWriter()
            with contextlib.redirect_stdout(capture):
                if is_multi_page:
                    options = {
                        "prompt": MULTI_PROMPT,
                        "output_path": output_dir,
                        "image_size": 1024,
                        "max_length": CONTEXT_LENGTH,
                        "max_new_tokens": MAX_TOKENS,
                        "max_page_tokens": MAX_PAGE_TOKENS,
                        "no_repeat_ngram_size": NO_REPEAT_NGRAM_SIZE,
                        "ngram_window": MULTI_NGRAM_WINDOW,
                        "save_results": True,
                    }
                    if hasattr(model, "_uocr_generate"):
                        # infer_multi is a legacy wrapper that drops finish_reason,
                        # including context exhaustion before max_new_tokens.
                        if MULTI_PROMPT.count("<image>") == 1:
                            options["prompt"] = MULTI_PROMPT.replace("<image>", "")
                        result = model.infer(
                            tokenizer, image_file=image_paths, crop_mode=False, return_dict=True, **options
                        )
                    else:
                        result = model.infer_multi(tokenizer, image_files=image_paths, **options)
                    images_config = {"image_mode": "base", "backend": "transformers"}
                else:
                    attempts = single_image_transformers_attempts()
                    for attempt_index, attempt in enumerate(attempts):
                        if attempt_index:
                            logger.warning(
                                "Retrying Unlimited-OCR-2 Transformers with %s after accelerator OOM",
                                attempt["label"],
                            )
                            # The failed attempt keeps its tensors until its
                            # exception is gone, that is, outside the except block.
                            cleanup_torch_accelerator_cache()
                            capture.reset()
                        try:
                            result = model.infer(
                                tokenizer,
                                prompt=SINGLE_PROMPT,
                                image_file=image_paths[0],
                                output_path=output_dir,
                                base_size=attempt["base_size"],
                                image_size=attempt["image_size"],
                                crop_mode=attempt["crop_mode"],
                                max_length=CONTEXT_LENGTH,
                                max_new_tokens=attempt["max_tokens"],
                                max_page_tokens=MAX_PAGE_TOKENS,
                                no_repeat_ngram_size=NO_REPEAT_NGRAM_SIZE,
                                ngram_window=SINGLE_NGRAM_WINDOW,
                                return_dict=True,
                                save_results=True,
                            )
                            images_config = {
                                "image_mode": attempt["label"],
                                "backend": "transformers",
                                "base_size": attempt["base_size"],
                                "image_size": attempt["image_size"],
                                "max_tokens": attempt["max_tokens"],
                            }
                            if attempt_index:
                                images_config["warnings"] = [{
                                    "code": "reduced-resolution",
                                    "message": "Memory was too low. This page was read at a lower resolution; please check it.",
                                }]
                            break
                        except Exception as err:
                            if attempt_index >= len(attempts) - 1 or not is_accelerator_oom(err):
                                raise
            if isinstance(result, tuple) and len(result) > 1 and isinstance(result[1], int):
                images_config["output_tokens"] = result[1]
                images_config["finish_reason"] = "length" if result[1] >= MAX_TOKENS else "stop"
            elif isinstance(result, dict):
                if isinstance(result.get("token_ids"), list):
                    images_config["output_tokens"] = len(result["token_ids"])
                for key in ("time", "prefill_time", "finish_reason"):
                    if key in result:
                        images_config[key] = result[key]
                if page_limit_reached(result.get("token_ids")):
                    images_config["finish_reason"] = "length"
            raw_layout_text = extract_layout_text_from_transformers_stdout(capture.text())
            return extract_text_from_transformers_result(result, output_dir) or raw_layout_text, images_config
    finally:
        cleanup_torch_accelerator_cache()


def page_limit_reached(token_ids: Any) -> bool:
    """The model is made to end a page at this limit, which then looks like a normal end."""
    if MAX_PAGE_TOKENS <= 0 or not isinstance(token_ids, list):
        return False
    length = 0
    for token in token_ids:
        length = 0 if token == PAGE_TOKEN_ID else length + 1
        if length >= MAX_PAGE_TOKENS:
            return True
    return False


async def finish_gpu_worker(task: asyncio.Task, *, suppress_errors: bool = False) -> bool:
    """Wait through both AnyIO level cancellation and repeated Task.cancel()."""
    cancelled = False
    with anyio.CancelScope(shield=True):
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                cancelled = True
            except Exception:
                break
        if suppress_errors:
            if not task.cancelled():
                task.exception()
        else:
            task.result()
    return cancelled


async def generate_transformers_markdown(image_pages: list[bytes], file_type: int) -> tuple[str, dict]:
    async with TRANSFORMERS_INFERENCE_LOCK:
        tokenizer, model = await get_transformers_components()
        cancelled = threading.Event()
        writer = QueueTextWriter(cancelled=cancelled)
        worker = asyncio.create_task(asyncio.to_thread(
            run_transformers_inference_sync, tokenizer, model, image_pages, file_type, writer
        ))
        try:
            return await asyncio.shield(worker)
        except asyncio.CancelledError:
            cancelled.set()
            await finish_gpu_worker(worker, suppress_errors=True)
            raise


async def stream_transformers_adapter_events(
    image_pages: list[bytes],
    file_type: int,
    page_texts: list[str] | None = None,
):
    page_count = len(image_pages)
    if TRANSFORMERS_MODEL is None:
        yield {
            "type": "status",
            "message": "Loading Unlimited-OCR-2 Transformers backend...",
        }
    async with TRANSFORMERS_INFERENCE_LOCK:
        tokenizer, model = await get_transformers_components()
        yield {
            "type": "status",
            "message": (
                "Unlimited-OCR-2 Transformers backend is ready on "
                f"{transformers_runtime_label()}. Parsing {page_count} page(s) at {PDF_DPI} DPI "
                f"with max {MAX_TOKENS} tokens."
            ),
        }
        output_queue: queue.Queue[str | None] = queue.Queue()
        image_pages = PageRasters(image_pages)
        cancelled = threading.Event()
        stdout_writer = QueueTextWriter(output_queue, cancelled)
        result_holder: dict[str, Any] = {}

        def run_inference():
            try:
                result_holder["result"] = run_transformers_inference_sync(
                    tokenizer,
                    model,
                    image_pages,
                    file_type,
                    stdout_writer,
                )
            except Exception as err:
                result_holder["error"] = err
            finally:
                output_queue.put("")

        thread = threading.Thread(target=run_inference, daemon=True)
        thread.start()

        try:
            last_markdown = ""
            last_emit_size = 0
            sent_images: dict[str, str] = {}
            stdout_parts: list[str] = []
            inference_started_at = time.monotonic()
            last_status_emit_at = inference_started_at
            next_render_at = 0.0
            pending = False
            while thread.is_alive() or not output_queue.empty():
                while not output_queue.empty():
                    chunk = output_queue.get_nowait()
                    if chunk is None:
                        stdout_parts.clear()
                        last_markdown, last_emit_size = "", 0
                    elif chunk:
                        stdout_parts.append(chunk)
                        pending = True
                if not thread.is_alive() and last_markdown:
                    # The final result follows at once. Older previews would only delay it.
                    break
                now = time.monotonic()
                if not pending or now < next_render_at:
                    if (
                        STREAM_HEARTBEAT_SECONDS > 0
                        and not last_markdown
                        and now - last_status_emit_at >= STREAM_HEARTBEAT_SECONDS
                    ):
                        elapsed = int(now - inference_started_at)
                        yield {
                            "type": "status",
                            "message": (
                                f"Still parsing with Unlimited-OCR-2 on {transformers_runtime_label()} "
                                f"after {elapsed}s. Dense PDF pages can take several minutes on Apple Silicon."
                            ),
                        }
                        last_status_emit_at = now
                    await asyncio.sleep(0.08)
                    continue
                pending = False
                raw_text = extract_layout_text_from_transformers_stdout("".join(stdout_parts))
                if not raw_text:
                    continue
                markdown, images = await asyncio.to_thread(
                    render_streaming_markdown,
                    raw_text,
                    image_pages,
                    page_texts,
                )
                # Spend at most a fifth of the time on previews.
                finished_at = time.monotonic()
                next_render_at = finished_at + max(STREAM_RENDER_MAX_INTERVAL_SECONDS, 4 * (finished_at - now))
                if should_emit_stream_progress(markdown, last_markdown, last_emit_size):
                    fresh_images = unsent_images(images, sent_images)
                    last_markdown = markdown
                    last_emit_size = len(markdown)
                    event = {
                        "type": "progress",
                        "markdown": markdown,
                        "source": await asyncio.to_thread(
                            streaming_source_position,
                            raw_text,
                            len(image_pages),
                            page_texts,
                        ),
                    }
                    if fresh_images:
                        event["images"] = fresh_images
                    yield event

            thread.join(timeout=1)
            if result_holder.get("error"):
                raise result_holder.pop("error")

            result_text, images_config = result_holder.get("result", ("", {"backend": "transformers"}))
            raw_stdout = extract_layout_text_from_transformers_stdout(stdout_writer.text())
            raw_text = result_text or raw_stdout
            result = await asyncio.to_thread(
                build_adapter_response,
                raw_text,
                len(image_pages),
                file_type,
                images_config,
                image_pages,
                page_texts,
            )
            yield {
                "type": "final",
                "result": result,
            }
        finally:
            if thread.is_alive():
                cancelled.set()
                # Keep the inference lock until the custom model exits and
                # restores its attention state; backend unload may then proceed.
                join_task = asyncio.create_task(asyncio.to_thread(thread.join))
                if await finish_gpu_worker(join_task):
                    raise asyncio.CancelledError


def get_no_repeat_processor_str() -> str | None:
    global NO_REPEAT_PROCESSOR_STR
    if not ENABLE_NO_REPEAT_PROCESSOR:
        return None
    if NO_REPEAT_PROCESSOR_STR is not None:
        return NO_REPEAT_PROCESSOR_STR
    try:
        from sglang.srt.sampling.custom_logit_processor import DeepseekOCRNoRepeatNGramLogitProcessor

        NO_REPEAT_PROCESSOR_STR = DeepseekOCRNoRepeatNGramLogitProcessor.to_str()
        return NO_REPEAT_PROCESSOR_STR
    except Exception as err:
        if DEFAULT_NO_REPEAT_PROCESSOR_STR:
            NO_REPEAT_PROCESSOR_STR = DEFAULT_NO_REPEAT_PROCESSOR_STR
            logger.info("Using bundled SGLang no-repeat processor string: %s", err)
            return NO_REPEAT_PROCESSOR_STR
        logger.warning("SGLang no-repeat processor is unavailable: %s", err)
        return None


def build_sglang_payload(image_pages: list[bytes], file_type: int) -> dict:
    is_multi_page = len(image_pages) > 1
    prompt = MULTI_PROMPT if is_multi_page else SINGLE_PROMPT
    # Dense PDF pages (especially algorithms/equations) are more stable in
    # Unlimited-OCR-2's ``base`` layout mode.  ``gundam`` remains the default
    # for standalone images, while every PDF page uses the same deterministic
    # mode even when the WebUI sends one page per request.
    image_mode = MULTI_IMAGE_MODE if is_multi_page or file_type == 0 else SINGLE_IMAGE_MODE
    ngram_window = MULTI_NGRAM_WINDOW if is_multi_page else SINGLE_NGRAM_WINDOW

    request_pages = (
        [resize_sglang_pdf_page(page) for page in image_pages]
        if file_type == 0
        else image_pages
    )
    payload = {
        "model": SERVED_MODEL_NAME,
        "messages": [
            {
                "role": "user",
                "content": [encode_image_content(image_bytes) for image_bytes in request_pages]
                + [{"type": "text", "text": "<PAGE><image>" * len(request_pages) + prompt}],
            }
        ],
        "temperature": 0,
        "skip_special_tokens": False,
        "images_config": {"image_mode": image_mode, "crop_mode": image_mode == "gundam", "backend": "sglang"},
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if SGLANG_MAX_TOKENS > 0:
        payload["max_tokens"] = SGLANG_MAX_TOKENS

    processor = get_no_repeat_processor_str()
    if processor and NO_REPEAT_NGRAM_SIZE > 0 and ngram_window > 0:
        payload["custom_logit_processor"] = processor
        payload["custom_params"] = {
            "ngram_size": NO_REPEAT_NGRAM_SIZE,
            "window_size": ngram_window,
            "page_token_id": PAGE_TOKEN_ID,
            "eos_token_id": 1,
            "max_page_tokens": MAX_PAGE_TOKENS,
        }

    return payload


def adjust_sglang_payload_for_context_error(payload: dict, error_body: str) -> dict | None:
    match = SGLANG_CONTEXT_ERROR_RE.search(str(error_body))
    if not match:
        return None

    context_limit = int(match.group(1))
    input_tokens = int(match.group(2))
    requested_completion_tokens = int(match.group(3))
    current_max_tokens = int(payload.get("max_tokens") or requested_completion_tokens)
    adjusted_max_tokens = context_limit - input_tokens - max(0, SGLANG_CONTEXT_TOKEN_RESERVE)
    if adjusted_max_tokens <= 0 or adjusted_max_tokens >= current_max_tokens:
        return None

    adjusted_payload = dict(payload)
    adjusted_payload["max_tokens"] = adjusted_max_tokens
    adjusted_payload["images_config"] = dict(payload.get("images_config") or {})
    adjusted_payload["images_config"]["backend"] = "sglang"
    adjusted_payload["images_config"]["max_tokens_adjusted_from"] = current_max_tokens
    adjusted_payload["images_config"]["max_tokens_adjusted_to"] = adjusted_max_tokens
    logger.warning(
        "Adjusted SGLang max_tokens from %s to %s for context limit %s with %s input tokens",
        current_max_tokens,
        adjusted_max_tokens,
        context_limit,
        input_tokens,
    )
    return adjusted_payload


def adjust_sglang_payload_for_degeneration(payload: dict, reason: str) -> dict | None:
    """Retry one degenerate generation with a stricter no-repeat window."""
    images_config = dict(payload.get("images_config") or {})
    if images_config.get("degeneration_retry"):
        return None
    if not payload.get("custom_logit_processor"):
        return None

    custom_params = dict(payload.get("custom_params") or {})
    current_ngram_size = int(custom_params.get("ngram_size") or NO_REPEAT_NGRAM_SIZE)
    retry_ngram_size = max(2, min(current_ngram_size - 1, DEGENERATION_RETRY_NGRAM_SIZE))
    if retry_ngram_size >= current_ngram_size:
        return None

    adjusted_payload = dict(payload)
    custom_params["ngram_size"] = retry_ngram_size
    custom_params["window_size"] = max(
        int(custom_params.get("window_size") or 0),
        DEGENERATION_RETRY_WINDOW,
    )
    adjusted_payload["custom_params"] = custom_params
    images_config.update(
        {
            "degeneration_retry": True,
            "degeneration_reason": str(reason),
            "retry_no_repeat_ngram_size": retry_ngram_size,
            "retry_no_repeat_window": custom_params["window_size"],
        }
    )
    adjusted_payload["images_config"] = images_config
    logger.warning(
        "Retrying degenerate SGLang generation near %r with no-repeat ngram=%s window=%s",
        reason,
        retry_ngram_size,
        custom_params["window_size"],
    )
    return adjusted_payload


def read_sglang_event(line: str, metadata: dict) -> str:
    """Return the new text of one stream line and remember how the answer ended."""
    if not line.startswith("data:"):
        return ""
    try:
        event = json.loads(line[len("data:"):].strip())
    except ValueError:
        return ""
    if not isinstance(event, dict):
        return ""
    # The status was already 200 when inference failed.
    if error := event.get("error"):
        message = error.get("message") if isinstance(error, dict) else error
        raise HTTPException(502, f"Unlimited-OCR-2 inference failed: {str(message)[:500]}")
    usage = event.get("usage")
    if isinstance(usage, dict) and isinstance(usage.get("completion_tokens"), int):
        metadata["output_tokens"] = usage["completion_tokens"]
    text = ""
    for choice in event.get("choices") or []:
        if not isinstance(choice, dict):
            continue
        if choice.get("finish_reason"):
            metadata["finish_reason"] = choice["finish_reason"]
        delta = choice.get("delta")
        content = delta.get("content") if isinstance(delta, dict) else None
        text += content if isinstance(content, str) else ""
    return text


def check_sglang_complete(metadata: dict, page_count: int) -> None:
    """Only a deliberate end is a complete document. A broken stream looks the same otherwise."""
    if (page_count == 1 and 0 < MAX_PAGE_TOKENS <= metadata.get("output_tokens", 0)):
        metadata["finish_reason"] = "length"
    check_generation_complete(metadata)
    if metadata.get("finish_reason") != "stop":
        reason = metadata.get("finish_reason") or "the connection was closed"
        raise HTTPException(502, f"Unlimited-OCR-2 stopped before the document was complete ({reason}). Please retry.")


def check_generation_complete(metadata: dict) -> None:
    if metadata.get("finish_reason") == "length":
        raise HTTPException(status_code=502, detail=(
            "Unlimited-OCR-2 reached its output token budget before completing the document. "
            "Reduce the PDF batch size or increase the output budget."
        ))


def should_inspect_stream_guard(size: int, previous_size: int, previous_at: float, now: float) -> bool:
    return size > previous_size and (
        previous_size == 0 or size - previous_size >= STREAM_GUARD_MIN_CHAR_DELTA
        or now - previous_at >= STREAM_RENDER_MAX_INTERVAL_SECONDS
    )


async def collect_streaming_response(
    response: httpx.Response, metadata: dict | None = None, page_count: int = 1,
) -> str:
    metadata = {} if metadata is None else metadata
    chunks: list[str] = []
    size = guard_size = 0
    guard_at = time.monotonic()
    async for line in response.aiter_lines():
        delta = read_sglang_event(line, metadata)
        if delta:
            chunks.append(delta)
            size += len(delta)
            if should_inspect_stream_guard(size, guard_size, guard_at, time.monotonic()):
                _raw_text, reason = await asyncio.to_thread(inspect_sglang_chunks, chunks)
                guard_size, guard_at = size, time.monotonic()
                if reason:
                    raise DegenerateGenerationError(reason)
    check_sglang_complete(metadata, page_count)
    return "".join(chunks)


def inspect_sglang_chunks(chunks: list[str]) -> tuple[str, str | None]:
    raw_text = "".join(chunks)
    return raw_text, detect_degenerate_repetition(raw_text)


async def generate_markdown(image_pages: list[bytes], file_type: int, backend: str | None = None) -> tuple[str, dict]:
    resolved_backend = normalize_backend(backend, DEFAULT_BACKEND)
    if resolved_backend == "transformers":
        return await generate_transformers_markdown(image_pages, file_type)

    payload = await asyncio.to_thread(build_sglang_payload, image_pages, file_type)
    timeout = REQUEST_TIMEOUT if REQUEST_TIMEOUT > 0 else None
    context_adjusted = False
    async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
        # At most one context-size adjustment and one degeneration retry.
        # Keeping three total requests prevents an unbounded retry loop.
        for attempt in range(3):
            async with client.stream(
                "POST",
                f"{SGLANG_URL}/v1/chat/completions",
                json=payload,
                headers={"Content-Type": "application/json"},
            ) as response:
                if response.status_code != 200:
                    body = (await response.aread()).decode("utf-8", errors="replace")
                    adjusted_payload = None if context_adjusted else adjust_sglang_payload_for_context_error(payload, body)
                    if adjusted_payload and attempt < 2:
                        payload = adjusted_payload
                        context_adjusted = True
                        continue
                    raise HTTPException(status_code=response.status_code, detail=f"Unlimited-OCR-2 upstream error: {body}")
                try:
                    text = await collect_streaming_response(
                        response, payload.setdefault("images_config", {}), len(image_pages))
                except DegenerateGenerationError as err:
                    adjusted_payload = adjust_sglang_payload_for_degeneration(payload, str(err))
                    if adjusted_payload and attempt < 2:
                        payload = adjusted_payload
                        continue
                    raise HTTPException(
                        status_code=502,
                        detail=(
                            "Unlimited-OCR-2 generation remained repetitive after the guarded retry "
                            f"near '{err}'. Try the Transformers backend for this document."
                        ),
                    ) from err
                return text, payload.get("images_config", {})
    raise HTTPException(status_code=500, detail="Unlimited-OCR-2 SGLang request failed before streaming.")


def normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def normalize_layout_syntax(text: str) -> str:
    """Normalize the released tokenizer's BLOCK/FORK layout into det spans."""
    text = re.sub(
        r"<BLOCK>\s*([A-Za-z_][\w-]*)\s*(?:<LEVEL(\d+)>\s*)?(\[[^\]\n<]+\])\s*(?:<LEVEL(\d+)>)?\s*(?:<(?:FORK|CHILD)>)?",
        lambda match: f"<|det|>{match.group(1)}{match.group(3)}<|/det|>" +
        (f"<LEVEL{match.group(2) or match.group(4)}>" if match.group(2) or match.group(4) else ""),
        text,
    )
    # A streaming header is not document prose. Wait for its closing bracket
    # instead of leaking coordinates into the preview as tokens arrive.
    # Equivalent to ``re.sub(r"<BLOCK>\s*[A-Za-z_][\w-]*(?:<LEVEL\d+>)?\s*\[[^\]\n]*$", "", text)``
    # without retrying the trailing scan from every header (quadratic): the
    # header must open the final ``]``/newline-free stretch of the text.
    tail_end = len(text) - 1 if text.endswith("\n") else len(text)
    barrier = max(text.rfind("]", 0, tail_end), text.rfind("\n", 0, tail_end))
    for header in _PARTIAL_BLOCK_HEADER_RE.finditer(text):
        if header.end() > barrier:
            text = text[: header.start()] + text[tail_end:]
            break
    return re.sub(r"<(?:BLOCK|FORK|CHILD)>", "", text)


def compact_block_text(text: str) -> str:
    text = normalize_newlines(text)
    text = text.replace("<PAGE>", "\n\n")
    text = re.sub(r"<｜(?:begin▁of▁sentence|end▁of▁sentence)｜>", "", text)
    return text.strip()


_UNLIMITED_BBOX_ARTIFACT_RE = re.compile(
    r"\btext\s*\[(?=[^\]\n]*(?:-?\d+(?:\.\d+)?\s*,\s*){3}-?\d+(?:\.\d+)?\s*\])[^\]\n]*\]",
    re.IGNORECASE,
)
_UNLIMITED_NUMBERED_LINE_RE = re.compile(r"^\s*\d{1,3}\s*:\s*")


def has_layout_marker(text: str) -> bool:
    return "<|det|>" in text or "<BLOCK>" in text


def detect_unlimited_structural_artifacts(text: str, *, structured: bool | None = None) -> str | None:
    """Detect leaked layout/decoder scaffolding in an unstructured stream.

    Unlimited-OCR-2 emits layout blocks. During a bad
    generation it can instead print its internal algorithm trace, including
    line numbers and ``text [x, y, w, h]`` coordinates.  That trace must never
    be presented as document text or allowed to grow the browser DOM forever.
    """
    normalized = normalize_newlines(str(text))
    for header in re.finditer(r"<BLOCK>\s*[A-Za-z_][\w-]*(?:<LEVEL\d+>)?\s*\[([^\]\n<]*)", normalized):
        if len(re.findall(r"-?\d+(?:\.\d+)?", header.group(1))) >= 16:
            return "layout coordinate loop"
    # Once a real det block exists, numbered lines may be legitimate paper
    # content (algorithm pseudocode).  Only apply the fallback-trace detector
    # to the unstructured stream prefix where layout metadata has leaked.
    if has_layout_marker(normalized) if structured is None else structured:
        return None
    bbox_count = len(_UNLIMITED_BBOX_ARTIFACT_RE.findall(normalized))
    numbered_lines = sum(
        1 for line in normalized.splitlines() if _UNLIMITED_NUMBERED_LINE_RE.match(line)
    )
    trace_words = len(re.findall(r"\b(?:end\s+while|end\s+if|output:)\b", normalized, re.IGNORECASE))
    if bbox_count >= 2 and (numbered_lines >= 3 or trace_words >= 2):
        return "layout coordinate trace"
    if numbered_lines >= 6 and trace_words >= 2:
        return "decoder trace"
    return None


def sanitize_unlimited_ocr_fallback(text: str) -> str:
    """Return safe fallback text when det blocks are temporarily unavailable.

    A suspicious trace is hidden rather than rendered.  The stream-level
    degeneration guard will request a bounded retry; this function is the
    final presentation barrier for partial events and persisted responses.
    """
    normalized = normalize_newlines(str(text))
    if detect_unlimited_structural_artifacts(normalized):
        return ""
    return compact_block_text(normalized)


def parse_bbox(raw_bbox: str | None) -> list[float] | None:
    if not raw_bbox:
        return None
    values = re.findall(r"-?\d+(?:\.\d+)?", raw_bbox)
    if len(values) < 4:
        return None
    return [float(value) for value in values[:4]]


def _marked_pages(text: str) -> list[str]:
    """Split once at explicit boundaries and keep the original marker in each fragment."""
    prefix, marker, rest = text.partition("<PAGE>")
    if not marker:
        return []
    pages = [marker + part for part in rest.split(marker)]
    pages[0] = prefix + pages[0]
    return pages


def parse_layout_blocks(markdown: str) -> list[dict]:
    text = normalize_newlines(normalize_layout_syntax(markdown))
    if not DET_BLOCK_RE.search(text):
        return []
    blocks: list[dict] = []
    pages = _marked_pages(text)
    for page_index, source in enumerate(pages or [text]):
        # A new page terminates the previous block even if this page has
        # plain text only. Splitting first avoids rescanning every boundary.
        matches = list(DET_BLOCK_RE.finditer(source))
        page_info = {"explicit_page_index": page_index} if pages else {}
        prefix = compact_block_text(source[:matches[0].start()] if matches else source)
        if prefix:
            blocks.append({"label": "text", "bbox": None, "text": prefix, **page_info})
        for index, match in enumerate(matches):
            end = matches[index + 1].start() if index + 1 < len(matches) else len(source)
            blocks.append({
                "label": match.group(1),
                "bbox": parse_bbox(match.group(2)),
                "text": source[match.end():end],
                **({"heading_level": int(match.group(3))} if match.group(3) else {}),
                **page_info,
            })
    return blocks

def normalize_anchor_text(text: str) -> str:
    words = ANCHOR_WORD_RE.findall(str(text).lower())
    return " ".join(words)


def anchor_page_for_block(block: dict, page_texts: list[str] | None, current_page: int = 0) -> int | None:
    if not page_texts:
        return None
    current_page = max(0, min(int(current_page or 0), len(page_texts) - 1))
    text = normalize_anchor_text(block.get("text") or "")
    words = text.split()
    if len(words) < 4:
        return None

    candidates = []
    for window_size in (18, 12, 8, 5):
        if len(words) < window_size:
            continue
        candidates.append(" ".join(words[:window_size]))
    if not candidates:
        candidates.append(" ".join(words[: min(len(words), 6)]))

    search_order = list(range(current_page, len(page_texts))) + list(range(0, current_page))
    for anchor in candidates:
        if len(anchor) < 16:
            continue
        matches = [page_index for page_index in search_order if anchor in page_texts[page_index]]
        if len(matches) == 1:
            return matches[0]
        if matches:
            forward_matches = [page_index for page_index in matches if page_index >= current_page]
            return forward_matches[0] if forward_matches else matches[0]
    return None


def backfill_visual_blocks(blocks: list[dict]) -> None:
    for index, block in enumerate(blocks):
        label = str(block.get("label") or "").lower().strip()
        if label not in IMAGE_LABELS and label not in {"table", "algorithm"}:
            continue
        if block.get("page_confidence") in {"text", "marker"}:
            continue
        for next_block in blocks[index + 1 : min(len(blocks), index + 4)]:
            next_label = str(next_block.get("label") or "").lower().strip()
            if next_label in CAPTION_LABELS and next_block.get("page_confidence") == "text":
                block["page_index"] = next_block.get("page_index", block.get("page_index", 0))
                block["page_confidence"] = "caption"
                break


def assign_block_pages(blocks: list[dict], page_count: int, page_texts: list[str] | None = None) -> None:
    page_index = 0
    last_y = None
    page_count = max(1, int(page_count or 1))
    for block in blocks:
        bbox = block.get("bbox")
        if "explicit_page_index" in block:
            page_index = max(0, min(int(block["explicit_page_index"]), page_count - 1))
            block["page_index"] = page_index
            block["page_confidence"] = "marker"
            last_y = bbox[1] if bbox else None
            continue
        anchored_page = anchor_page_for_block(block, page_texts, page_index)
        if anchored_page is not None:
            page_index = max(0, min(anchored_page, page_count - 1))
            block["page_index"] = page_index
            block["page_confidence"] = "text"
            if bbox:
                last_y = bbox[1]
            continue

        if bbox:
            y1 = bbox[1]
            if last_y is not None and y1 + 80 < last_y and page_index < page_count - 1:
                page_index += 1
            last_y = y1
        block["page_index"] = page_index
        block["page_confidence"] = "heuristic" if page_count > 1 else "single-page"
    if page_texts:
        backfill_visual_blocks(blocks)


def clamp_float(value: float, minimum: float = 0.0, maximum: float = 1.0) -> float:
    return max(minimum, min(maximum, value))


def has_repeat_position_run(positions: list[int], max_gap: int, min_count: int) -> bool:
    if len(positions) < min_count:
        return False
    run_length = 1
    for previous, current in pairwise(positions):
        if current - previous <= max_gap:
            run_length += 1
            if run_length >= min_count:
                return True
        else:
            run_length = 1
    return False


_LAYOUT_TOKEN_RE = re.compile(r"<\|det\|>[^<]*<\|/det\|>|<level\d+>|<page>", re.IGNORECASE)
_TABLE_RE = re.compile(r"<table\b.*?(?:</table>|\Z)", re.DOTALL)


def repeated_tail(text: str) -> str | None:
    """Find a passage that repeats without any change up to the end of the text.

    This works for every script. Identical neighbours are common in tables, so
    a table counts only when nothing else is left in the inspected text.
    """
    text = re.sub(r"\s+", " ", text)
    for period in range(4, min(400, len(text) // 2) + 1):
        position = len(text) - 1
        while position >= period and text[position] == text[position - period]:
            position -= 1
        repeated = len(text) - 1 - position
        if repeated < max(200, period * (max(2, DEGENERATION_REPEAT_THRESHOLD) - 1)):
            continue
        unit = text[-period:]
        letters = sum(character.isalpha() for character in re.sub(r"<[^>]*>?|[^<]*>", "", unit + unit))
        if letters < 4 or (re.search(r"</?t[dhr]\b", unit + unit) and position >= period):
            continue
        return unit.strip()[:160] or unit
    return None


def detect_degenerate_repetition(text: str, *, structured: bool | None = None) -> str | None:
    """Recognise a decoder loop in the newest part of the output."""
    if not ENABLE_DEGENERATION_GUARD:
        return None

    text = str(text)
    if structured is None:
        structured = has_layout_marker(text)
    source = normalize_newlines(text)[-max(512, DEGENERATION_WINDOW_CHARS) :]
    structural_artifact = detect_unlimited_structural_artifacts(source, structured=structured)
    if structural_artifact:
        return structural_artifact
    # Labels and positions of layout blocks are not part of the document.
    tail = _LAYOUT_TOKEN_RE.sub("\n", normalize_layout_syntax(source)).lower()
    # A valid formula may contain an occasional ``\\left``/``\\right``;
    # dozens of adjacent commands are a decoder loop.  Check this before the
    # det/layout exceptions so malformed structured output cannot bypass the
    # guard (the UI otherwise shows a wall of repeated LaTeX commands).
    if _UNLIMITED_LATEX_COMMAND_RUN_RE.search(tail):
        return "repeated LaTeX command"
    if repeated := repeated_tail(tail):
        return repeated
    # Cells of a table are often equal. The start of a long table is cut off.
    if "</table>" in tail and "<table" not in tail[: tail.index("</table>")]:
        tail = tail[tail.index("</table>") :]
    elif "<table" not in tail and re.search(r"</?t[dhr]\b", tail):
        return None
    words = WORD_RE.findall(_TABLE_RE.sub(" ", tail))
    if len(words) < 48:
        return None

    for gram_size in (3, 4, 5, 6):
        counts: dict[str, int] = {}
        positions_by_gram: dict[str, list[int]] = {}
        dense_repeat_gap = gram_size + max(0, DEGENERATION_REPEAT_MAX_EXTRA_GAP)
        for index in range(0, len(words) - gram_size + 1):
            gram_words = words[index : index + gram_size]
            if sum(len(word) for word in gram_words) < 12:
                continue
            # Tables frequently repeat years, page numbers, or metric values
            # in adjacent cells.  A run made entirely of numeric tokens is
            # valid document structure, not a decoder loop.
            if all(re.fullmatch(r"\d+(?:[.,]\d+)?", word) for word in gram_words):
                continue
            gram = " ".join(gram_words)
            # Tables/algorithms legitimately repeat short layout tokens around
            # numeric cell values (for example ``td 100 td td 100``).  Treat a
            # gram containing multiple layout markers as structural markup,
            # not decoder degeneration; otherwise dense PDF tables are aborted
            # even though the generated document is valid.
            layout_word_count = sum(word in COMMON_LAYOUT_WORDS for word in gram_words)
            if (
                gram in COMMON_LAYOUT_GRAMS
                or all(word in COMMON_LAYOUT_WORDS for word in gram_words)
                or layout_word_count >= 2
            ):
                continue
            counts[gram] = counts.get(gram, 0) + 1
            positions = positions_by_gram.setdefault(gram, [])
            positions.append(index)
            exact_repeat = has_repeat_position_run(
                positions,
                gram_size,
                DEGENERATION_CONSECUTIVE_REPEAT_THRESHOLD,
            )
            dense_repeat = (
                counts[gram] >= DEGENERATION_REPEAT_THRESHOLD
                and has_repeat_position_run(positions, dense_repeat_gap, DEGENERATION_REPEAT_THRESHOLD)
            )
            if gram in COMMON_BIBLIOGRAPHY_GRAMS and not exact_repeat:
                continue
            if exact_repeat or dense_repeat:
                return gram
    return None


def streaming_source_position(markdown: str, page_count: int, page_texts: list[str] | None = None) -> dict:
    blocks = parse_layout_blocks(markdown)
    if not blocks:
        return {"pageIndex": 0, "pageProgress": 0}

    page_count = max(1, page_count)
    assign_block_pages(blocks, page_count, page_texts)
    positioned_blocks = [block for block in blocks if block.get("bbox")]
    if page_count > 1 and page_texts:
        confident_blocks = [
            block for block in positioned_blocks
            if block.get("page_confidence") in {"text", "caption", "single-page"}
        ]
        if confident_blocks:
            positioned_blocks = confident_blocks
    current_block = positioned_blocks[-1] if positioned_blocks else blocks[-1]
    page_index = int(current_block.get("page_index") or 0)
    page_index = max(0, min(page_index, page_count - 1))

    page_progress = 0.0
    bbox = current_block.get("bbox")
    if bbox:
        y_center = (float(bbox[1]) + float(bbox[3])) / 2
        page_progress = clamp_float(y_center / UNLIMITED_OCR_COORDINATE_SIZE)

    position = {
        "pageIndex": page_index,
        "pageNumber": page_index + 1,
        "pageProgress": page_progress,
    }
    if bbox:
        position.update(
            {
                "bbox": [float(value) for value in bbox[:4]],
                "pageWidth": UNLIMITED_OCR_COORDINATE_SIZE,
                "pageHeight": UNLIMITED_OCR_COORDINATE_SIZE,
                "label": str(current_block.get("label") or ""),
                "pageConfidence": str(current_block.get("page_confidence") or ""),
            }
        )
    return position


def scaled_crop_box(bbox: list[float], image: Image.Image) -> tuple[int, int, int, int] | None:
    width, height = image.size
    x1, y1, x2, y2 = bbox
    if x2 <= x1 or y2 <= y1:
        return None

    # The model always reports positions on a 1000 x 1000 grid, whatever the
    # raster size. Small pages must not be mistaken for pixel coordinates.
    x1, x2 = (x * width / UNLIMITED_OCR_COORDINATE_SIZE for x in (x1, x2))
    y1, y2 = (y * height / UNLIMITED_OCR_COORDINATE_SIZE for y in (y1, y2))

    pad_x = max(6, int((x2 - x1) * 0.02))
    pad_y = max(6, int((y2 - y1) * 0.02))
    left = max(0, int(x1) - pad_x)
    top = max(0, int(y1) - pad_y)
    right = min(width, int(x2) + pad_x)
    bottom = min(height, int(y2) + pad_y)
    if right <= left or bottom <= top:
        return None
    return left, top, right, bottom


class PageRasters(list):
    """Pages of a streamed answer. Every preview shows the same crops again."""

    def __init__(self, pages):
        super().__init__(pages)
        self.crops: dict[tuple, str | None] = {}


def _crop_page(page: bytes, bbox: list[float]) -> str | None:
    with Image.open(io.BytesIO(page)) as image:
        box = scaled_crop_box(bbox, image)
        if not box:
            return None
        output = io.BytesIO()
        with image.crop(box) as crop, crop.convert("RGB") as rgb:
            rgb.save(output, format="PNG")
        return base64.b64encode(output.getvalue()).decode("ascii")


def crop_block_image(block: dict, image_pages: list[bytes], image_number: int) -> tuple[str, str] | None:
    bbox = block.get("bbox")
    page_index = int(block.get("page_index") or 0)
    if not bbox or not image_pages or page_index < 0 or page_index >= len(image_pages):
        return None
    try:
        crops = image_pages.crops if isinstance(image_pages, PageRasters) else {}
        key = (page_index, *bbox)
        if key not in crops:
            crops[key] = _crop_page(image_pages[page_index], bbox)
        data = crops[key]
        if data is None:
            return None
        return f"ocr_images/unlimited_p{page_index + 1}_{block.get('label', 'image')}_{image_number}.png", data
    except Exception as err:
        logger.warning("Failed to crop Unlimited-OCR-2 image block: %s", err)
        return None


def format_unlimited_ocr_block(label: str, content: str, *, seen_title: bool,
                               preserve_labels: bool = False, heading_level: int | None = None) -> tuple[str, bool]:
    normalized_label = label.lower().strip()
    for prefix in ("cross_", "append_"):
        if normalized_label.startswith(prefix):
            normalized_label = normalized_label[len(prefix):]
            break
    text = compact_block_text(content)
    if not text or (not preserve_labels and normalized_label in SKIP_MARKDOWN_LABELS):
        return "", seen_title

    if normalized_label in TITLE_LABELS:
        if text.startswith('#'):
            return text, True
        level = "#" * max(1, min(6, heading_level)) if heading_level else ("##" if seen_title else "#")
        return f"{level} {text}", True

    if normalized_label in CAPTION_LABELS:
        return (text if preserve_labels else f"*{text}*"), seen_title

    if normalized_label in {"formula", "display_formula", "equation", "equation_block"}:
        if text.startswith(("$", r"\(", r"\[")):
            return text, seen_title
        return f"$$\n{text}\n$$", seen_title

    if normalized_label in IMAGE_LABELS:
        if preserve_labels:
            return text, seen_title
        return (f"**{normalized_label.replace('_', ' ').title()}:** {text}" if text else ""), seen_title

    return text, seen_title


def _render_layout(
    markdown: str,
    page_count: int,
    image_pages: list[bytes] | None,
    page_texts: list[str] | None,
) -> tuple[str, dict, list[dict]]:
    if "<|det|>" not in markdown and "<BLOCK>" not in markdown:
        # Literal XML tags in plain Markdown must survive preview and storage alike.
        return sanitize_unlimited_ocr_fallback(markdown), {}, []
    layout = parse_layout_blocks(markdown)
    if not layout:
        return sanitize_unlimited_ocr_fallback(normalize_layout_syntax(markdown)), {}, []

    assign_block_pages(layout, page_count, page_texts)
    images: dict[str, str] = {}
    seen_title = False
    for block in layout:
        parts = []
        label = str(block.get("label") or "")
        normalized_label = label.lower().strip()
        visual_label = re.sub(r"^(?:cross_|append_)", "", normalized_label)
        if image_pages and visual_label in IMAGE_LABELS:
            cropped = crop_block_image(block, image_pages, len(images) + 1)
            if cropped:
                path, images_data = cropped
                images[path] = images_data
                block["image_path"] = path
                parts.append(f"![{normalized_label.replace('_', ' ')}]({path})")
        content, seen_title = format_unlimited_ocr_block(
            label, str(block.get("text") or ""), seen_title=seen_title,
            preserve_labels=True, heading_level=block.get("heading_level"),
        )
        if content:
            parts.append(content)
        block["markdown"] = compact_block_text(re.sub(r"<\|/?det\|>", "", "\n\n".join(parts)))

    rendered = "\n\n".join(block["markdown"] for block in layout if block["markdown"])
    return rendered, images, layout


def render_unlimited_ocr_document(
    markdown: str,
    image_pages: list[bytes] | None = None,
    page_texts: list[str] | None = None,
) -> tuple[str, dict]:
    text, images, _ = _render_layout(markdown, len(image_pages or []) or 1, image_pages, page_texts)
    return text, images


def build_layout_parsing_results(
    raw_text: str,
    rendered_text: str,
    images: dict,
    image_count: int,
    file_type: int,
    images_config: dict,
    page_texts: list[str] | None = None,
    *,
    layout: list[dict] | None = None,
) -> list[dict]:
    page_count = max(1, int(image_count or 1))
    sources = _marked_pages(raw_text) if page_count > 1 else []
    pages = []
    for index in range(page_count):
        metadata = {"fileType": file_type, "imagesConfig": images_config}
        # Without reliable separators retain the original once, on page one.
        if raw_text != rendered_text:
            if sources and index < len(sources):
                metadata["rawMarkdown"] = sources[index]
            elif index == 0:
                metadata["rawMarkdown"] = raw_text
        pages.append({
            "model": SERVED_MODEL_NAME,
            "parser": "unlimited-ocr",
            "page_count": page_count,
            "page_index": index + 1,
            "width": UNLIMITED_OCR_COORDINATE_SIZE,
            "height": UNLIMITED_OCR_COORDINATE_SIZE,
            "markdown": {"text": "", "images": {}},
            "metadata": metadata,
            "parsing_res_list": [],
            **({"warnings": images_config["warnings"]} if images_config.get("warnings") else {}),
        })

    if layout is None:
        _, _, layout = _render_layout(raw_text, page_count, None, page_texts)
    if not layout:
        if sources:
            for index, source in enumerate(sources[:page_count]):
                pages[index]["markdown"]["text"] = normalize_markdown(source)
        else:
            pages[0]["markdown"] = {"text": rendered_text, "images": images}
        return pages

    parts = [[] for _ in pages]
    for order, block in enumerate(layout):
        index = max(0, min(int(block.get("page_index") or 0), page_count - 1))
        page = pages[index]
        if block["markdown"]:
            parts[index].append(block["markdown"])
        if path := block.get("image_path"):
            page["markdown"]["images"][path] = images[path]
        parsing_block = {
            "block_label": block["label"],
            "block_order": order,
            "block_content": compact_block_text(block["text"]),
        }
        if block.get("heading_level") is not None:
            parsing_block["heading_level"] = block["heading_level"]
        if block.get("bbox"):
            parsing_block["block_bbox"] = [float(value) for value in block["bbox"][:4]]
        page["parsing_res_list"].append(parsing_block)

    for page, lines in zip(pages, parts, strict=True):
        page["markdown"]["text"] = "\n\n".join(lines)
    if page_count == 1:
        pages[0]["markdown"] = {"text": rendered_text, "images": images}
    return pages

def normalize_markdown(markdown: str) -> str:
    return render_unlimited_ocr_document(str(markdown))[0]


def render_streaming_markdown(
    markdown: str,
    image_pages: list[bytes] | None = None,
    page_texts: list[str] | None = None,
) -> tuple[str, dict]:
    return render_unlimited_ocr_document(str(markdown), image_pages, page_texts)


def unsent_images(images: dict[str, str], sent_images: dict[str, str]) -> dict[str, str]:
    fresh = {path: data for path, data in images.items() if sent_images.get(path) != data}
    sent_images.update(fresh)
    return fresh


def build_adapter_response(
    markdown: str,
    image_count: int,
    file_type: int,
    images_config: dict,
    image_pages: list[bytes] | None = None,
    page_texts: list[str] | None = None,
) -> dict:
    check_generation_complete(images_config)
    raw_text = normalize_newlines(str(markdown))
    page_markers = raw_text.count("<PAGE>")
    if image_count > 1 and page_markers and page_markers != image_count:
        raise HTTPException(status_code=502, detail=(
            f"Unlimited-OCR-2 returned {page_markers} page boundaries for {image_count} input pages. "
            "The incomplete document was not accepted; retry with a smaller PDF batch size."
        ))
    text, images, layout = _render_layout(raw_text, image_count, image_pages, page_texts)
    layout_results = build_layout_parsing_results(
        raw_text, text, images, image_count, file_type, images_config, page_texts, layout=layout,
    )
    return {
        "markdown": text,
        "images": images,
        "layoutParsingResults": layout_results,
    }


async def stream_sglang_payload_events(
    payload: dict,
    image_pages: list[bytes],
    file_type: int,
    page_texts: list[str] | None = None,
):
    timeout = REQUEST_TIMEOUT if REQUEST_TIMEOUT > 0 else None
    images_config = payload.get("images_config") or {}
    context_adjusted = "max_tokens_adjusted_from" in images_config
    image_pages = PageRasters(image_pages)

    # Retrying recursively from inside client.stream() keeps the previous
    # response (and its generation) alive while the next request starts.  Keep
    # all retries in one bounded state machine so every response and client has
    # exited before the next attempt can acquire GPU work.
    for attempt in range(3):
        raw_chunks: list[str] = []
        raw_size = guard_size = 0
        guard_at = time.monotonic()
        last_markdown = ""
        last_emit_size = 0
        last_render_size = 0
        next_render_at = 0.0
        last_render_at = time.monotonic()
        sent_images: dict[str, str] = {}
        retry_payload: dict | None = None
        terminal_error: dict | None = None
        response_completed = False

        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            async with client.stream(
                "POST",
                f"{SGLANG_URL}/v1/chat/completions",
                json=payload,
                headers={"Content-Type": "application/json"},
            ) as response:
                if response.status_code != 200:
                    body = (await response.aread()).decode("utf-8", errors="replace")
                    adjusted_payload = (
                        None
                        if context_adjusted
                        else adjust_sglang_payload_for_context_error(payload, body)
                    )
                    if adjusted_payload and attempt < 2:
                        retry_payload = adjusted_payload
                        context_adjusted = True
                    else:
                        terminal_error = {
                            "type": "error",
                            "detail": f"Unlimited-OCR-2 upstream error: {body}",
                        }
                else:
                    async for line in response.aiter_lines():
                        delta = read_sglang_event(line, payload.setdefault("images_config", {}))
                        if not delta:
                            continue
                        raw_chunks.append(delta)
                        raw_size += len(delta)
                        repetition = None
                        if should_inspect_stream_guard(raw_size, guard_size, guard_at, time.monotonic()):
                            raw_text, repetition = await asyncio.to_thread(inspect_sglang_chunks, raw_chunks)
                            guard_size, guard_at = raw_size, time.monotonic()
                        else:
                            raw_text = "".join(raw_chunks)
                        if repetition:
                            adjusted_payload = adjust_sglang_payload_for_degeneration(payload, repetition)
                            if adjusted_payload and attempt < 2:
                                retry_payload = adjusted_payload
                            else:
                                terminal_error = {
                                    "type": "error",
                                    "detail": (
                                        "Unlimited-OCR-2 generation remained repetitive after the guarded retry "
                                        f"near '{repetition}'. Try a smaller PDF batch size, such as 5 pages, "
                                        "or use the Transformers backend for this document."
                                    ),
                                }
                            break
                        now = time.monotonic()
                        if now < next_render_at or not should_render_stream_snapshot(
                            raw_text,
                            last_render_size,
                            last_render_at,
                            now,
                        ):
                            continue
                        markdown, images = await asyncio.to_thread(
                            render_streaming_markdown,
                            raw_text,
                            image_pages,
                            page_texts,
                        )
                        last_render_size = len(raw_text)
                        last_render_at = time.monotonic()
                        next_render_at = last_render_at + 4 * (last_render_at - now)
                        if should_emit_stream_progress(markdown, last_markdown, last_emit_size):
                            fresh_images = unsent_images(images, sent_images)
                            last_markdown = markdown
                            last_emit_size = len(markdown)
                            event = {
                                "type": "progress",
                                "markdown": markdown,
                                "source": await asyncio.to_thread(
                                    streaming_source_position,
                                    raw_text,
                                    len(image_pages),
                                    page_texts,
                                ),
                            }
                            if fresh_images:
                                event["images"] = fresh_images
                            yield event
                    else:
                        response_completed = True

        # Both nested async contexts are closed before any retry is issued.
        if retry_payload is not None:
            payload = retry_payload
            continue
        if terminal_error is not None:
            yield terminal_error
            return
        if response_completed:
            check_sglang_complete(payload.setdefault("images_config", {}), len(image_pages))
            raw_text = await asyncio.to_thread("".join, raw_chunks)
            result = await asyncio.to_thread(
                build_adapter_response,
                raw_text,
                len(image_pages),
                file_type,
                payload.get("images_config", {}),
                image_pages,
                page_texts,
            )
            yield {
                "type": "final",
                "result": result,
            }
            return

    yield {"type": "error", "detail": "Unlimited-OCR-2 SGLang retry limit was exhausted."}


async def stream_adapter_events(
    image_pages: list[bytes],
    file_type: int,
    backend: str | None = None,
    page_texts: list[str] | None = None,
):
    try:
        if normalize_backend(backend, DEFAULT_BACKEND) == "transformers":
            events = stream_transformers_adapter_events(image_pages, file_type, page_texts)
        else:
            payload = await asyncio.to_thread(build_sglang_payload, image_pages, file_type)
            events = stream_sglang_payload_events(payload, image_pages, file_type, page_texts)
        async with contextlib.aclosing(events):
            async for event in events:
                yield event
    except Exception as err:
        # The status is already 200, so the reason has to be an event.
        yield {"type": "error", "detail": recognition_error(err).detail}


def recognition_error(error: Exception) -> HTTPException:
    """Turn any failure into an answer that says what the user can do."""
    if isinstance(error, HTTPException):
        return error
    if isinstance(error, DegenerateGenerationError):
        return HTTPException(502, (
            f"Unlimited-OCR-2 generation became repetitive near '{error}'. "
            "Try a smaller PDF batch size, such as 5 pages, or another model for this document."
        ))
    logger.error("Unlimited-OCR-2 recognition failed", exc_info=error)
    if isinstance(error, httpx.TimeoutException):
        return HTTPException(504, "Unlimited-OCR-2 inference timed out")
    if isinstance(error, httpx.RequestError):
        return HTTPException(502, "Could not connect to the Unlimited-OCR-2 inference service")
    return HTTPException(500, transformers_error_detail(error))


async def recognize_document(request: Request, file_bytes: bytes, file_type: int, backend: str) -> dict:
    image_pages, page_texts = await asyncio.to_thread(
        prepare_image_pages_and_texts,
        file_bytes,
        file_type,
        SGLANG_PDF_DPI if backend == "sglang" else None,
    )
    if not image_pages:
        raise HTTPException(status_code=400, detail="No images were produced for OCR.")
    try:
        markdown, images_config = await until_disconnected(request, generate_markdown(image_pages, file_type, backend))
        return await asyncio.to_thread(
            build_adapter_response,
            markdown,
            len(image_pages),
            file_type,
            images_config,
            image_pages,
            page_texts,
        )
    except Exception as err:
        raise recognition_error(err) from err


async def ndjson_event_stream(events):
    async for event in events:
        serialized = await asyncio.to_thread(json.dumps, event, ensure_ascii=False)
        yield serialized + "\n"


async def sglang_health_status() -> dict:
    if "sglang" not in SUPPORTED_BACKENDS:
        return {
            "ready": False,
            "disabled": True,
            "url": SGLANG_URL,
        }
    try:
        async with httpx.AsyncClient(timeout=1.5, trust_env=False) as client:
            # The official wheel's /health performs a GPU generation. Frequent
            # WebUI polling must use the non-generating readiness endpoint.
            response = await client.get(f"{SGLANG_URL}/ready")
        return {
            "ready": 200 <= response.status_code < 300,
            "statusCode": response.status_code,
            "url": SGLANG_URL,
        }
    except Exception as err:
        return {
            "ready": False,
            "error": str(err),
            "url": SGLANG_URL,
        }


@app.get("/health")
async def health():
    sglang = await sglang_health_status()
    return {
        "status": "ok",
        "backend": DEFAULT_BACKEND,
        "supportedBackends": sorted(SUPPORTED_BACKENDS),
        "model": MODEL_NAME,
        "runtime": TRANSFORMERS_RUNTIME,
        "modelLoaded": TRANSFORMERS_MODEL is not None,
        "modelLoading": TRANSFORMERS_MODEL_LOADING,
        "modelLoadedAt": TRANSFORMERS_MODEL_LOADED_AT,
        "modelError": TRANSFORMERS_MODEL_ERROR,
        "preloadEnabled": PRELOAD_TRANSFORMERS,
        "transformers": {
            "model": MODEL_NAME,
            "runtime": TRANSFORMERS_RUNTIME,
            "modelLoaded": TRANSFORMERS_MODEL is not None,
            "modelLoading": TRANSFORMERS_MODEL_LOADING,
            "modelLoadedAt": TRANSFORMERS_MODEL_LOADED_AT,
            "modelError": TRANSFORMERS_MODEL_ERROR,
            "preloadEnabled": PRELOAD_TRANSFORMERS,
        },
        "sglang": sglang,
    }


@app.post("/backend/transformers/preload")
async def preload_transformers_backend():
    await preload_transformers_components(force=True)
    return {
        "status": "ok",
        "backend": "transformers",
        "runtime": TRANSFORMERS_RUNTIME,
        "modelLoaded": TRANSFORMERS_MODEL is not None,
        "modelLoading": TRANSFORMERS_MODEL_LOADING,
        "modelLoadedAt": TRANSFORMERS_MODEL_LOADED_AT,
        "modelError": TRANSFORMERS_MODEL_ERROR,
    }


@app.post("/backend/transformers/unload")
async def unload_transformers_backend():
    return await unload_transformers_components()


@app.post("/ocr")
async def ocr(request: Request):
    return await recognize_document(request, *await read_input(request))


@app.post("/ocr/stream")
async def ocr_stream(request: Request):
    file_bytes, file_type, backend = await read_input(request)
    image_pages, page_texts = await asyncio.to_thread(
        prepare_image_pages_and_texts,
        file_bytes,
        file_type,
        SGLANG_PDF_DPI if backend == "sglang" else None,
    )

    if not image_pages:
        raise HTTPException(status_code=400, detail="No images were produced for OCR.")

    return StreamingResponse(
        ndjson_event_stream(stream_adapter_events(image_pages, file_type, backend, page_texts)),
        media_type="application/x-ndjson",
    )


@app.post("/ocr/multipart")
async def ocr_multipart(
    request: Request,
    file: UploadFile = File(...),
    fileType: int | None = Form(None),
    backend: str | None = Form(None),
):
    file_bytes = await file.read()
    resolved_type = resolve_file_type(file_bytes, input_file_type(fileType))
    resolved_backend = normalize_backend(backend, DEFAULT_BACKEND)
    return await recognize_document(request, file_bytes, resolved_type, resolved_backend)
