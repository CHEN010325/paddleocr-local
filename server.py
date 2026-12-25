import os
import mimetypes
from ovisocr3_config import resolve_model_settings, ovis_env
import asyncio
import base64
import hashlib
import httpx
import threading
import shutil
import errno
import io
import inspect
import ipaddress
import json
import math
import re
import logging
import time
import secrets
import uuid
import contextlib
import tarfile
import tempfile
import ssl
from collections import deque
from functools import lru_cache
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime
from pathlib import Path, PureWindowsPath
from typing import List, Literal, Optional, Union
from urllib.parse import quote, urlsplit
from fastapi import FastAPI, HTTPException, File, UploadFile, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, Response, JSONResponse, StreamingResponse
from fastapi.middleware.cors import CORSMiddleware
from starlette.datastructures import MutableHeaders
from pydantic import BaseModel, Field, PrivateAttr, field_validator, ValidationError
from ocr_engines import document_result, engine_status, in_parts, load_engine_settings, recognize
from ocr_pages import (
    RequestLog, configure_logging, request_id_header,
    image_to_pdf, is_pdf, normalize_input, page_count as pdf_page_count, pdf_pages, pdf_slice, select_pages,
    until_disconnected,
)
from ocr_text_layer import source_rotation
from office_conversion import checked_pdf, convert_upload, find_soffice, office_extension
from upload_io import read_upload_bytes, upload_chunks, write_upload_to_path

logger = logging.getLogger("pandocr")
configure_logging(os.getenv("PANDOCR_LOG_LEVEL", ""))
logging.getLogger("httpx").setLevel(logging.WARNING)


def parse_csv_env(name: str, default: str) -> list[str]:
    value = os.getenv(name, default)
    return [item.strip() for item in value.split(",") if item.strip()]


def parse_bool_env(name: str, default: str = "0") -> bool:
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "on"}


UNLIMITED_OCR_KNOWN_BACKENDS = {"transformers", "sglang"}
UNLIMITED_OCR_SUPPORTED_BACKENDS = {
    item.strip().lower()
    for item in os.getenv("UNLIMITED_OCR_SUPPORTED_BACKENDS", "transformers,sglang").split(",")
    if item.strip().lower() in UNLIMITED_OCR_KNOWN_BACKENDS
} or {"transformers"}


def normalize_unlimited_ocr_backend(value: str | None, fallback: str | None = None) -> str:
    backend = str(value or fallback or "").strip().lower()
    if backend in UNLIMITED_OCR_SUPPORTED_BACKENDS:
        return backend
    fallback_backend = str(fallback or "").strip().lower()
    if fallback_backend in UNLIMITED_OCR_SUPPORTED_BACKENDS:
        return fallback_backend
    supported = ", ".join(sorted(UNLIMITED_OCR_SUPPORTED_BACKENDS))
    raise HTTPException(status_code=400, detail=f"Unsupported Unlimited-OCR-2 backend. Use one of: {supported}.")


def env_number(name: str, default: str, kind=float):
    """A number from the environment. Empty means not set; anything unreadable is reported by name."""
    text = (os.getenv(name) or "").strip() or default
    try:
        value = kind(text)
        if math.isfinite(value):
            return value
    except ValueError:
        pass
    logger.warning("%s=%r is not a number; using %s", name, text, default)
    return kind(default)


def whole_number(name: str, text: str, default: int) -> int:
    try:
        return max(1, int(text))
    except ValueError:
        logger.warning("%s=%r is not a whole number; using %s", name, text, default)
        return default


def parse_positive_int_env(name: str, default: str) -> int:
    return max(1, env_number(name, default, int))


def parse_nonnegative_int_env(name: str, default: str) -> int:
    return max(0, env_number(name, default, int))


def parse_positive_float_env(name: str, default: str) -> float:
    return max(0.001, env_number(name, default))


def parse_nonnegative_float_env(name: str, default: str) -> float:
    return max(0.0, env_number(name, default))


def checkout_commit(root: Path) -> str:
    """Commit of a source checkout, for installations that are not built as an image."""
    try:
        head = (root / ".git" / "HEAD").read_text(encoding="utf-8").strip()
        if not head.startswith("ref: "):
            return head
        reference = root / ".git" / head[5:]
        if reference.is_file():
            return reference.read_text(encoding="utf-8").strip()
        packed = (root / ".git" / "packed-refs").read_text(encoding="utf-8").splitlines()
        return next((line.split()[0] for line in packed if line.endswith(f" {head[5:]}")), "")
    except OSError:
        return ""


@lru_cache(maxsize=1)
def source_digest() -> str:
    """Identifies the code that really runs. Mounted files can be newer than their image."""
    digest = hashlib.sha256()
    for name in ("server.py", "exporters.py", "ocr_pages.py", "static/app.js", "static/i18n.js", "static/index.html", "static/style.css"):
        with contextlib.suppress(OSError):
            digest.update((PROJECT_ROOT / name).read_bytes().replace(b"\r\n", b"\n"))
    return digest.hexdigest()[:12]


PADDLE_SERVICE_URL = os.getenv("PADDLE_SERVICE_URL", "http://localhost:8081/layout-parsing")
VLM_BACKEND = os.getenv("VLM_BACKEND", "vllm")
VLM_IMAGE_TAG_SUFFIX = os.getenv("VLM_IMAGE_TAG_SUFFIX", "paddleocr3.8-nvidia-gpu-vllm0.19.0-offline")
API_IMAGE_TAG_SUFFIX = os.getenv("API_IMAGE_TAG_SUFFIX", "paddleocr3.8-nvidia-gpu-offline")
VLM_IMAGE_DIGEST = os.getenv("VLM_IMAGE_DIGEST", "").strip()
API_IMAGE_DIGEST = os.getenv("API_IMAGE_DIGEST", "").strip()
PANDOCR_GPU_DEVICE_ID = os.getenv("PANDOCR_GPU_DEVICE_ID", "0")
PADDLEOCR_VL_API_PORT = os.getenv("PADDLEOCR_VL_API_PORT", "8081")
PPOCR_V6_API_PORT = os.getenv("PPOCR_V6_API_PORT", "8082")
PADDLEOCR_VL_MODEL_NAME = os.getenv("PADDLEOCR_VL_MODEL_NAME", "PaddleOCR-VL-1.8-0.9B")
PANDOCR_VLLM_MIN_TOTAL_MIB = os.getenv("PANDOCR_VLLM_MIN_TOTAL_MIB", "11264")
PANDOCR_VLLM_MIN_REQUIRED_MIB = os.getenv("PANDOCR_VLLM_MIN_REQUIRED_MIB", "6656")
PANDOCR_VLLM_RESERVE_MIB = os.getenv("PANDOCR_VLLM_RESERVE_MIB", "6144")
PANDOCR_VLLM_PREFERRED_MIB = os.getenv("PANDOCR_VLLM_PREFERRED_MIB", "8704")
PANDOCR_VLLM_MAX_RATIO = os.getenv("PANDOCR_VLLM_MAX_RATIO", "0.88")
PADDLE_OCR_SERVICE_URL = os.getenv("PADDLE_OCR_SERVICE_URL", "http://localhost:8082/ocr")
PPOCR_V6_MODEL_NAME = os.getenv("PPOCR_V6_MODEL_NAME", "PP-OCRv6_medium")
PADDLE_REQUEST_TIMEOUT = parse_nonnegative_float_env("PADDLE_REQUEST_TIMEOUT", "3600")
UNLIMITED_OCR_SERVICE_URL = os.getenv("UNLIMITED_OCR_SERVICE_URL", "http://localhost:8083/ocr")
UNLIMITED_OCR_MODEL_NAME = os.getenv("UNLIMITED_OCR_MODEL_NAME", "baidu/Unlimited-OCR-2")
UNLIMITED_OCR_MODEL_REVISION = os.getenv(
    "UNLIMITED_OCR_MODEL_REVISION", "9cf077c4b206e0e2a31879df937b0b0bcba3661c"
)
UNLIMITED_OCR_SERVED_MODEL_NAME = os.getenv("UNLIMITED_OCR_SERVED_MODEL_NAME", "Unlimited-OCR-2")
UNLIMITED_OCR_BACKEND = os.getenv("UNLIMITED_OCR_BACKEND", "").strip().lower() or "transformers"
if UNLIMITED_OCR_BACKEND not in UNLIMITED_OCR_SUPPORTED_BACKENDS:
    _requested, UNLIMITED_OCR_BACKEND = UNLIMITED_OCR_BACKEND, min(UNLIMITED_OCR_SUPPORTED_BACKENDS)
    logger.warning("UNLIMITED_OCR_BACKEND=%s is not in UNLIMITED_OCR_SUPPORTED_BACKENDS; using %s", _requested, UNLIMITED_OCR_BACKEND)
UNLIMITED_OCR_PRELOAD = os.getenv("UNLIMITED_OCR_PRELOAD", "1")
UNLIMITED_OCR_API_PORT = os.getenv("UNLIMITED_OCR_API_PORT", "8083")
UNLIMITED_OCR_MEM_FRACTION_STATIC = os.getenv("UNLIMITED_OCR_MEM_FRACTION_STATIC", "0.65")
UNLIMITED_OCR_CONTEXT_LENGTH = os.getenv("UNLIMITED_OCR_CONTEXT_LENGTH", "32768")
UNLIMITED_OCR_REQUEST_TIMEOUT = os.getenv("UNLIMITED_OCR_REQUEST_TIMEOUT", "1200")
UNLIMITED_OCR_PDF_DPI = os.getenv("UNLIMITED_OCR_PDF_DPI", "300")
UNLIMITED_OCR_MAX_PAGES_PER_REQUEST = os.getenv("UNLIMITED_OCR_MAX_PAGES_PER_REQUEST", "50")
UNLIMITED_OCR_MAX_RENDER_PIXELS = os.getenv("UNLIMITED_OCR_MAX_RENDER_PIXELS", "60000000")
UNLIMITED_OCR_PDF_MAX_DIMENSION = os.getenv("UNLIMITED_OCR_PDF_MAX_DIMENSION", "2048")
UNLIMITED_OCR_SINGLE_IMAGE_MODE = os.getenv("UNLIMITED_OCR_SINGLE_IMAGE_MODE", "gundam")
UNLIMITED_OCR_MULTI_IMAGE_MODE = os.getenv("UNLIMITED_OCR_MULTI_IMAGE_MODE", "base")
UNLIMITED_OCR_MAX_TOKENS = os.getenv("UNLIMITED_OCR_MAX_TOKENS", "28672")
UNLIMITED_OCR_SGLANG_MAX_TOKENS = os.getenv("UNLIMITED_OCR_SGLANG_MAX_TOKENS", "28672")
OVISOCR2_SERVICE_URL = ovis_env("SERVICE_URL", "http://localhost:8084/ocr")
OVISOCR2_MODEL_NAME, OVISOCR2_MODEL_REVISION = resolve_model_settings()
OVISOCR2_MODEL_REVISION = OVISOCR2_MODEL_REVISION or ''
OVISOCR3_OUTPUT_FORMAT = ovis_env('OUTPUT_FORMAT', 'structured')
OVISOCR3_DOCKERFILE = ovis_env('DOCKERFILE', 'Dockerfile.ovisocr3')
if OVISOCR3_DOCKERFILE not in {'Dockerfile.ovisocr3', 'Dockerfile.ovisocr3-transformers'}:
    OVISOCR3_DOCKERFILE = 'Dockerfile.ovisocr3'
OVISOCR2_API_PORT = ovis_env("API_PORT", "8084")
OVISOCR2_KV_CACHE_MEMORY_MB = ovis_env("KV_CACHE_MEMORY_MB", "512")
OVISOCR2_STARTUP_MEMORY_FRACTION = ovis_env("STARTUP_MEMORY_FRACTION", "0.50")
OVISOCR2_MAX_MODEL_LEN = ovis_env("MAX_MODEL_LEN", "32768")
OVISOCR2_MAX_NUM_SEQS = ovis_env("MAX_NUM_SEQS", "1")
OVISOCR2_MAX_TOKENS = ovis_env("MAX_TOKENS", "16384")
OVISOCR2_PDF_DPI = ovis_env("PDF_DPI", "200")
OVISOCR2_MAX_PAGES_PER_REQUEST = ovis_env("MAX_PAGES_PER_REQUEST", "50")
OVISOCR3_PAGE_LIMITS = {
    "maxPages": whole_number("OVISOCR3_MAX_PAGES_PER_REQUEST", OVISOCR2_MAX_PAGES_PER_REQUEST, 50),
    "maxDocumentPages": whole_number("OVISOCR3_MAX_DOCUMENT_PAGES", ovis_env("MAX_DOCUMENT_PAGES", "400"), 400),
}
OVISOCR2_GDN_PREFILL_BACKEND = ovis_env("GDN_PREFILL_BACKEND", "triton")
HPD_PARSING_SERVICE_URL = os.getenv("HPD_PARSING_SERVICE_URL", "http://localhost:8085/ocr")
HPD_PARSING_MODEL_NAME = os.getenv("HPD_PARSING_MODEL_NAME", "PaddlePaddle/HPD-Parsing")
HPD_PARSING_IMAGE = os.getenv(
    "HPD_PARSING_IMAGE",
    "ccr-2vdh3abv-pub.cnc.bj.baidubce.com/paddlepaddle/"
    "hpd-parsing-vllm:latest-nvidia-gpu@"
    "sha256:87496aa5dd702a7df6c70bb00c29d5bf8d1a0f0505d66b613fafa6f71cd72de2",
)
# The release Compose file sets these two to the published images.
HPD_PARSING_ADAPTER_IMAGE = os.getenv("HPD_PARSING_ADAPTER_IMAGE", "").strip() or "pandocr-hpd-parsing-adapter:latest"
NAVIDC_OCR_IMAGE = os.getenv("NAVIDC_OCR_IMAGE", "").strip() or "pandocr-navidc-ocr:latest"
HF_ENDPOINT = os.getenv("HF_ENDPOINT", "").strip() or "https://huggingface.co"
HPD_PARSING_API_PORT = os.getenv("HPD_PARSING_API_PORT", "8085")
HPD_PARSING_SERVED_MODEL_NAME = os.getenv("HPD_PARSING_SERVED_MODEL_NAME", "HPD-Parsing")
HPD_PARSING_MAX_TOKENS = os.getenv("HPD_PARSING_MAX_TOKENS", "8000")
HPD_PARSING_MAX_MODEL_LEN = os.getenv("HPD_PARSING_MAX_MODEL_LEN", "16384")
HPD_PARSING_GPU_MEMORY_UTILIZATION = os.getenv("HPD_PARSING_GPU_MEMORY_UTILIZATION", "auto")
HPD_PARSING_GPU_MEMORY_TARGET_MIB = os.getenv("HPD_PARSING_GPU_MEMORY_TARGET_MIB", "6656")
HPD_PARSING_PDF_DPI = os.getenv("HPD_PARSING_PDF_DPI", "200")
HPD_PARSING_MAX_PAGES_PER_REQUEST = os.getenv("HPD_PARSING_MAX_PAGES_PER_REQUEST", "50")
HPD_PARSING_MAX_CONCURRENCY = os.getenv("HPD_PARSING_MAX_CONCURRENCY", "1")
HPD_PARSING_REQUEST_TIMEOUT = os.getenv("HPD_PARSING_REQUEST_TIMEOUT", "1200")
NAVIDC_OCR_SERVICE_URL = os.getenv("NAVIDC_OCR_SERVICE_URL", "http://localhost:8086/ocr")
NAVIDC_OCR_MODEL_NAME = os.getenv("NAVIDC_OCR_MODEL_NAME", "StarDoc-AI/NaviDC-OCR")
NAVIDC_OCR_MODEL_REVISION = os.getenv(
    "NAVIDC_OCR_MODEL_REVISION", "c7179051a52a0a54a549388de89c6aa715cfd0af"
)
NAVIDC_OCR_SOURCE_REVISION = os.getenv(
    "NAVIDC_OCR_SOURCE_REVISION", "737e185c7b74288091cd4395ea80c14b1f71422b"
)
NAVIDC_OCR_API_PORT = os.getenv("NAVIDC_OCR_API_PORT", "8086")
NAVIDC_OCR_MAX_TOKENS = os.getenv("NAVIDC_OCR_MAX_TOKENS", "4096")
NAVIDC_OCR_PDF_DPI = os.getenv("NAVIDC_OCR_PDF_DPI", "200")
NAVIDC_OCR_MAX_PAGES_PER_REQUEST = os.getenv("NAVIDC_OCR_MAX_PAGES_PER_REQUEST", "50")
NAVIDC_OCR_MAX_RENDER_PIXELS = os.getenv("NAVIDC_OCR_MAX_RENDER_PIXELS", "60000000")
NAVIDC_OCR_GPU_MEMORY_UTILIZATION = os.getenv("NAVIDC_OCR_GPU_MEMORY_UTILIZATION", "").strip() or "auto"
NAVIDC_OCR_DTYPE = os.getenv("NAVIDC_OCR_DTYPE", "bfloat16")
NAVIDC_OCR_BACKEND = os.getenv("NAVIDC_OCR_BACKEND", "vllm-async-engine")
UNLIMITED_OCR_SGLANG_CUDA_BASE_IMAGE = os.getenv("UNLIMITED_OCR_SGLANG_CUDA_BASE_IMAGE", "").strip() or (
    "nvidia/cuda:13.0.2-cudnn-devel-ubuntu24.04@sha256:e071e85c52ad91fc9ea24158ff5330876b2d1a5c4ac83ccc6066976835873c01"
)
UNLIMITED_OCR_SGLANG_WHEEL_URL = os.getenv(
    "UNLIMITED_OCR_SGLANG_WHEEL_URL",
    "https://huggingface.co/baidu/Unlimited-OCR-2/resolve/9cf077c4b206e0e2a31879df937b0b0bcba3661c/wheel/sglang-0.5.20.dev10%2Bg8d62f5fb9c-py3-none-any.whl?download=true#sha256=a3f3e2c94e09de90b61b43d01475fd5d1aa818d16eec05204b8079c09c2ba70d",
)
PROJECT_ROOT = Path(__file__).resolve().parent
TASK_DATA_DIR = Path(os.getenv("PANDOCR_TASK_DATA_DIR", "data/tasks")).resolve()
DEFAULT_RUNTIME_SETTINGS_DIR = TASK_DATA_DIR.parent if TASK_DATA_DIR.name == "tasks" else TASK_DATA_DIR
RUNTIME_SETTINGS_FILE = Path(
    os.getenv("PANDOCR_RUNTIME_SETTINGS_FILE", str(DEFAULT_RUNTIME_SETTINGS_DIR / "runtime-settings.json"))
).resolve()
CONTROLLER_OCR_LEASE_STORE_ENABLED = parse_bool_env(
    "PANDOCR_CONTROLLER_OCR_LEASE_STORE_ENABLED", "0"
)
CONTROLLER_OCR_LEASE_STORE_FILE = Path(
    os.getenv(
        "PANDOCR_CONTROLLER_OCR_LEASE_STORE_FILE",
        str(DEFAULT_RUNTIME_SETTINGS_DIR / "controller-ocr-leases.json"),
    )
).resolve()
CONTROLLER_OCR_LEASE_STORE_VERSION = 1
MAX_REQUEST_BYTES = int(parse_nonnegative_float_env("PANDOCR_MAX_UPLOAD_MB", "512") * 1024 * 1024)
MAX_HTTP_BODY_BYTES = int(
    parse_nonnegative_float_env("PANDOCR_MAX_HTTP_BODY_MB", "0") * 1024 * 1024
) or (int(MAX_REQUEST_BYTES * 4 / 3) + 2 * 1024 * 1024 if MAX_REQUEST_BYTES > 0 else 0)
PANDOCR_HOST = os.getenv("PANDOCR_HOST", "127.0.0.1")
PANDOCR_PORT = parse_positive_int_env("PANDOCR_PORT", "8000")
APP_VERSION = os.getenv("PANDOCR_APP_VERSION", "0.2.0").strip() or "0.2.0"
APP_COMMIT = os.getenv("PANDOCR_GIT_COMMIT", "").strip() or checkout_commit(PROJECT_ROOT)
MODEL_CONTROL_MODE = os.getenv("PANDOCR_MODEL_CONTROL", "docker").strip().lower()
ENGINE_SETTINGS = load_engine_settings(os.getenv("PANDOCR_ENGINE_CONFIG", "").strip())
EXTERNAL_ENGINES = {engine.id: engine for engine in ENGINE_SETTINGS.engines} if ENGINE_SETTINGS else {}
if ENGINE_SETTINGS:
    MODEL_CONTROL_MODE = "api"
MODEL_CONTROLLER_URL = os.getenv("PANDOCR_MODEL_CONTROLLER_URL", "").rstrip("/")
MODEL_CONTROLLER_TOKEN = os.getenv("PANDOCR_MODEL_CONTROLLER_TOKEN", "").strip()
OFFICE_CONVERTER_URL = os.getenv("PANDOCR_OFFICE_CONVERTER_URL", "").strip()
MANAGED_MODEL_ALIASES = {"paddleocr-vl-1.6": "paddleocr-vl-1.8", "ovisocr3": "ovisocr2"}
MODEL_RUNTIME_STARTUP = os.getenv("PANDOCR_ACTIVE_MODEL_ON_START", "paddleocr-vl-1.8").strip()
MODEL_RUNTIME_STARTUP = MANAGED_MODEL_ALIASES.get(MODEL_RUNTIME_STARTUP, MODEL_RUNTIME_STARTUP)
DOCKER_SOCKET_PATH = os.getenv("PANDOCR_DOCKER_SOCKET", "/var/run/docker.sock")
MODEL_SWITCH_TIMEOUT = parse_positive_float_env("PANDOCR_MODEL_SWITCH_TIMEOUT", "1200")
GPU_PREFLIGHT_CACHE_SECONDS = parse_nonnegative_float_env("PANDOCR_GPU_PREFLIGHT_CACHE_SECONDS", "300")
GPU_RELEASE_TIMEOUT = parse_positive_float_env("PANDOCR_GPU_RELEASE_TIMEOUT", "60")
GPU_RELEASE_STABLE_SAMPLES = parse_positive_int_env("PANDOCR_GPU_RELEASE_STABLE_SAMPLES", "3")
GPU_RELEASE_SAMPLE_INTERVAL_SECONDS = (
    parse_nonnegative_float_env("PANDOCR_GPU_RELEASE_SAMPLE_INTERVAL_MS", "500") / 1000.0
)
GPU_RELEASE_TOLERANCE_MIB = parse_nonnegative_int_env("PANDOCR_GPU_RELEASE_TOLERANCE_MIB", "128")
API_TOKEN = os.getenv("PANDOCR_API_TOKEN", "").strip()
if not (API_TOKEN.isascii() and API_TOKEN.isprintable()):
    raise RuntimeError("PANDOCR_API_TOKEN may contain only ASCII letters, digits and symbols")
ENABLE_API_DOCS = parse_bool_env("PANDOCR_ENABLE_API_DOCS", "0")
ENFORCE_ORIGIN_CHECK = parse_bool_env("PANDOCR_ENFORCE_ORIGIN_CHECK", "1")
ENABLE_UNLIMITED_OCR = parse_bool_env("PANDOCR_ENABLE_UNLIMITED_OCR", "0")
ENABLE_OVISOCR2 = parse_bool_env("PANDOCR_ENABLE_OVISOCR2", "0")
ENABLE_HPD_PARSING = parse_bool_env("PANDOCR_ENABLE_HPD_PARSING", "0")
ENABLE_NAVIDC_OCR = parse_bool_env("PANDOCR_ENABLE_NAVIDC_OCR", "0")
MODEL_CATALOG_ENV = os.getenv("PANDOCR_MODEL_CATALOG", "").strip()
MAX_CONCURRENT_OCR = parse_positive_int_env("PANDOCR_MAX_CONCURRENT_OCR", "1")
CONTROLLER_OCR_LEASE_TTL_SECONDS = parse_nonnegative_int_env(
    "PANDOCR_CONTROLLER_OCR_LEASE_TTL_SECONDS", "0"
)
TASK_STORE_MARKER = ".pandocr-task-store"
TASK_RESULT_FILE = "result.json"
TASK_SUMMARY_FILE = "summary.json"
# Uvicorn runs a single Web process. Keep all operations on a particular
# document together, including reads/compaction dispatched to worker threads.
_TASK_LOCKS = tuple(threading.RLock() for _ in range(128))
_TASK_JOURNAL = ".pending-write.json"
_TASK_COMPONENTS = (TASK_RESULT_FILE, "task.json", TASK_SUMMARY_FILE)
CORS_ORIGINS = parse_csv_env(
    "PANDOCR_CORS_ORIGINS",
    f"http://localhost:{PANDOCR_PORT},http://127.0.0.1:{PANDOCR_PORT}",
)


# Names under which the workspace is reached besides those in PANDOCR_CORS_ORIGINS.
ALLOWED_HOSTS = {name.lower() for name in parse_csv_env("PANDOCR_ALLOWED_HOSTS", "pandocr-web")}


@lru_cache(maxsize=1)
def _tls_context():
    return ssl.create_default_context()


def internal_client(timeout: float | None, **options) -> httpx.AsyncClient:
    """Client for the user's own services.

    They are never reached through a system proxy. Loading the certificate
    store takes a noticeable time, so it is done once and not on every poll.
    """
    limits = httpx.Timeout(timeout, connect=min(timeout or 10, 10))
    return httpx.AsyncClient(
        timeout=limits, trust_env=False, verify=_tls_context(), headers=request_id_header(), **options,
    )


def load_runtime_settings() -> dict:
    try:
        if not RUNTIME_SETTINGS_FILE.exists():
            return {}
        data = json.loads(RUNTIME_SETTINGS_FILE.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except Exception:
        logger.warning("Failed to read runtime settings: %s", RUNTIME_SETTINGS_FILE, exc_info=True)
        return {}


def save_runtime_settings(updates: dict) -> None:
    try:
        settings = load_runtime_settings()
        settings.update(updates)
        RUNTIME_SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        temp_path = RUNTIME_SETTINGS_FILE.with_suffix(".tmp")
        temp_path.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")
        temp_path.replace(RUNTIME_SETTINGS_FILE)
    except Exception:
        logger.warning("Failed to write runtime settings: %s", RUNTIME_SETTINGS_FILE, exc_info=True)


def initial_unlimited_ocr_backend() -> str:
    settings = load_runtime_settings()
    persisted_backend = settings.get("unlimitedOcrBackend")
    return normalize_unlimited_ocr_backend(persisted_backend, UNLIMITED_OCR_BACKEND)


def parse_model_catalog() -> list[str]:
    supported = ["paddleocr-vl-1.8", "pp-ocrv6", "unlimited-ocr", "ovisocr2", "hpd-parsing", "navidc-ocr"]
    if MODEL_CATALOG_ENV:
        ids = []
        for item in re.split(r"[,;\s]+", MODEL_CATALOG_ENV.lower()):
            model_id = MANAGED_MODEL_ALIASES.get(item, item)
            if model_id in supported:
                ids.append(model_id)
            elif item:
                logger.warning("PANDOCR_MODEL_CATALOG contains the unknown model %r. Known: %s", item, ", ".join(supported))
        if not ids:
            raise RuntimeError(f"PANDOCR_MODEL_CATALOG={MODEL_CATALOG_ENV!r} names no known model. Use some of: {', '.join(supported)}")
    else:
        ids = ["paddleocr-vl-1.8", "pp-ocrv6"]
        if ENABLE_UNLIMITED_OCR:
            ids.append("unlimited-ocr")
        if ENABLE_OVISOCR2:
            ids.append("ovisocr2")
        if ENABLE_HPD_PARSING:
            ids.append("hpd-parsing")
        if ENABLE_NAVIDC_OCR:
            ids.append("navidc-ocr")
    return list(dict.fromkeys(ids))


MODEL_CATALOG_IDS = parse_model_catalog()
ENABLE_UNLIMITED_OCR = "unlimited-ocr" in MODEL_CATALOG_IDS
ENABLE_OVISOCR2 = "ovisocr2" in MODEL_CATALOG_IDS
ENABLE_HPD_PARSING = "hpd-parsing" in MODEL_CATALOG_IDS
ENABLE_NAVIDC_OCR = "navidc-ocr" in MODEL_CATALOG_IDS

# Keep the complete model container universe independent from the enabled
# catalog.  A container left behind by an older or differently configured
# deployment still consumes the same GPU and must participate in exclusivity
# checks and switch cleanup.
MODEL_RUNTIME_CONTAINER_GROUPS = {
    "paddleocr-vl-1.8": {
        "containers": ["paddleocr-vlm-server", "paddleocr-vl-api"],
        "start_order": ["paddleocr-vlm-server", "paddleocr-vl-api"],
        "stop_order": ["paddleocr-vl-api", "paddleocr-vlm-server"],
    },
    "pp-ocrv6": {
        "containers": ["paddleocr-ocr-api"],
        "start_order": ["paddleocr-ocr-api"],
        "stop_order": ["paddleocr-ocr-api"],
    },
    "unlimited-ocr": {
        "containers": ["unlimited-ocr-api", "unlimited-ocr-sglang"],
        "start_order": ["unlimited-ocr-api"],
        "stop_order": ["unlimited-ocr-sglang", "unlimited-ocr-api"],
    },
    "ovisocr2": {
        "containers": ["ovisocr2-api"],
        "start_order": ["ovisocr2-api"],
        "stop_order": ["ovisocr2-api"],
    },
    "hpd-parsing": {
        "containers": ["hpd-parsing-server", "hpd-parsing-api"],
        "start_order": ["hpd-parsing-server", "hpd-parsing-api"],
        "stop_order": ["hpd-parsing-api", "hpd-parsing-server"],
    },
    "navidc-ocr": {
        "containers": ["navidc-ocr-api"],
        "start_order": ["navidc-ocr-api"],
        "stop_order": ["navidc-ocr-api"],
    },
}

MODEL_MINIMUM_FREE_MIB = {
    "paddleocr-vl-1.8": 6656,
    "pp-ocrv6": 4096,
    "unlimited-ocr": parse_positive_int_env("UNLIMITED_OCR_MINIMUM_FREE_MIB", "6656"),
    "ovisocr2": 6656,
    "hpd-parsing": 6656,
    "navidc-ocr": 6656,
}

# PaddlePaddle ships its RTX 50 (compute capability 12) kernels in other images.
PADDLE_GPU_LIMITS = {} if "sm120" in API_IMAGE_TAG_SUFFIX else {
    "maximum_compute_capability": "11.99",
    "other_images": "the images configured in env.txt",
}

MODEL_RUNTIME_CONFIG = {
    "paddleocr-vl-1.8": {
        "containers": ["paddleocr-vlm-server", "paddleocr-vl-api"],
        "start_order": ["paddleocr-vlm-server", "paddleocr-vl-api"],
        "stop_order": ["paddleocr-vl-api", "paddleocr-vlm-server"],
        "health_url": PADDLE_SERVICE_URL.rsplit("/", 1)[0] + "/health",
        "gpu_memory": {
            "minimum_mib": 11264,
            "minimum_free_mib": MODEL_MINIMUM_FREE_MIB["paddleocr-vl-1.8"],
            "recommended_mib": 15360,
            "low_memory_env": [
                "PANDOCR_VLLM_PREFERRED_MIB=6656",
                "PANDOCR_MAX_CONCURRENT_OCR=1",
            ],
            **PADDLE_GPU_LIMITS,
        },
    },
    "pp-ocrv6": {
        "containers": ["paddleocr-ocr-api"],
        "start_order": ["paddleocr-ocr-api"],
        "stop_order": ["paddleocr-ocr-api"],
        "health_url": PADDLE_OCR_SERVICE_URL.rsplit("/", 1)[0] + "/health",
        "gpu_memory": {
            "minimum_mib": 4096,
            "minimum_free_mib": MODEL_MINIMUM_FREE_MIB["pp-ocrv6"],
            "recommended_mib": 6144,
            "low_memory_env": ["PANDOCR_MAX_CONCURRENT_OCR=1"],
            **PADDLE_GPU_LIMITS,
        },
    },
}

if ENABLE_UNLIMITED_OCR:
    MODEL_RUNTIME_CONFIG["unlimited-ocr"] = {
        "containers": ["unlimited-ocr-api"],
        "start_order": ["unlimited-ocr-api"],
        "stop_order": ["unlimited-ocr-sglang", "unlimited-ocr-api"],
        "health_url": UNLIMITED_OCR_SERVICE_URL.rsplit("/", 1)[0] + "/health",
        "gpu_memory": {
            # Both images use CUDA 13, which needs a driver of series 580.
            "minimum_mib": 11264,
            "minimum_free_mib": MODEL_MINIMUM_FREE_MIB["unlimited-ocr"],
            "recommended_mib": 15360,
            "minimum_compute_capability": "8.0",
            "minimum_driver": "580",
            "low_memory_env": [
                "UNLIMITED_OCR_BACKEND=transformers",
                "UNLIMITED_OCR_MAX_TOKENS=8192",
                "PANDOCR_MAX_CONCURRENT_OCR=1",
            ],
        },
    }

if ENABLE_OVISOCR2:
    MODEL_RUNTIME_CONFIG["ovisocr2"] = {
        "containers": ["ovisocr2-api"],
        "start_order": ["ovisocr2-api"],
        "stop_order": ["ovisocr2-api"],
        "health_url": OVISOCR2_SERVICE_URL.rsplit("/", 1)[0] + "/health",
        "gpu_memory": {
            "minimum_mib": 7680,
            "minimum_free_mib": MODEL_MINIMUM_FREE_MIB["ovisocr2"],
            "recommended_mib": 15360,
            "low_memory_env": [
                "OVISOCR2_KV_CACHE_MEMORY_MB=256",
                "OVISOCR2_MAX_MODEL_LEN=16384",
                "OVISOCR2_MAX_TOKENS=4096",
                "OVISOCR2_MAX_NUM_SEQS=1",
            ],
        },
    }

if ENABLE_HPD_PARSING:
    MODEL_RUNTIME_CONFIG["hpd-parsing"] = {
        "containers": ["hpd-parsing-server", "hpd-parsing-api"],
        "start_order": ["hpd-parsing-server", "hpd-parsing-api"],
        "stop_order": ["hpd-parsing-api", "hpd-parsing-server"],
        "health_url": HPD_PARSING_SERVICE_URL.rsplit("/", 1)[0] + "/health",
        "gpu_memory": {
            "minimum_mib": 7680,
            "minimum_free_mib": MODEL_MINIMUM_FREE_MIB["hpd-parsing"],
            "recommended_mib": 11264,
            "low_memory_env": [
                "HPD_PARSING_GPU_MEMORY_UTILIZATION=auto",
                "HPD_PARSING_GPU_MEMORY_TARGET_MIB=6144",
                "HPD_PARSING_MAX_MODEL_LEN=12288",
                "HPD_PARSING_MAX_CONCURRENCY=1",
            ],
        },
    }

if ENABLE_NAVIDC_OCR:
    MODEL_RUNTIME_CONFIG["navidc-ocr"] = {
        "containers": ["navidc-ocr-api"],
        "start_order": ["navidc-ocr-api"],
        "stop_order": ["navidc-ocr-api"],
        "health_url": NAVIDC_OCR_SERVICE_URL.rsplit("/", 1)[0] + "/health",
        "gpu_memory": {
            "minimum_mib": 7680,
            "minimum_free_mib": MODEL_MINIMUM_FREE_MIB["navidc-ocr"],
            "recommended_mib": 11264,
            "low_memory_env": [
                "NAVIDC_OCR_MAX_CONCURRENCY=2",
                "NAVIDC_OCR_MAX_RENDER_PIXELS=40000000",
                "PANDOCR_MAX_CONCURRENT_OCR=1",
            ],
        },
    }

# Keep disabled container groups in MODEL_RUNTIME_CONTAINER_GROUPS for cleanup,
# but never probe unrelated endpoints or lease models excluded by the catalog.
MODEL_RUNTIME_CONFIG = {key: MODEL_RUNTIME_CONFIG[key] for key in MODEL_CATALOG_IDS}
DEFAULT_RUNTIME_FALLBACK_MODEL_ID = MODEL_CATALOG_IDS[0]
DEFAULT_RUNTIME_MODEL_ID = (
    MODEL_RUNTIME_STARTUP
    if MODEL_RUNTIME_STARTUP in MODEL_RUNTIME_CONFIG and MODEL_RUNTIME_STARTUP in MODEL_CATALOG_IDS
    else DEFAULT_RUNTIME_FALLBACK_MODEL_ID
)

if MODEL_RUNTIME_STARTUP and MODEL_RUNTIME_STARTUP != DEFAULT_RUNTIME_MODEL_ID and not ENGINE_SETTINGS:
    logger.warning(
        "PANDOCR_ACTIVE_MODEL_ON_START=%s is not in the model catalog; using %s",
        MODEL_RUNTIME_STARTUP, DEFAULT_RUNTIME_MODEL_ID,
    )

model_runtime_lock = asyncio.Lock()
ocr_semaphore = asyncio.Semaphore(MAX_CONCURRENT_OCR)
model_runtime_operation = {
    "targetModelId": DEFAULT_RUNTIME_MODEL_ID,
    "state": "idle",
    "message": "",
    "startedAt": None,
    "updatedAt": None,
    "diagnostics": None,
    "progress": None,
    "warning": None,
}
model_runtime_task: asyncio.Task | None = None
unlimited_ocr_runtime_backend = initial_unlimited_ocr_backend()
ocr_active_count = 0
controller_ocr_leases: dict[str, dict] = {}
controller_ocr_lease_store_loaded = not CONTROLLER_OCR_LEASE_STORE_ENABLED
controller_ocr_lease_store_error: str | None = None
gpu_probe_lock = asyncio.Lock()
gpu_preflight_cache: dict = {"updated_at": 0.0, "data": None, "seen": None}


class CompatibleModelRequest(BaseModel):
    @field_validator('modelId', mode='before', check_fields=False)
    @classmethod
    def normalize_managed_model_id(cls, value):
        if isinstance(value, str) and not ENGINE_SETTINGS:
            return MANAGED_MODEL_ALIASES.get(value, value)
        return value


class ModelSwitchRequest(CompatibleModelRequest):
    modelId: str


class ModelDeployRequest(CompatibleModelRequest):
    modelId: str
    backend: str | None = None


class UnlimitedOcrBackendRequest(BaseModel):
    backend: str


class OCRLeaseReconcileRequest(BaseModel):
    activeLeaseIds: list[str] = Field(max_length=1000)


class OCRLeaseRequest(CompatibleModelRequest):
    modelId: str


def model_catalog() -> list[dict]:
    if ENGINE_SETTINGS:
        return [engine.public() for engine in ENGINE_SETTINGS.engines]
    models_by_id = {
        "paddleocr-vl-1.8": {
            "id": "paddleocr-vl-1.8",
            "name": PADDLEOCR_VL_MODEL_NAME,
            "label": "PaddleOCR-VL 1.8",
            "kind": "document_parsing",
            "endpoint": "/api/paddleocr-vl-1.8",
            "capabilities": {"parsingOptions": ["useChartRecognition", "useDocUnwarping", "useLayoutDeform", "restructurePages",
                                                "useDocOrientationClassify", "useSealRecognition", "formatBlockContent",
                                                "showFormulaNumber", "markdownIgnoreLabels"]},
        },
        "pp-ocrv6": {
            "id": "pp-ocrv6",
            "name": PPOCR_V6_MODEL_NAME,
            "label": "PP-OCRv6",
            "kind": "text_ocr",
            "endpoint": "/api/pp-ocrv6",
            "capabilities": {"parsingOptions": ["useDocUnwarping", "useDocOrientationClassify"]},
        },
        "unlimited-ocr": {
            "id": "unlimited-ocr",
            "name": UNLIMITED_OCR_MODEL_NAME,
            "label": "Unlimited-OCR-2",
            "kind": "document_parsing",
            "endpoint": "/api/unlimited-ocr",
            "recommendedPdfBatchSize": min(50, parse_positive_int_env("UNLIMITED_OCR_RECOMMENDED_PDF_BATCH_SIZE", "5")),
            "capabilities": {"parsingOptions": [], "maxPages": whole_number(
                "UNLIMITED_OCR_MAX_PAGES_PER_REQUEST", UNLIMITED_OCR_MAX_PAGES_PER_REQUEST, 50)},
        },
        "ovisocr2": {
            "id": "ovisocr2",
            "name": OVISOCR2_MODEL_NAME,
            "label": "OvisOCR3",
            "kind": "document_parsing",
            "endpoint": "/api/ovisocr3",
            "capabilities": {"parsingOptions": [], **OVISOCR3_PAGE_LIMITS},
        },
        "hpd-parsing": {
            "id": "hpd-parsing",
            "name": HPD_PARSING_MODEL_NAME,
            "label": "HPD-Parsing",
            "kind": "document_parsing",
            "endpoint": "/api/hpd-parsing",
            "capabilities": {"parsingOptions": [], "maxPages": whole_number(
                "HPD_PARSING_MAX_PAGES_PER_REQUEST", HPD_PARSING_MAX_PAGES_PER_REQUEST, 50)},
        },
        "navidc-ocr": {
            "id": "navidc-ocr",
            "name": NAVIDC_OCR_MODEL_NAME,
            "label": "NaviDC-OCR",
            "kind": "document_parsing",
            "endpoint": "/api/navidc-ocr",
            "capabilities": {"parsingOptions": ["markdownIgnoreLabels"], "maxPages": whole_number(
                "NAVIDC_OCR_MAX_PAGES_PER_REQUEST", NAVIDC_OCR_MAX_PAGES_PER_REQUEST, 50)},
        },
    }
    return [
        models_by_id[model_id]
        for model_id in MODEL_CATALOG_IDS
        if model_id in models_by_id and model_id in MODEL_RUNTIME_CONFIG
    ]


# Models started by a controller share one GPU. Services that the user runs
# without one are independent of each other. The macOS controller sets this too.
MODELS_SHARE_ONE_GPU = MODEL_CONTROL_MODE != "none"


def model_control_available() -> bool:
    return MODEL_CONTROL_MODE == "docker" and Path(DOCKER_SOCKET_PATH).exists()


async def controller_api_request(method: str, path: str, **kwargs) -> dict:
    if MODEL_CONTROL_MODE != "remote" or not MODEL_CONTROLLER_URL:
        raise HTTPException(status_code=503, detail="Remote model controller is not configured")
    headers = dict(kwargs.pop("headers", {}))
    if MODEL_CONTROLLER_TOKEN:
        headers["X-Pandocr-Controller-Token"] = MODEL_CONTROLLER_TOKEN
    try:
        # The macOS controller answers a switch after it has ended.
        async with internal_client(60 if method == "GET" else MODEL_SWITCH_TIMEOUT) as client:
            response = await client.request(method, f"{MODEL_CONTROLLER_URL}{path}", headers=headers, **kwargs)
    except httpx.HTTPError as error:
        raise HTTPException(status_code=503, detail=f"Model controller is unavailable: {error}") from error
    if response.status_code >= 400:
        try:
            detail = response.json().get("detail")
        except (ValueError, AttributeError):
            detail = response.text
        raise HTTPException(status_code=response.status_code, detail=detail or "Model controller request failed")
    try:
        payload = response.json()
    except ValueError as error:
        raise HTTPException(502, "Invalid model controller response") from error
    if not isinstance(payload, dict):
        raise HTTPException(status_code=502, detail="Invalid model controller response")
    return payload


def describe_error(error: BaseException) -> str:
    """Text of an error; timeouts of the HTTP client, for example, carry none."""
    return str(error).strip() or type(error).__name__


async def docker_api_request(method: str, path: str, *, timeout: float = 30, on_event=None, **request_kwargs) -> httpx.Response:
    """Call the Docker Engine; on_event receives every line of a progress stream."""
    transport = httpx.AsyncHTTPTransport(uds=DOCKER_SOCKET_PATH)
    action = f"{method} {path.split('?')[0]}"
    try:
        async with internal_client(timeout, transport=transport, base_url="http://docker") as client:
            if on_event is None:
                return await client.request(method, path, **request_kwargs)
            async with client.stream(method, path, **request_kwargs) as response:
                tail = deque(maxlen=50)
                async for line in response.aiter_lines():
                    tail.append(line)
                    if response.status_code < 400:
                        on_event(line)
                return httpx.Response(response.status_code, text="\n".join(tail))
    except httpx.TimeoutException as error:
        raise TimeoutError(f"Docker did not answer {action} within {timeout:g} seconds") from error
    except httpx.TransportError as error:
        raise RuntimeError(f"Docker could not be reached for {action}: {describe_error(error)}") from error


def docker_progress(action: str, image: str):
    """Publish the progress of a pull or build and raise the error Docker reports in it.

    Docker answers 200 before the work starts, so a full disk or a broken
    download only appears as an event of the stream.
    """
    layers: dict[str, tuple[int, int]] = {}
    shown_at = 0.0

    def on_event(line: str) -> None:
        nonlocal shown_at
        try:
            event = json.loads(line)
        except ValueError:
            return
        if not isinstance(event, dict):
            return
        problem = event.get("error") or (event.get("errorDetail") or {}).get("message")
        if problem:
            raise RuntimeError(f"Docker {action} failed for {image}: {problem}")
        layer, progress = event.get("id"), event.get("progressDetail") or {}
        if event.get("status") == "Downloading" and progress.get("total"):
            layers[layer] = (int(progress.get("current") or 0), int(progress["total"]))
        elif event.get("status") == "Download complete" and layer in layers:
            layers[layer] = (layers[layer][1], layers[layer][1])
        now = time.monotonic()
        if now - shown_at < 1:
            return
        if layers:
            current, total = (sum(values) / 1024**3 for values in zip(*layers.values(), strict=True))
            detail = f"{current:.1f} / {total:.1f} GB"
        else:
            detail = str(event.get("stream") or event.get("status") or "")
            # apt and pip print colours and bars for a terminal.
            detail = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]|━+", "", detail).strip()[:160]
        if detail:
            shown_at = now
            model_runtime_operation["progress"] = {"action": action, "image": image, "detail": detail}

    return on_event


def decode_docker_log_stream(content: bytes) -> str:
    """Decode Docker's multiplexed stdout/stderr stream, falling back to plain text."""
    chunks: list[bytes] = []
    offset = 0
    while offset + 8 <= len(content) and content[offset] in {0, 1, 2}:
        size = int.from_bytes(content[offset + 4 : offset + 8], "big")
        end = offset + 8 + size
        if end > len(content):
            break
        chunks.append(content[offset + 8 : end])
        offset = end
    raw = b"".join(chunks) if chunks and offset == len(content) else content
    return raw.decode("utf-8", errors="replace").replace("\x00", "").strip()


async def docker_container_logs(
    name: str, tail: int = 120, *, timestamps: bool = True, since: float | None = None,
) -> str:
    path = f"/containers/{quote(name, safe='')}/logs?stdout=1&stderr=1&tail={max(1, tail)}&timestamps={1 if timestamps else 0}"
    if since:
        path += f"&since={int(since)}"
    response = await docker_api_request("GET", path)
    if response.status_code == 404:
        return ""
    response.raise_for_status()
    return decode_docker_log_stream(response.content)[-12000:]


async def gpu_probe_image(preferred_model_id: str | None = None) -> str | None:
    model_ids = ([preferred_model_id] if preferred_model_id in MODEL_RUNTIME_CONFIG else []) + [
        model_id for model_id in MODEL_RUNTIME_CONFIG if model_id != preferred_model_id
    ]
    services = [name for model_id in model_ids for name in MODEL_RUNTIME_CONFIG[model_id].get("containers", [])]
    for service_name in services:
        image = docker_image_name_for(service_name)
        if await docker_image_exists(image):
            return image
    # A container may have been created from an image with another name.
    for service_name in services:
        image = (await inspect_container(service_name)).get("image")
        if image and await docker_image_exists(image):
            return image
    return None


def minimum_free_mib(model_id: str, total_mib: float) -> int:
    """Free memory the launcher of this model demands on a GPU of this size."""
    requirement = MODEL_RUNTIME_CONFIG[model_id].get("gpu_memory") or {}
    minimum = int(requirement.get("minimum_free_mib") or 0)
    if model_id == "paddleocr-vl-1.8" and minimum and total_mib:
        # start-vlm.sh keeps 512 MiB free and rounds its share down to whole percents.
        required = parse_positive_int_env("PANDOCR_VLLM_MIN_REQUIRED_MIB", "6656")
        return max(minimum, math.ceil(math.ceil(required / total_mib * 100) / 100 * total_mib) + 512)
    if model_id == "navidc-ocr" and minimum and total_mib:
        with contextlib.suppress(ValueError):
            # vLLM refuses to start unless its whole share is free.
            return max(minimum, math.ceil(float(NAVIDC_OCR_GPU_MEMORY_UTILIZATION) * total_mib))
    return minimum


def version_numbers(value) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", str(value or "")))


def gpu_incompatibility(requirement: dict, gpu: dict) -> str:
    """Why this GPU can never run the model, whatever else is using it."""
    total = int(gpu.get("totalMiB") or 0)
    minimum = int(requirement.get("minimum_mib") or 0)
    if total < minimum:
        return f"it has {total} MiB of memory and the model needs {minimum} MiB"
    capability = requirement.get("minimum_compute_capability")
    found = gpu.get("computeCapability")
    if capability and found and version_numbers(found) < version_numbers(capability):
        return f"its compute capability is {found} and the model needs {capability}"
    maximum = requirement.get("maximum_compute_capability")
    if maximum and found and version_numbers(found) > version_numbers(maximum):
        return f"its compute capability is {found} and needs {requirement['other_images']}"
    driver = requirement.get("minimum_driver")
    found = gpu.get("driverVersion")
    if driver and found and version_numbers(found) < version_numbers(driver):
        return f"its driver is {found} and the model needs {driver} or newer"
    return ""


def gpu_compatibility(gpus: list[dict]) -> dict:
    selected = selected_gpu_from_preflight({"gpus": gpus}) if gpus else None
    total_mib = int(selected.get("totalMiB") or 0) if selected else 0
    free_mib = int(selected.get("freeMiB") or 0) if selected else 0
    models: dict[str, dict] = {}
    hardware_compatible_model_ids: list[str] = []
    runnable_model_ids: list[str] = []
    for model_id, config in MODEL_RUNTIME_CONFIG.items():
        requirement = config.get("gpu_memory") or {}
        minimum = int(requirement.get("minimum_mib") or 0)
        minimum_free = minimum_free_mib(model_id, total_mib) or minimum
        recommended = int(requirement.get("recommended_mib") or minimum)
        problem = gpu_incompatibility(requirement, selected) if selected else ""
        supported = bool(selected and not problem)
        available_now = bool(supported and free_mib >= minimum_free)
        if supported:
            hardware_compatible_model_ids.append(model_id)
        if available_now:
            runnable_model_ids.append(model_id)
        if not supported:
            level = "unsupported"
        elif not available_now:
            level = "insufficient-free"
        elif total_mib >= recommended:
            level = "recommended"
        else:
            level = "low-memory"
        models[model_id] = {
            "supported": supported,
            "reason": problem,
            "availableNow": available_now,
            "level": level,
            "minimumMiB": minimum,
            "minimumFreeMiB": minimum_free,
            "recommendedMiB": recommended,
            "lowMemoryEnv": list(requirement.get("low_memory_env") or []),
        }
    # Overall scores of OmniDocBench on 2026-12-24, https://github.com/opendatalab/OmniDocBench.
    # NaviDC-OCR is listed as TeleOCR. HPD-Parsing is not listed: this is its own
    # figure. Unlimited-OCR-2 has the score of the first generation. PP-OCRv6 reads
    # text without the structure of a page and has no score. Its value makes it the
    # choice for 8 GB, where the others are short of memory, but not for 12 GB.
    capability_scores = {
        "paddleocr-vl-1.8": 97.4,
        "navidc-ocr": 96.9,
        "ovisocr2": 96.7,
        "hpd-parsing": 94.9,
        "unlimited-ocr": 94.0,
        "pp-ocrv6": 67,
    }
    recommended_model_id = max(
        runnable_model_ids,
        key=lambda model_id: (
            capability_scores.get(model_id, 0)
            - (30 if models[model_id]["level"] == "low-memory" else 0),
            -MODEL_CATALOG_IDS.index(model_id) if model_id in MODEL_CATALOG_IDS else 0,
        ),
        default=None,
    )
    return {
        "models": models,
        "hardwareCompatibleModelIds": hardware_compatible_model_ids,
        "runnableModelIds": runnable_model_ids,
        "recommendedModelId": recommended_model_id,
        "recommendedModelLevel": models.get(recommended_model_id, {}).get("level") if recommended_model_id else None,
    }


def cached_gpu_preflight() -> dict | None:
    cached = gpu_preflight_cache.get("data")
    age = time.monotonic() - float(gpu_preflight_cache.get("updated_at") or 0)
    return cached if cached and age < GPU_PREFLIGHT_CACHE_SECONDS else None


async def probe_gpu_preflight(preferred_model_id: str | None = None, *, refresh: bool = False) -> dict:
    if not refresh and (cached := cached_gpu_preflight()):
        return cached
    # Every open page polls the status. They share one probe container.
    async with gpu_probe_lock:
        if not refresh and (cached := cached_gpu_preflight()):
            return cached
        return await run_gpu_probe(preferred_model_id)


async def run_gpu_probe(preferred_model_id: str | None) -> dict:
    now = time.monotonic()
    if not model_control_available():
        return {"status": "unavailable", "reason": "Docker model control is not available"}

    image = await gpu_probe_image(preferred_model_id)
    if not image:
        data = {
            "status": "unavailable",
            "reason": "No deployed GPU image is available for the nvidia-smi preflight probe",
            "models": gpu_compatibility([])["models"],
            "runnableModelIds": [],
        }
        gpu_preflight_cache.update({"updated_at": now, "data": data})
        return data

    name = f"pandocr-gpu-preflight-{uuid.uuid4().hex[:10]}"
    try:
        create_response = await docker_api_request(
            "POST",
            f"/containers/create?name={name}",
            timeout=60,
            json={
                "Image": image,
                "Entrypoint": ["nvidia-smi"],
                "Cmd": [
                    "--query-gpu=index,uuid,name,memory.total,memory.free,compute_cap,driver_version",
                    "--format=csv,noheader,nounits",
                ],
                "HostConfig": {
                    "NetworkMode": "none",
                    "DeviceRequests": model_device_requests(),
                },
            },
        )
        if create_response.status_code >= 400:
            raise RuntimeError(f"Docker GPU probe create failed: {create_response.text}")
        start_response = await docker_api_request("POST", f"/containers/{name}/start", timeout=60)
        if start_response.status_code not in {204, 304}:
            raise RuntimeError(f"Docker GPU probe start failed: {start_response.text}")
        wait_response = await docker_api_request("POST", f"/containers/{name}/wait", timeout=60)
        wait_response.raise_for_status()
        exit_code = int((wait_response.json() or {}).get("StatusCode", 1))
        output = await docker_container_logs(name, tail=20, timestamps=False)
        if exit_code != 0:
            raise RuntimeError(output or f"nvidia-smi exited with code {exit_code}")

        gpus = []
        for line in output.splitlines():
            parts = [part.strip() for part in line.split(",")]
            if len(parts) < 7 or not parts[0].isdigit():
                continue
            try:
                gpus.append({
                    "index": int(parts[0]),
                    "deviceId": parts[0],
                    "uuid": parts[1],
                    "name": ", ".join(parts[2:-4]),
                    "totalMiB": int(float(parts[-4])),
                    "freeMiB": int(float(parts[-3])),
                    "computeCapability": parts[-2],
                    "driverVersion": parts[-1],
                })
            except ValueError:
                continue
        if not gpus:
            raise RuntimeError(f"Could not parse nvidia-smi output: {output[-1000:]}")
        selected = selected_gpu_from_preflight({"gpus": gpus})
        # Docker numbers the one GPU it exposes 0, whichever was requested.
        selected["deviceId"] = PANDOCR_GPU_DEVICE_ID
        gpus = [selected, *(gpu for gpu in gpus if gpu is not selected)]
        data = {"status": "ready", "probeImage": image, "gpus": gpus, **gpu_compatibility(gpus)}
        gpu_preflight_cache.update({"updated_at": now, "data": data, "seen": gpus})
        return data
    except Exception as err:
        data = {
            "status": "unavailable",
            "reason": describe_error(err),
            "models": gpu_compatibility([])["models"],
            "runnableModelIds": [],
        }
        gpu_preflight_cache.update({"updated_at": now, "data": data})
        return data
    finally:
        with contextlib.suppress(Exception):
            await docker_api_request("DELETE", f"/containers/{name}?force=1", timeout=30)


async def ensure_model_gpu_compatible(model_id: str, *, refresh: bool = True) -> dict:
    preflight = await probe_gpu_preflight(model_id, refresh=refresh)
    if preflight.get("status") != "ready":
        raise RuntimeError(
            "GPU preflight failed before model startup: "
            f"{preflight.get('reason') or 'nvidia-smi is unavailable'}. "
            "Check NVIDIA Container Toolkit and run: docker run --rm --gpus all nvidia/cuda:12.8.0-base-ubuntu24.04 nvidia-smi"
        )
    compatibility = (preflight.get("models") or {}).get(model_id) or {}
    if not compatibility.get("supported"):
        gpu = (preflight.get("gpus") or [{}])[0]
        runnable = ", ".join(preflight.get("runnableModelIds") or []) or "none"
        reason = compatibility.get("reason") or (
            f"it has {gpu.get('totalMiB', 0)} MiB of memory and the model needs {compatibility.get('minimumMiB', 0)} MiB"
        )
        raise RuntimeError(
            f"GPU preflight rejected {model_id} on {gpu.get('name', 'GPU')}: {reason}. Runnable models: {runnable}."
        )
    return preflight


def selected_gpu_from_preflight(preflight: dict) -> dict:
    """Resolve the GPU exposed to the probe without silently choosing another device."""
    gpus = preflight.get("gpus")
    if not isinstance(gpus, list) or not gpus:
        raise RuntimeError("GPU release gate could not identify the selected GPU")

    # Docker's DeviceRequests normally exposes exactly one selected GPU and
    # remaps it to index 0 inside the probe container.  Accept that unambiguous
    # result, but never guess when multiple devices are visible, as in WSL.
    if len(gpus) == 1 and isinstance(gpus[0], dict):
        return gpus[0]
    requested_device = str(PANDOCR_GPU_DEVICE_ID).strip()
    for key in ("uuid", "deviceId", "index"):
        for gpu in gpus:
            if isinstance(gpu, dict) and str(gpu.get(key, "")).strip() == requested_device:
                return gpu
    raise RuntimeError(
        f"GPU release gate did not return selected device {PANDOCR_GPU_DEVICE_ID}; "
        f"visible devices={len(gpus)}"
    )


async def wait_for_stable_gpu_release(model_id: str, timeout: float | None = None) -> dict:
    """Fail closed until selected-GPU free VRAM is high and stable.

    Every accepted window contains consecutive fresh nvidia-smi probes.  A low
    sample resets the window; a high but unstable sample starts a new window.
    Probe errors or malformed data fail immediately instead of allowing a model
    start without evidence that the previous runtime released its VRAM.
    """
    config = MODEL_RUNTIME_CONFIG.get(model_id) or {}
    requirement = config.get("gpu_memory") or {}
    minimum_free = int(requirement.get("minimum_free_mib") or 0)
    if minimum_free <= 0:
        raise RuntimeError(f"GPU release gate has no minimum_free_mib configured for {model_id}")

    requested_timeout = GPU_RELEASE_TIMEOUT if timeout is None else float(timeout)
    effective_timeout = min(requested_timeout, GPU_RELEASE_TIMEOUT, MODEL_SWITCH_TIMEOUT)
    if effective_timeout <= 0:
        raise RuntimeError(f"GPU release gate has no remaining timeout for {model_id}")

    required_samples = max(1, int(GPU_RELEASE_STABLE_SAMPLES))
    tolerance_mib = max(0, int(GPU_RELEASE_TOLERANCE_MIB))
    deadline = time.monotonic() + effective_timeout
    stable_samples: list[int] = []
    observed_samples: list[int] = []
    selected_gpu: dict = {}

    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            preflight = await asyncio.wait_for(
                probe_gpu_preflight(model_id, refresh=True),
                timeout=remaining,
            )
        except TimeoutError as error:
            raise TimeoutError(
                f"GPU release gate timed out while probing selected GPU {PANDOCR_GPU_DEVICE_ID} "
                f"for {model_id}"
            ) from error
        if preflight.get("status") != "ready":
            raise RuntimeError(
                "GPU release gate failed closed before model startup: "
                f"{preflight.get('reason') or 'fresh nvidia-smi probe is unavailable'}"
            )
        selected_gpu = selected_gpu_from_preflight(preflight)
        free_value = selected_gpu.get("freeMiB")
        try:
            free_mib = int(float(free_value))
        except (TypeError, ValueError) as error:
            raise RuntimeError(
                "GPU release gate failed closed because selected-GPU freeMiB is missing or invalid"
            ) from error

        observed_samples.append(free_mib)
        minimum_free = minimum_free_mib(model_id, int(selected_gpu.get("totalMiB") or 0))
        if free_mib < minimum_free:
            stable_samples = []
        else:
            candidate = [*stable_samples, free_mib]
            if max(candidate) - min(candidate) <= tolerance_mib:
                stable_samples = candidate[-required_samples:]
            else:
                stable_samples = [free_mib]

        if len(stable_samples) >= required_samples:
            return {
                "modelId": model_id,
                "deviceId": selected_gpu.get("deviceId", PANDOCR_GPU_DEVICE_ID),
                "minimumFreeMiB": minimum_free,
                "stableSamples": stable_samples,
                "observedSamples": observed_samples,
                "toleranceMiB": tolerance_mib,
            }

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        await asyncio.sleep(min(GPU_RELEASE_SAMPLE_INTERVAL_SECONDS, remaining))

    last_free_mib = observed_samples[-1] if observed_samples else "unknown"
    raise TimeoutError(
        f"GPU release gate timed out for {model_id}: selected GPU {PANDOCR_GPU_DEVICE_ID} "
        f"needs {minimum_free} MiB free in {required_samples} stable samples "
        f"(tolerance {tolerance_mib} MiB); last free={last_free_mib} MiB"
    )


async def model_failure_diagnostics(model_id: str, error: Exception, *, since: float | None = None) -> dict:
    """Logs of the containers of a model, without those of earlier attempts."""
    names = services_for_model_deploy(model_id) if model_id in MODEL_RUNTIME_CONTAINER_GROUPS else (
        MODEL_RUNTIME_CONFIG.get(model_id, {}).get("containers", [])
    )
    log_entries = []
    for container_name in names:
        with contextlib.suppress(Exception):
            content = await docker_container_logs(container_name, since=since)
            if content:
                log_entries.append({
                    "container": container_name,
                    "command": f"docker logs --tail 200 {container_name}",
                    "tail": content,
                })
    return {
        "error": describe_error(error),
        "logs": log_entries,
        "logCommands": [f"docker logs --tail 200 {name}" for name in names],
    }


async def docker_inspect(name: str) -> dict:
    """Everything Docker knows about a container; empty when it does not exist."""
    response = await docker_api_request("GET", f"/containers/{quote(name, safe='')}/json")
    if response.status_code == 404:
        return {}
    response.raise_for_status()
    data = response.json()
    return data if isinstance(data, dict) else {}


async def inspect_container(name: str) -> dict:
    """The part of a container's state that is shown to users."""
    if not model_control_available():
        return {
            "name": name,
            "exists": False,
            "running": False,
            "state": "unknown",
            "health": "unknown",
        }

    payload = await docker_inspect(name)
    if not payload:
        return {
            "name": name,
            "exists": False,
            "running": False,
            "state": "missing",
            "health": "missing",
        }
    state = payload.get("State") or {}
    health = state.get("Health") or {}
    return {
        "name": name,
        "exists": True,
        "running": bool(state.get("Running")),
        "state": state.get("Status") or "unknown",
        "health": health.get("Status") or "none",
        "image": (payload.get("Config") or {}).get("Image"),
        "restartCount": int(payload.get("RestartCount") or 0),
        "exitCode": int(state.get("ExitCode") or 0),
        "outOfMemory": bool(state.get("OOMKilled")),
        "error": str(state.get("Error") or ""),
    }


async def docker_container_action(name: str, action: str) -> None:
    if not model_control_available():
        raise RuntimeError("Docker model control is not available")
    if action == "stop":
        response = await docker_api_request("POST", f"/containers/{name}/stop?t=20", timeout=45)
        if response.status_code in {204, 304, 404}:
            return
    elif action == "start":
        response = await docker_api_request("POST", f"/containers/{name}/start", timeout=45)
        if response.status_code in {204, 304}:
            return
    else:
        raise ValueError(f"Unsupported container action: {action}")
    if response.status_code >= 400:
        raise RuntimeError(f"Docker {action} failed for {name}: {response.text}")


def docker_image_name_for(service_name: str) -> str:
    if service_name == "paddleocr-vlm-server":
        return f"ccr-2vdh3abv-pub.cnc.bj.baidubce.com/paddlepaddle/paddleocr-genai-{VLM_BACKEND}-server:{VLM_IMAGE_TAG_SUFFIX}{VLM_IMAGE_DIGEST}"
    if service_name == "paddleocr-vl-api":
        return f"ccr-2vdh3abv-pub.cnc.bj.baidubce.com/paddlepaddle/paddleocr-vl:{API_IMAGE_TAG_SUFFIX}{API_IMAGE_DIGEST}"
    if service_name == "paddleocr-ocr-api":
        return "pandocr-ocr-api:latest"
    if service_name == "unlimited-ocr-api":
        return "pandocr-unlimited-ocr2-transformers:hf5.27.1"
    if service_name == "unlimited-ocr-sglang":
        return "pandocr-unlimited-ocr2-sglang:latest"
    if service_name == "ovisocr2-api":
        configured = os.getenv('OVISOCR3_IMAGE', '').strip()
        if configured:
            return configured
        return 'pandocr-ovisocr3:latest'
    if service_name == "hpd-parsing-server":
        return HPD_PARSING_IMAGE
    if service_name == "hpd-parsing-api":
        return HPD_PARSING_ADAPTER_IMAGE
    if service_name == "navidc-ocr-api":
        return NAVIDC_OCR_IMAGE
    raise ValueError(f"Unknown service image: {service_name}")


def split_docker_image_ref(image: str) -> tuple[str, str]:
    if "@sha256:" in image:
        return image, ""
    last_slash = image.rfind("/")
    last_colon = image.rfind(":")
    if last_colon > last_slash:
        return image[:last_colon], image[last_colon + 1 :]
    return image, "latest"


async def docker_inspect_image(image: str) -> dict:
    if not model_control_available():
        return {}
    response = await docker_api_request("GET", f"/images/{quote(image, safe='')}/json")
    if response.status_code == 404:
        return {}
    response.raise_for_status()
    return response.json()


async def docker_image_exists(image: str) -> bool:
    return bool(await docker_inspect_image(image))


async def docker_pull_image(image: str) -> None:
    if await docker_image_exists(image):
        return
    repository, tag = split_docker_image_ref(image)
    path = f"/images/create?fromImage={quote(repository, safe='')}"
    if tag:
        path += f"&tag={quote(tag, safe='')}"
    response = await docker_api_request("POST", path, timeout=3600, on_event=docker_progress("pull", image))
    if response.status_code >= 400:
        raise RuntimeError(f"Docker pull failed for {image}: {response.text}")
    if not await docker_image_exists(image):
        raise RuntimeError(f"Docker pull ended before {image} was complete: {response.text[-500:]}")


def dockerfile_path_for(service_name: str) -> Path:
    dockerfile_names = {
        "paddleocr-ocr-api": "Dockerfile.ocr",
        "unlimited-ocr-api": "Dockerfile.unlimited-ocr",
        "unlimited-ocr-sglang": "Dockerfile.unlimited-ocr-sglang",
        "ovisocr2-api": OVISOCR3_DOCKERFILE,
        "hpd-parsing-api": "Dockerfile.hpd-parsing-adapter",
        "navidc-ocr-api": "Dockerfile.navidc-ocr",
    }
    dockerfile_name = dockerfile_names.get(service_name)
    if not dockerfile_name:
        raise ValueError(f"No Dockerfile for {service_name}")
    dockerfile_path = PROJECT_ROOT / dockerfile_name
    if not dockerfile_path.is_file():
        raise RuntimeError(f"Missing {dockerfile_name}; cannot build {service_name} from the WebUI.")
    return dockerfile_path


def docker_build_args_for(service_name: str) -> dict[str, str]:
    """Build arguments, in the order in which the Dockerfile records them in its label."""
    if service_name == "paddleocr-ocr-api":
        return {"API_IMAGE_TAG_SUFFIX": API_IMAGE_TAG_SUFFIX, "API_IMAGE_DIGEST": API_IMAGE_DIGEST}
    if service_name == "unlimited-ocr-sglang":
        return {
            "CUDA_BASE_IMAGE": UNLIMITED_OCR_SGLANG_CUDA_BASE_IMAGE,
            "UNLIMITED_OCR_SGLANG_WHEEL_URL": UNLIMITED_OCR_SGLANG_WHEEL_URL,
        }
    return {}


IMAGE_SOURCES = {
    "unlimited-ocr-api": ["unlimited_ocr_adapter.py", "ocr_pages.py"],
    "unlimited-ocr-sglang": ["unlimited_ocr_adapter.py", "ocr_pages.py"],
    "ovisocr2-api": [
        "ovisocr2_adapter.py", "ocr_pages.py", "ovisocr3_config.py", "ovisocr3_tasks.py", "ovisocr3_inference.py",
        "ovisocr3_document.py", "ovisocr3_pdf.py", "ovisocr3_pdf_order.py", "ovisocr3_crosspage.py",
        "ovisocr3_reference.py", "requirements-ovisocr3-render.txt", "ovisocr3_prompts", "ovisocr3_assets",
    ],
    "hpd-parsing-api": [
        "hpd_parsing_adapter.py", "ocr_pages.py", "requirements-bootstrap.txt", "requirements-hpd-adapter.lock",
    ],
    "navidc-ocr-api": ["navidc_ocr_adapter.py", "ocr_pages.py"],
}
IMAGE_ARGS_LABEL = "io.pandocr.build-args"


def image_source_files(service_name: str) -> dict[str, bytes]:
    """Every file an image contains in /app, including the Dockerfile it was built from."""
    dockerfile = dockerfile_path_for(service_name)
    files = {dockerfile.name: dockerfile.read_bytes()}
    for name in IMAGE_SOURCES.get(service_name, []):
        path = PROJECT_ROOT / name
        for file in sorted(path.glob("*")) if path.is_dir() else [path]:
            if file.is_file():
                files[file.relative_to(PROJECT_ROOT).as_posix()] = file.read_bytes()
    return files


def make_docker_build_context(service_name: str, dockerfile: bytes | None = None) -> bytes:
    files = image_source_files(service_name)
    files["Dockerfile"] = dockerfile or files[dockerfile_path_for(service_name).name]
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


async def image_app_files(image_id: str) -> dict[str, bytes]:
    """Read /app from an image, through a container that is never started."""
    created = await docker_api_request("POST", "/containers/create", timeout=60, json={
        "Image": image_id, "Entrypoint": ["true"], "NetworkDisabled": True, "Labels": {"io.pandocr.probe": "1"},
    })
    if created.status_code >= 400:
        raise RuntimeError(f"Docker could not open the image {image_id}: {created.text}")
    container = created.json()["Id"]
    try:
        archive = await docker_api_request("GET", f"/containers/{container}/archive?path=/app", timeout=60)
        if archive.status_code == 404:
            return {}
        archive.raise_for_status()
        with tarfile.open(fileobj=io.BytesIO(archive.content)) as tar:
            return {
                member.name.partition("/")[2]: tar.extractfile(member).read()
                for member in tar.getmembers()
                if member.isfile() and member.size < 16 * 1024 * 1024
            }
    finally:
        with contextlib.suppress(Exception):
            await docker_api_request("DELETE", f"/containers/{container}?force=1", timeout=30)


def image_args_label(service_name: str) -> str:
    return "|".join(docker_build_args_for(service_name).values())


def image_is_published(service_name: str) -> bool:
    """Images from a registry are pulled; the others are built from this checkout."""
    return "/" in docker_image_name_for(service_name)


def recipe_matches_history(service_name: str, history: list[dict]) -> bool:
    """Whether an image that does not contain its Dockerfile was built from the current one.

    Docker records the text of every RUN step. Without this check, updating to
    a version that records the Dockerfile would download all of it again.
    """
    def plain(text: str) -> str:
        return " ".join(text.replace("\\\n", " ").split())

    built = [plain(str(layer.get("CreatedBy") or "")) for layer in history]
    steps = re.findall(r"^RUN ((?:.*\\\r?\n)*.*)$", dockerfile_path_for(service_name).read_text(encoding="utf-8"), re.M)
    return bool(steps) and all(any(plain(step.replace("\r", "")) in command for command in built) for step in steps)


async def image_difference(service_name: str) -> str:
    """How the local image lags behind this version: '', 'missing', 'sources' or 'recipe'."""
    image = await docker_inspect_image(docker_image_name_for(service_name))
    if not image:
        return "missing"
    if image_is_published(service_name):
        return ""
    if len((image.get("RootFS") or {}).get("Layers") or []) > 100:
        return "recipe"  # Docker allows 127 layers and every update of the sources adds one.

    def plain(data: bytes | None) -> bytes | None:
        return data if data is None else data.replace(b"\r\n", b"\n")

    recipe = dockerfile_path_for(service_name).name
    present = await image_app_files(image["Id"])
    if recipe in present:
        labels = (image.get("Config") or {}).get("Labels") or {}
        if labels.get(IMAGE_ARGS_LABEL, "") != image_args_label(service_name):
            return "recipe"
    else:
        history = await docker_api_request("GET", f"/images/{quote(image['Id'], safe='')}/history")
        history.raise_for_status()
        if not recipe_matches_history(service_name, history.json()):
            return "recipe"
    changed = {
        name for name, data in image_source_files(service_name).items() if plain(present.get(name)) != plain(data)
    }
    if any(name in present and (name == recipe or name.startswith("requirements")) for name in changed):
        return "recipe"
    return "sources" if changed else ""


async def docker_build_image(service_name: str) -> None:
    """Build an image, or bring an older one up to this version of the project."""
    image = docker_image_name_for(service_name)
    difference = await image_difference(service_name)
    if not difference:
        return
    query = f"/build?t={quote(image, safe='')}&rm=1"
    if difference == "sources":
        # Only our own code changed. A layer on top takes seconds and no network.
        base = (await docker_inspect_image(image))["Id"]
        recipe = f"FROM {base}\nLABEL {IMAGE_ARGS_LABEL}={json.dumps(image_args_label(service_name))}\nCOPY . /app/\n"
        context = make_docker_build_context(service_name, recipe.encode())
    else:
        context = make_docker_build_context(service_name)
        labels = {IMAGE_ARGS_LABEL: image_args_label(service_name)}
        query += f"&pull=1&labels={quote(json.dumps(labels), safe='')}"
        build_args = docker_build_args_for(service_name)
        if build_args:
            query += f"&buildargs={quote(json.dumps(build_args), safe='')}"
    logger.info("Building %s (%s)", image, difference)
    try:
        response = await docker_api_request(
            "POST",
            query,
            timeout=7200,
            on_event=docker_progress("build", image),
            content=context,
            headers={"Content-Type": "application/x-tar"},
        )
        if response.status_code >= 400:
            raise RuntimeError(f"Docker build failed for {image}: {response.text}")
        if not await docker_image_exists(image):
            raise RuntimeError(f"Docker build ended without {image}: {response.text[-500:]}")
    except (RuntimeError, TimeoutError) as error:
        if difference == "missing":
            raise
        # An offline machine keeps working with the image it has.
        logger.warning("%s could not be updated and stays in use: %s", image, error)
        add_model_runtime_warning(
            f"{image} could not be updated to this version and the older image stays in use: {describe_error(error)}"
        )


async def docker_inspect_self() -> dict:
    return await docker_inspect("pandocr-web")


async def docker_network() -> tuple[str, str]:
    """Name and id of the network of the model services."""
    networks = (((await docker_inspect_self()).get("NetworkSettings") or {}).get("Networks") or {})
    if not isinstance(networks, dict) or not networks:
        return "paddleocr-vl-webui_paddleocr-network", ""
    name = next((name for name in networks if "paddleocr-network" in name), next(iter(networks)))
    return name, str((networks[name] or {}).get("NetworkID") or "")


async def compose_labels(service_name: str) -> dict[str, str]:
    """Labels that make Compose treat a container of ours as its own.

    Without them `docker compose down` leaves the container behind and the
    next `docker compose up` fails because its name is taken.
    """
    labels = ((await docker_inspect_self()).get("Config") or {}).get("Labels") or {}
    if not labels.get("com.docker.compose.project"):
        return {}
    return {
        **{
            key: value for key, value in labels.items()
            if key.startswith("com.docker.compose.project") or key == "com.docker.compose.version"
        },
        "com.docker.compose.service": service_name,
        "com.docker.compose.container-number": "1",
        "com.docker.compose.oneoff": "False",
        # Compose ignores a container without a hash. With another one than its own
        # it replaces the container on ``up``.
        "com.docker.compose.config-hash": "pandocr",
    }


async def docker_host_repo_root() -> str:
    data = await docker_inspect_self()
    labels = (data.get("Config") or {}).get("Labels") or {}
    mounts = {mount.get("Destination"): str(mount.get("Source") or "") for mount in data.get("Mounts") or []}
    # The data directory may be on another drive, so it is only the last resort.
    # Release images mount nothing else.
    candidates = [
        labels.get("com.docker.compose.project.working_dir"),
        *(parent_directory(mounts[target]) for target in ("/app/server.py", "/app/static", "/app/data") if mounts.get(target)),
    ]
    return next((posix_path(path) for path in candidates if path), str(PROJECT_ROOT))


def posix_path(path: str) -> str:
    # Docker Desktop reports Windows paths even to the Linux controller, where
    # pathlib treats their backslashes as filename characters.
    return PureWindowsPath(path).as_posix() if PureWindowsPath(path).drive else path


def parent_directory(path: str) -> str:
    return posix_path(path).rstrip("/").rpartition("/")[0] or "/"


def bind_path(host_root: str, name: str, target: str, readonly: bool = False) -> str:
    suffix = ":ro" if readonly else ""
    return f"{host_root}/{name}:{target}{suffix}"


def model_device_requests() -> list[dict]:
    return [
        {
            "Driver": "nvidia",
            "DeviceIDs": [PANDOCR_GPU_DEVICE_ID],
            "Capabilities": [["gpu"]],
        }
    ]


def gpu_environment() -> dict[str, str]:
    """Settings that point a container at the selected GPU.

    Docker normally exposes just that one, as number 0. WSL exposes all of them.
    """
    gpus = gpu_preflight_cache.get("seen") or []
    if len(gpus) < 2:
        return {"CUDA_VISIBLE_DEVICES": "0"}
    index = str(gpus[0]["index"])
    return {"CUDA_DEVICE_ORDER": "PCI_BUS_ID", "CUDA_VISIBLE_DEVICES": index, "PANDOCR_GPU_DEVICE_ID": index}


def healthcheck(test: str, start_period_seconds: int) -> dict:
    return {
        "Test": ["CMD-SHELL", test],
        "Interval": 30_000_000_000,
        "Timeout": 10_000_000_000,
        "Retries": 5,
        "StartPeriod": start_period_seconds * 1_000_000_000,
    }


# What the root user of a model container still needs to write to the mounted
# caches of another user; Docker grants more than this by default.
MODEL_CAPABILITIES = ["CHOWN", "DAC_OVERRIDE", "FOWNER", "KILL"]


def host_config(
    *,
    network_name: str,
    binds: list[str],
    port_bindings: dict | None = None,
    shm_size: int | None = None,
    gpu: bool = True,
) -> dict:
    config = {
        "Binds": binds,
        "NetworkMode": network_name,
        "RestartPolicy": {"Name": "unless-stopped"},
        "SecurityOpt": ["no-new-privileges:true"],
        "CapDrop": ["ALL"],
        "LogConfig": {"Type": "json-file", "Config": {"max-size": "20m", "max-file": "3"}},
    }
    if gpu:
        config["DeviceRequests"] = model_device_requests()
        config["CapAdd"] = MODEL_CAPABILITIES
    if port_bindings:
        config["PortBindings"] = port_bindings
    if shm_size:
        config["ShmSize"] = shm_size
    return config


def model_environment(settings: list[str]) -> list[str]:
    """Environment of a model container, with what all of them share."""
    shared = {**gpu_environment(), "VLLM_NO_USAGE_STATS": "1", "DO_NOT_TRACK": "1", "HF_HUB_DISABLE_TELEMETRY": "1"}
    return [*(f"{name}={value}" for name, value in shared.items()), *settings]


CONFIG_LABEL = "io.pandocr.config-hash"


def container_config_hash(payload: dict) -> str:
    settings = {key: value for key, value in payload.items() if key != "Labels"}
    return hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()


def container_difference(container: dict, payload: dict, image_id: str = "", network_id: str = "") -> str:
    """Why an existing container no longer matches this version and its settings."""
    config = container.get("Config") or {}
    if container_image_changed({"image": config.get("Image")}, payload.get("Image")):
        return "it uses another image"
    if image_id and container.get("Image") and container["Image"] != image_id:
        return "its image was rebuilt"
    networks = (container.get("NetworkSettings") or {}).get("Networks") or {}
    if network_id and networks and network_id not in {(item or {}).get("NetworkID") for item in networks.values()}:
        return "its network was recreated"
    expected = payload.get("HostConfig") or {}
    current = container.get("HostConfig") or {}
    wanted = (expected.get("DeviceRequests") or [{}])[0].get("DeviceIDs")
    found = ((current.get("DeviceRequests") or [{}])[0] or {}).get("DeviceIDs")
    if wanted and found and wanted != found:
        return "it uses another GPU"
    labels = config.get("Labels") or {}
    if CONFIG_LABEL in labels or "com.docker.compose.config-hash" not in labels:
        return "" if labels.get(CONFIG_LABEL) == container_config_hash(payload) else "its settings changed"
    # Compose created it, maybe with changes made in the Compose file that are
    # unknown here. Those stay until Compose replaces the container.
    changed = changed_settings(container, payload)
    if {"CUDA_VISIBLE_DEVICES", "UNLIMITED_OCR_BACKEND"} & set(changed):
        return "it uses another GPU or backend"
    return ""


def changed_settings(container: dict, payload: dict) -> list[str]:
    """Names of the environment variables with other values than the payload asks for."""
    current = dict(item.partition("=")[::2] for item in (container.get("Config") or {}).get("Env") or [])
    current.setdefault("CUDA_VISIBLE_DEVICES", "0")
    wanted = dict(item.partition("=")[::2] for item in payload.get("Env") or [])
    return sorted(name for name, value in wanted.items() if name in current and current[name] != value)


async def docker_create_container(name: str, payload: dict, *, network_id: str = "") -> None:
    """Create a container, or replace one that is out of date. Mounted data stays."""
    payload = {**payload, "Labels": {**(payload.get("Labels") or {}), CONFIG_LABEL: container_config_hash(payload)}}
    existing = await docker_inspect(name)
    if existing:
        image = await docker_inspect_image(payload.get("Image") or "")
        difference = container_difference(existing, payload, str(image.get("Id") or ""), network_id)
        if not difference:
            if changed := changed_settings(existing, payload):
                add_model_runtime_warning(
                    f"{name} was created with other values of {', '.join(changed)}. Remove it with "
                    f"'docker rm -f {name}' and deploy the model again to apply the current ones."
                )
            return
        logger.info("Replacing container %s: %s", name, difference)
        if (existing.get("State") or {}).get("Running"):
            await docker_container_action(name, "stop")
        await assert_containers_stopped_twice([(name, name)], context="OCR container upgrade")
        # No force removal and v=0: mounted model/task data and volumes stay.
        removed = await docker_api_request("DELETE", f"/containers/{quote(name, safe='')}?v=0", timeout=120)
        if removed.status_code not in {204, 404}:
            raise RuntimeError(f"Docker OCR container upgrade failed for {name}: {removed.text}")
    response = await docker_api_request(
        "POST",
        f"/containers/create?name={quote(name, safe='')}",
        timeout=120,
        json=payload,
    )
    if response.status_code >= 400:
        raise RuntimeError(f"Docker create failed for {name}: {response.text}")


# Docker Desktop reads the weights at 30 MB/s through a memory map, and several times
# faster in one go. For a moment that takes twice the largest file, 10 GB, so it is
# done only when 14 GiB of memory are free.
SGLANG_LAUNCH = (
    'awk "/^MemAvailable/ {exit (\\$2 < 14680064)}" /proc/meminfo '
    '&& set -- "$@" --weight-loader-disable-mmap; '
    'exec python3 -m sglang.launch_server "$@"'
)


def compiled_code_cache(folder: str, vllm_folder: str | None = None) -> list[str]:
    """Keep the GPU code that a model compiles in a folder on the host.

    The engines have no ready-made code for every GPU, notably the RTX 50 series.
    Compiling takes minutes and happened again for every new container.
    """
    return [
        f"CUDA_CACHE_PATH={folder}/cuda",
        "CUDA_CACHE_MAXSIZE=4294967296",
        f"TRITON_CACHE_DIR={folder}/triton",
        f"VLLM_CACHE_ROOT={vllm_folder or folder + '/vllm'}",
    ]


def container_payload_for(service_name: str, *, host_root: str, network_name: str) -> dict:
    image = docker_image_name_for(service_name)
    if service_name == "paddleocr-vlm-server":
        return {
            "Image": image,
            "Cmd": ["/bin/bash", "/home/paddleocr/start-vlm.sh"],
            "Env": model_environment([
                "PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK=True",
                f"PADDLEOCR_VL_MODEL_NAME={PADDLEOCR_VL_MODEL_NAME}",
                f"PANDOCR_VLLM_MIN_TOTAL_MIB={PANDOCR_VLLM_MIN_TOTAL_MIB}",
                f"PANDOCR_VLLM_MIN_REQUIRED_MIB={PANDOCR_VLLM_MIN_REQUIRED_MIB}",
                f"PANDOCR_VLLM_RESERVE_MIB={PANDOCR_VLLM_RESERVE_MIB}",
                f"PANDOCR_VLLM_PREFERRED_MIB={PANDOCR_VLLM_PREFERRED_MIB}",
                f"PANDOCR_VLLM_MAX_RATIO={PANDOCR_VLLM_MAX_RATIO}",
                *compiled_code_cache("/home/paddleocr/.paddleocr/compiled-vlm"),
            ]),
            "User": "root",
            "HostConfig": host_config(
                network_name=network_name,
                binds=[
                    bind_path(host_root, "model_cache_ocr", "/home/paddleocr/.paddleocr"),
                    bind_path(host_root, "start-vlm.sh", "/home/paddleocr/start-vlm.sh", readonly=True),
                ],
                shm_size=64 * 1024**3,
            ),
            "Healthcheck": healthcheck("curl -f http://localhost:8080/health || exit 1", 900),
        }
    if service_name == "paddleocr-vl-api":
        return {
            "Image": image,
            "Cmd": ["/bin/bash", "-c", f"paddlex --serve --pipeline /home/paddleocr/pipeline_config_{VLM_BACKEND}.yaml"],
            "Env": model_environment([
                f"VLM_BACKEND={VLM_BACKEND}",
                "PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK=True",
                *compiled_code_cache("/home/paddleocr/.paddleocr/compiled-api"),
            ]),
            "User": "root",
            "ExposedPorts": {"8080/tcp": {}},
            "HostConfig": host_config(
                network_name=network_name,
                binds=[
                    bind_path(host_root, "model_cache_ocr", "/home/paddleocr/.paddleocr"),
                    bind_path(host_root, "pipeline_config_vllm.yaml", "/home/paddleocr/pipeline_config_vllm.yaml", readonly=True),
                ],
                port_bindings={"8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": PADDLEOCR_VL_API_PORT}]},
                shm_size=64 * 1024**3,
            ),
            "Healthcheck": healthcheck("curl -f http://localhost:8080/health || exit 1", 300),
        }
    if service_name == "paddleocr-ocr-api":
        return {
            "Image": image,
            "Cmd": ["/bin/bash", "-c", "paddlex --serve --pipeline /home/paddleocr/pipeline_config_ocr_v6.yaml --host 0.0.0.0 --port 8080"],
            "Env": model_environment([
                "PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK=True",
                *compiled_code_cache("/home/paddleocr/.paddleocr/compiled-api"),
            ]),
            "User": "root",
            "ExposedPorts": {"8080/tcp": {}},
            "HostConfig": host_config(
                network_name=network_name,
                binds=[
                    bind_path(host_root, "model_cache_ppocrv6", "/home/paddleocr/.paddlex"),
                    bind_path(host_root, "model_cache_ppocrv6_ocr", "/home/paddleocr/.paddleocr"),
                    bind_path(host_root, "pipeline_config_ocr_v6.yaml", "/home/paddleocr/pipeline_config_ocr_v6.yaml", readonly=True),
                ],
                port_bindings={"8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": PPOCR_V6_API_PORT}]},
            ),
            "Healthcheck": healthcheck("curl -f http://localhost:8080/health || exit 1", 300),
        }
    if service_name == "unlimited-ocr-api":
        return {
            "Image": image,
            "Cmd": ["uvicorn", "unlimited_ocr_adapter:app", "--host", "0.0.0.0", "--port", "8080"],
            "Env": model_environment([
                "HF_HOME=/root/.cache/huggingface",
                f"HF_ENDPOINT={HF_ENDPOINT}",
                f"UNLIMITED_OCR_BACKEND={unlimited_ocr_runtime_backend}",
                f"UNLIMITED_OCR_PRELOAD={UNLIMITED_OCR_PRELOAD}",
                "UNLIMITED_OCR_SGLANG_URL=http://unlimited-ocr-sglang:10000",
                f"UNLIMITED_OCR_MODEL_NAME={UNLIMITED_OCR_MODEL_NAME}",
                f"UNLIMITED_OCR_MODEL_REVISION={UNLIMITED_OCR_MODEL_REVISION}",
                f"UNLIMITED_OCR_SERVED_MODEL_NAME={UNLIMITED_OCR_SERVED_MODEL_NAME}",
                f"UNLIMITED_OCR_REQUEST_TIMEOUT={UNLIMITED_OCR_REQUEST_TIMEOUT}",
                f"UNLIMITED_OCR_PDF_DPI={UNLIMITED_OCR_PDF_DPI}",
                f"UNLIMITED_OCR_SGLANG_PDF_DPI={os.getenv('UNLIMITED_OCR_SGLANG_PDF_DPI', '96')}",
                f"UNLIMITED_OCR_ENABLE_NO_REPEAT_PROCESSOR={os.getenv('UNLIMITED_OCR_ENABLE_NO_REPEAT_PROCESSOR', '1')}",
                f"UNLIMITED_OCR_RECOMMENDED_PDF_BATCH_SIZE={os.getenv('UNLIMITED_OCR_RECOMMENDED_PDF_BATCH_SIZE', '5')}",
                f"UNLIMITED_OCR_MINIMUM_FREE_MIB={MODEL_MINIMUM_FREE_MIB['unlimited-ocr']}",
                f"UNLIMITED_OCR_MAX_PAGES_PER_REQUEST={UNLIMITED_OCR_MAX_PAGES_PER_REQUEST}",
                f"UNLIMITED_OCR_MAX_RENDER_PIXELS={UNLIMITED_OCR_MAX_RENDER_PIXELS}",
                f"UNLIMITED_OCR_PDF_MAX_DIMENSION={UNLIMITED_OCR_PDF_MAX_DIMENSION}",
                f"UNLIMITED_OCR_SUPPORTED_BACKENDS={','.join(sorted(UNLIMITED_OCR_SUPPORTED_BACKENDS))}",
                f"UNLIMITED_OCR_SINGLE_IMAGE_MODE={UNLIMITED_OCR_SINGLE_IMAGE_MODE}",
                f"UNLIMITED_OCR_MULTI_IMAGE_MODE={UNLIMITED_OCR_MULTI_IMAGE_MODE}",
                f"UNLIMITED_OCR_MAX_TOKENS={UNLIMITED_OCR_MAX_TOKENS}",
                f"UNLIMITED_OCR_CONTEXT_LENGTH={UNLIMITED_OCR_CONTEXT_LENGTH}",
                f"UNLIMITED_OCR_SGLANG_MAX_TOKENS={UNLIMITED_OCR_SGLANG_MAX_TOKENS}",
                *compiled_code_cache("/root/.cache/huggingface/compiled-transformers"),
            ]),
            "User": "root",
            "ExposedPorts": {"8080/tcp": {}},
            "HostConfig": host_config(
                network_name=network_name,
                binds=[
                    bind_path(host_root, "unlimited_ocr_adapter.py", "/app/unlimited_ocr_adapter.py", readonly=True),
                    bind_path(host_root, "ocr_pages.py", "/app/ocr_pages.py", readonly=True),
                    bind_path(host_root, "model_cache_unlimited_ocr", "/root/.cache/huggingface"),
                ],
                port_bindings={"8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": UNLIMITED_OCR_API_PORT}]},
            ),
            "Healthcheck": healthcheck("curl -f http://localhost:8080/health || exit 1", 60),
        }
    if service_name == "unlimited-ocr-sglang":
        return {
            "Image": image,
            "Cmd": [
                "sh", "-c", SGLANG_LAUNCH, "sglang",
                "--model-path",
                UNLIMITED_OCR_MODEL_NAME,
                "--revision",
                UNLIMITED_OCR_MODEL_REVISION,
                "--served-model-name",
                UNLIMITED_OCR_SERVED_MODEL_NAME,
                "--chat-template", "unlimited-ocr",
                "--tokenizer-backend", "fastokens",
                "--mem-fraction-static",
                UNLIMITED_OCR_MEM_FRACTION_STATIC,
                "--context-length",
                UNLIMITED_OCR_CONTEXT_LENGTH,
                "--enable-custom-logit-processor",
                "--enable-streaming-session",
                "--allow-auto-truncate",
                "--disable-radix-cache",
                "--mm-preprocess-cache-size-mb", "0",
                # A finished document window retains one request slot for its
                # KV tail. A second slot is required to start the next window.
                "--max-running-requests", "2",
                "--max-prefill-tokens", "2048",
                "--cuda-graph-backend-decode", "full",
                "--cuda-graph-max-bs-decode", "2",
                "--cuda-graph-backend-prefill", "full",
                "--cuda-graph-max-bs-prefill", "2048",
                "--cuda-graph-bs-prefill", "1024", "2048",
                "--cuda-graph-config", '{"prefill":{"backend":"full","full_prefill_max_req":1}}',
                "--skip-server-warmup",
                "--host",
                "0.0.0.0",
                "--port",
                "10000",
            ],
            "Env": model_environment([
                "HF_HOME=/root/.cache/huggingface",
                f"HF_ENDPOINT={HF_ENDPOINT}",
                "SGLANG_UOCR_EANABLE_DOC_LIMIT=1",
                "SGLANG_UOCR_DOC_GUNDAM_PAGE_WINDOW=10",
                "SGLANG_UOCR_DOC_BASE_PAGE_WINDOW=10",
                "SGLANG_UOCR_MAX_PAGE_TOKENS=20000",
                "SGLANG_OPT_UOCR_SAM_REL_POS_BIAS_MB=64",
                "SGLANG_UOCR_SHM_WRAP_MODEL_DATA=1",
                "SGLANG_UOCR_SHM_WRAP_MIN_MB=1",
                "SGLANG_VLM_CACHE_SIZE_MB=0",
                "SGLANG_UOCR_GRAPH_METADATA_REFRESH=1",
                "SGLANG_UOCR_GRAPH_METADATA_INPUTS=1",
                "SGLANG_ENABLE_HEALTH_ENDPOINT_GENERATION=0",
                "PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True",
                *compiled_code_cache("/root/.cache/huggingface/compiled-sglang"),
            ]),
            "User": "root",
            "ExposedPorts": {"10000/tcp": {}},
            "HostConfig": host_config(
                network_name=network_name,
                binds=[bind_path(host_root, "model_cache_unlimited_ocr", "/root/.cache/huggingface")],
                shm_size=34_359_738_368,
            ),
            "Healthcheck": healthcheck("curl -f http://localhost:10000/ready || exit 1", 900),
        }
    if service_name == "ovisocr2-api":
        return {
            "Image": image,
            "Cmd": ["uvicorn", "ovisocr2_adapter:app", "--host", "0.0.0.0", "--port", "8080"],
            "Env": model_environment([
                "HF_HOME=/root/.cache/huggingface",
                f"HF_ENDPOINT={HF_ENDPOINT}",
                "VLLM_USE_FLASHINFER_SAMPLER=0",
                f"OVISOCR2_MODEL_NAME={OVISOCR2_MODEL_NAME}",
                f"OVISOCR2_MODEL_REVISION={OVISOCR2_MODEL_REVISION}",
                f"OVISOCR3_OUTPUT_FORMAT={OVISOCR3_OUTPUT_FORMAT}",
                f"OVISOCR3_BACKEND={ovis_env('BACKEND', '')}",
                f"OVISOCR3_TRANSFORMERS_DTYPE={ovis_env('TRANSFORMERS_DTYPE', '')}",
                f"OVISOCR3_TRANSFORMERS_DEVICE={ovis_env('TRANSFORMERS_DEVICE', 'auto')}",
                f"OVISOCR3_MAX_PIXELS={ovis_env('MAX_PIXELS', '')}",
                f"OVISOCR3_MIN_PIXELS={ovis_env('MIN_PIXELS', '200704')}",
                f"OVISOCR3_MAX_RENDER_PIXELS={ovis_env('MAX_RENDER_PIXELS', '60000000')}",
                f"OVISOCR3_RELEASE_CUDA_CACHE={ovis_env('RELEASE_CUDA_CACHE', '')}",
                f"OVISOCR3_DOCUMENT_TOOL_MAX_TOKENS={ovis_env('DOCUMENT_TOOL_MAX_TOKENS', '2048')}",
                f"OVISOCR3_ATTENTION_IMPLEMENTATION={ovis_env('ATTENTION_IMPLEMENTATION', '')}",
                f"OVISOCR2_KV_CACHE_MEMORY_MB={OVISOCR2_KV_CACHE_MEMORY_MB}",
                f"OVISOCR2_STARTUP_MEMORY_FRACTION={OVISOCR2_STARTUP_MEMORY_FRACTION}",
                f"OVISOCR2_MAX_MODEL_LEN={OVISOCR2_MAX_MODEL_LEN}",
                f"OVISOCR2_MAX_NUM_SEQS={OVISOCR2_MAX_NUM_SEQS}",
                f"OVISOCR2_MAX_TOKENS={OVISOCR2_MAX_TOKENS}",
                f"OVISOCR2_PDF_DPI={OVISOCR2_PDF_DPI}",
                f"OVISOCR2_MAX_PAGES_PER_REQUEST={OVISOCR2_MAX_PAGES_PER_REQUEST}",
                f"OVISOCR3_MAX_DOCUMENT_PAGES={ovis_env('MAX_DOCUMENT_PAGES', '400')}",
                f"OVISOCR2_GDN_PREFILL_BACKEND={OVISOCR2_GDN_PREFILL_BACKEND}",
                *compiled_code_cache("/root/.cache/vllm", "/root/.cache/vllm"),
            ]),
            "User": "root",
            "ExposedPorts": {"8080/tcp": {}},
            "HostConfig": host_config(
                network_name=network_name,
                binds=[
                    bind_path(host_root, "model_cache_ovisocr3", "/root/.cache/huggingface"),
                    bind_path(host_root, "model_cache_ovisocr3_vllm", "/root/.cache/vllm"),
                ],
                port_bindings={"8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": OVISOCR2_API_PORT}]},
                shm_size=17_179_869_184,
            ),
            "Healthcheck": healthcheck("curl -f http://localhost:8080/health || exit 1", 900),
        }
    if service_name == "hpd-parsing-server":
        return {
            "Image": image,
            "User": "root",
            "Entrypoint": ["/bin/bash"],
            "Cmd": ["/home/hpd/start-pandocr.sh"],
            "Env": model_environment([
                "HF_HOME=/home/hpd/.cache/huggingface",
                f"HF_ENDPOINT={HF_ENDPOINT}",
                "MAX_PATCHES_WITH_RESIZE=true",
                f"HPD_PARSING_MODEL_NAME={HPD_PARSING_MODEL_NAME}",
                f"HPD_PARSING_MODEL_REVISION={os.getenv('HPD_PARSING_MODEL_REVISION', '91de80054c23ab4238e3d7073fa2b83c2a7e301e')}",
                f"HPD_PARSING_SERVED_MODEL_NAME={HPD_PARSING_SERVED_MODEL_NAME}",
                f"HPD_PARSING_MAX_MODEL_LEN={HPD_PARSING_MAX_MODEL_LEN}",
                f"HPD_PARSING_GPU_MEMORY_UTILIZATION={HPD_PARSING_GPU_MEMORY_UTILIZATION}",
                f"HPD_PARSING_GPU_MEMORY_TARGET_MIB={HPD_PARSING_GPU_MEMORY_TARGET_MIB}",
                *compiled_code_cache("/home/hpd/.cache/huggingface/compiled"),
            ]),
            "ExposedPorts": {"8118/tcp": {}},
            "HostConfig": host_config(
                network_name=network_name,
                binds=[
                    bind_path(host_root, "model_cache_hpd_parsing", "/home/hpd/.cache/huggingface"),
                    bind_path(host_root, "start-hpd-parsing.sh", "/home/hpd/start-pandocr.sh", readonly=True),
                ],
                shm_size=34_359_738_368,
            ),
            "Healthcheck": healthcheck(
                "python -c \"import urllib.request; urllib.request.urlopen('http://localhost:8118/health')\" || exit 1",
                900,
            ),
        }
    if service_name == "hpd-parsing-api":
        return {
            "Image": image,
            "Cmd": ["uvicorn", "hpd_parsing_adapter:app", "--host", "0.0.0.0", "--port", "8080"],
            "Env": [
                "HPD_PARSING_SERVER_URL=http://hpd-parsing-server:8118",
                f"HPD_PARSING_SERVED_MODEL_NAME={HPD_PARSING_SERVED_MODEL_NAME}",
                f"HPD_PARSING_MAX_TOKENS={HPD_PARSING_MAX_TOKENS}",
                f"HPD_PARSING_PDF_DPI={HPD_PARSING_PDF_DPI}",
                f"HPD_PARSING_MAX_PAGES_PER_REQUEST={HPD_PARSING_MAX_PAGES_PER_REQUEST}",
                f"HPD_PARSING_MAX_RENDER_PIXELS={os.getenv('HPD_PARSING_MAX_RENDER_PIXELS', '60000000')}",
                f"HPD_PARSING_MAX_PAGE_EDGE={os.getenv('HPD_PARSING_MAX_PAGE_EDGE', '4096')}",
                f"HPD_PARSING_MAX_CONCURRENCY={HPD_PARSING_MAX_CONCURRENCY}",
                f"HPD_PARSING_REQUEST_TIMEOUT={HPD_PARSING_REQUEST_TIMEOUT}",
            ],
            "ExposedPorts": {"8080/tcp": {}},
            "HostConfig": host_config(
                network_name=network_name,
                binds=[],
                gpu=False,
                port_bindings={"8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": HPD_PARSING_API_PORT}]},
            ),
            "Healthcheck": healthcheck(
                "python -c \"import urllib.request; urllib.request.urlopen('http://localhost:8080/health')\" || exit 1",
                30,
            ),
        }
    if service_name == "navidc-ocr-api":
        return {
            "Image": image,
            "Cmd": ["uvicorn", "navidc_ocr_adapter:app", "--host", "0.0.0.0", "--port", "8080"],
            "Env": model_environment([
                "HF_HOME=/root/.cache/huggingface",
                f"HF_ENDPOINT={HF_ENDPOINT}",
                f"NAVIDC_OCR_MODEL_NAME={NAVIDC_OCR_MODEL_NAME}",
                f"NAVIDC_OCR_MODEL_REVISION={NAVIDC_OCR_MODEL_REVISION}",
                f"NAVIDC_OCR_SOURCE_REVISION={NAVIDC_OCR_SOURCE_REVISION}",
                f"NAVIDC_OCR_DTYPE={NAVIDC_OCR_DTYPE}",
                f"NAVIDC_OCR_BACKEND={NAVIDC_OCR_BACKEND}",
                f"NAVIDC_OCR_MAX_TOKENS={NAVIDC_OCR_MAX_TOKENS}",
                f"NAVIDC_OCR_PDF_DPI={NAVIDC_OCR_PDF_DPI}",
                f"NAVIDC_OCR_MAX_PAGES_PER_REQUEST={NAVIDC_OCR_MAX_PAGES_PER_REQUEST}",
                f"NAVIDC_OCR_MAX_RENDER_PIXELS={NAVIDC_OCR_MAX_RENDER_PIXELS}",
                f"NAVIDC_OCR_MAX_IMAGE_EDGE={os.getenv('NAVIDC_OCR_MAX_IMAGE_EDGE', '8000')}",
                f"NAVIDC_OCR_MAX_CONCURRENCY={os.getenv('NAVIDC_OCR_MAX_CONCURRENCY', '8')}",
                f"NAVIDC_OCR_MAX_MODEL_LEN={os.getenv('NAVIDC_OCR_MAX_MODEL_LEN', '32768')}",
                f"NAVIDC_OCR_GPU_MEMORY_UTILIZATION={NAVIDC_OCR_GPU_MEMORY_UTILIZATION}",
                f"NAVIDC_OCR_LAYOUT_MODE={os.getenv('NAVIDC_OCR_LAYOUT_MODE', 'Detection')}",
                *compiled_code_cache("/root/.cache/huggingface/compiled"),
            ]),
            "User": "root",
            "ExposedPorts": {"8080/tcp": {}},
            "HostConfig": host_config(
                network_name=network_name,
                binds=[bind_path(host_root, "model_cache_navidc_ocr", "/root/.cache/huggingface")],
                port_bindings={"8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": NAVIDC_OCR_API_PORT}]},
                shm_size=17_179_869_184,
            ),
            "Healthcheck": healthcheck("curl -f http://localhost:8080/health || exit 1", 900),
        }
    raise ValueError(f"Unknown deploy service: {service_name}")


async def prepare_service_image(service_name: str) -> None:
    if image_is_published(service_name):
        await docker_pull_image(docker_image_name_for(service_name))
    else:
        await docker_build_image(service_name)


async def runtime_service_payload(service_name: str) -> tuple[dict, str]:
    """Container settings for a service and the id of the network it belongs to."""
    network_name, network_id = await docker_network()
    if not gpu_preflight_cache.get("seen"):
        await probe_gpu_preflight()
    payload = container_payload_for(service_name, host_root=await docker_host_repo_root(), network_name=network_name)
    return {**payload, "Labels": await compose_labels(service_name)}, network_id


async def ensure_runtime_service_created(service_name: str) -> None:
    await prepare_service_image(service_name)
    payload, network_id = await runtime_service_payload(service_name)
    await docker_create_container(service_name, payload, network_id=network_id)




def services_for_model_deploy(model_id: str, backend: str | None = None) -> list[str]:
    if model_id == "paddleocr-vl-1.8":
        return ["paddleocr-vlm-server", "paddleocr-vl-api"]
    if model_id == "pp-ocrv6":
        return ["paddleocr-ocr-api"]
    if model_id == "unlimited-ocr":
        services = ["unlimited-ocr-api"]
        if normalize_unlimited_ocr_backend(backend, unlimited_ocr_runtime_backend) == "sglang":
            services.insert(0, "unlimited-ocr-sglang")
        return services
    if model_id == "ovisocr2":
        return ["ovisocr2-api"]
    if model_id == "hpd-parsing":
        return ["hpd-parsing-server", "hpd-parsing-api"]
    if model_id == "navidc-ocr":
        return ["navidc-ocr-api"]
    raise ValueError(f"Unknown model id: {model_id}")


async def ensure_model_runtime_created(model_id: str, backend: str | None = None) -> None:
    for service_name in services_for_model_deploy(model_id, backend):
        await ensure_runtime_service_created(service_name)




def container_image_changed(container: dict, expected: str | None) -> bool:
    current = container.get("image")
    if not current or not expected:
        return False
    # Docker may drop the tag from a reference pinned by digest.
    return current.rsplit("@", 1)[-1] != expected.rsplit("@", 1)[-1]






async def fetch_http_health(url: str) -> tuple[bool, dict]:
    try:
        async with internal_client(3.0) as client:
            response = await client.get(url)
        data = {}
        try:
            parsed = response.json()
            if isinstance(parsed, dict):
                data = parsed
        except Exception:
            data = {}
        return 200 <= response.status_code < 300, data
    except Exception:
        return False, {}


def model_health_ready_state(model_id: str, health_ok: bool, health_data: dict) -> tuple[bool, str]:
    if model_id == 'ovisocr2' and health_data.get('model') in ('ATH-MaaS/OvisOCR2','AIDC-AI/OvisOCR2'):
        return False, 'generation-mismatch'
    if not health_ok:
        return False, "unknown"
    if model_id == "unlimited-ocr":
        if unlimited_ocr_runtime_backend == "sglang":
            sglang = health_data.get("sglang") if isinstance(health_data.get("sglang"), dict) else {}
            return (True, "ready") if sglang.get("ready") else (False, "starting")

        transformers = health_data.get("transformers") if isinstance(health_data.get("transformers"), dict) else health_data
        if transformers.get("modelError"):
            return False, "error"
        if transformers.get("preloadEnabled"):
            if transformers.get("modelLoaded"):
                return True, "ready"
            if transformers.get("modelLoading"):
                return False, "warming"
            return False, "starting"
    return True, "ready"


async def enrich_unlimited_ocr_runtime_status(model_id: str, status: dict) -> dict:
    if model_id != "unlimited-ocr":
        return status
    status["unlimitedOcrBackend"] = unlimited_ocr_runtime_backend
    status["unlimitedOcrSupportedBackends"] = sorted(UNLIMITED_OCR_SUPPORTED_BACKENDS)
    if model_control_available():
        sglang_container = await inspect_container("unlimited-ocr-sglang")
        status["sglangContainer"] = sglang_container
        # The SGLang worker is intentionally not part of the adapter's required
        # container list because the Transformers backend does not need it.  It
        # still represents a running Unlimited-OCR-2 runtime and must not be
        # hidden if the adapter stopped unexpectedly.
        if sglang_container.get("running") and not status.get("running"):
            status["running"] = True
            status["ready"] = False
            status["state"] = "partial"
    return status


async def model_runtime_status(model_id: str) -> dict:
    if ENGINE_SETTINGS:
        if model_id not in EXTERNAL_ENGINES:
            raise HTTPException(400, "Unknown external engine")
        return await engine_status(EXTERNAL_ENGINES[model_id])
    if MODEL_CONTROL_MODE == "remote":
        payload = await controller_api_request("GET", "/model-runtime")
        status = (payload.get("models") or {}).get(model_id)
        if not isinstance(status, dict):
            raise HTTPException(status_code=502, detail=f"Model controller omitted runtime state for {model_id}")
        return status
    config = MODEL_RUNTIME_CONFIG[model_id]
    containers = [await inspect_container(name) for name in config["containers"]]
    if not model_control_available():
        health_ok, health_data = await fetch_http_health(config["health_url"])
        ready, health_state = model_health_ready_state(model_id, health_ok, health_data)
        return await enrich_unlimited_ocr_runtime_status(model_id, {
            "id": model_id,
            "containers": containers,
            "running": health_ok,
            "ready": ready,
            "state": health_state if health_ok else "unknown",
            "healthUrl": config["health_url"],
            "health": health_data,
        })

    any_running = any(container["running"] for container in containers)
    all_running = all(container["running"] for container in containers)
    any_missing = any(not container["exists"] for container in containers)
    health_ok, health_data = await fetch_http_health(config["health_url"]) if all_running else (False, {})
    ready, health_state = model_health_ready_state(model_id, health_ok, health_data)
    if model_id == "paddleocr-vl-1.8" and any(
        container_image_changed(container, docker_image_name_for(name))
        for name, container in zip(config["containers"], containers, strict=True)
    ):
        ready, health_state = False, "generation-mismatch"

    # The API container can be healthy while the model server behind it is not.
    server_health = {container.get("health") for container in containers[:-1]}
    if any_missing:
        state = "missing"
    elif any(container.get("state") == "restarting" and container.get("restartCount", 0) >= 3 for container in containers):
        ready, state = False, "error"
    elif all_running and server_health & {"starting", "unhealthy"}:
        ready, state = False, "starting" if "starting" in server_health else "unhealthy"
    elif health_ok:
        state = health_state
    elif any_running:
        state = "starting" if all_running else "partial"
    else:
        state = "stopped"

    return await enrich_unlimited_ocr_runtime_status(model_id, {
        "id": model_id,
        "containers": containers,
        "running": any_running,
        "ready": ready if all_running else False,
        "state": state,
        "healthUrl": config["health_url"],
        "health": health_data,
    })


async def runtime_exclusivity_snapshot(statuses: dict[str, dict] | None = None) -> dict:
    """Return logical running/ready models, including disabled residual containers."""
    resolved_statuses = statuses
    if resolved_statuses is None:
        resolved_statuses = {
            model_id: await model_runtime_status(model_id)
            for model_id in MODEL_RUNTIME_CONFIG
        }

    running_model_ids = [
        model_id
        for model_id, status in resolved_statuses.items()
        if isinstance(status, dict) and status.get("running")
    ]
    ready_model_ids = [
        model_id
        for model_id, status in resolved_statuses.items()
        if isinstance(status, dict) and status.get("ready")
    ]

    # model_runtime_status already covers enabled groups.  Inspect only static
    # groups omitted from the current catalog so old deployments cannot evade
    # the logical-model exclusivity invariant.
    if model_control_available():
        for model_id in MODEL_RUNTIME_CONTAINER_GROUPS:
            if model_id in resolved_statuses:
                continue
            for container_name in model_runtime_container_names(model_id):
                if (await inspect_container(container_name)).get("running"):
                    running_model_ids.append(model_id)
                    break

    return {
        "runningModelIds": running_model_ids,
        "readyModelIds": ready_model_ids,
        "exclusivityViolation": MODELS_SHARE_ONE_GPU and (len(running_model_ids) > 1 or len(ready_model_ids) > 1),
    }


async def build_model_runtime_payload() -> dict:
    if ENGINE_SETTINGS:
        statuses = await asyncio.gather(*(engine_status(engine) for engine in ENGINE_SETTINGS.engines))
        ready_ids = [status["id"] for status in statuses if status["ready"]]
        return {
            "controlMode": "api", "controlAvailable": False, "activeModelId": None,
            "defaultModelId": ENGINE_SETTINGS.default, "operation": {"state": "idle"},
            "ocrActiveCount": ocr_active_count, "maxConcurrentOcr": MAX_CONCURRENT_OCR,
            "runningModelIds": ready_ids, "readyModelIds": ready_ids,
            "exclusivityViolation": False, "gpuPreflight": None,
            "models": {status["id"]: status for status in statuses},
        }
    if MODEL_CONTROL_MODE == "remote":
        payload = await controller_api_request("GET", "/model-runtime")
        payload["controlMode"] = "remote"
        models = payload.get("models") if isinstance(payload.get("models"), dict) else {}
        payload.setdefault(
            "readyModelIds",
            [model_id for model_id, status in models.items() if isinstance(status, dict) and status.get("ready")],
        )
        payload.setdefault(
            "runningModelIds",
            [model_id for model_id, status in models.items() if isinstance(status, dict) and status.get("running")],
        )
        payload.setdefault(
            "exclusivityViolation",
            len(payload["runningModelIds"]) > 1 or len(payload["readyModelIds"]) > 1,
        )
        controller_lease_count = int(payload.get("controllerOcrLeaseCount") or 0)
        payload["controllerOcrLeaseCount"] = controller_lease_count
        payload["ocrActiveCount"] = max(ocr_active_count, controller_lease_count)
        payload["maxConcurrentOcr"] = MAX_CONCURRENT_OCR
        return payload
    models = {
        model_id: await model_runtime_status(model_id)
        for model_id in MODEL_RUNTIME_CONFIG
    }
    exclusivity = await runtime_exclusivity_snapshot(models)
    ready_models = exclusivity["readyModelIds"]
    running_models = exclusivity["runningModelIds"]
    active_model = ready_models[0] if ready_models else (running_models[0] if running_models else None)
    controller_lease_count = controller_ocr_lease_count()
    control_available = model_control_available()
    gpu_preflight = (
        await probe_gpu_preflight(active_model or DEFAULT_RUNTIME_MODEL_ID)
        if control_available
        else None
    )
    return {
        "controlMode": MODEL_CONTROL_MODE,
        "controlAvailable": control_available,
        "activeModelId": active_model,
        "defaultModelId": DEFAULT_RUNTIME_MODEL_ID,
        "unlimitedOcrBackend": unlimited_ocr_runtime_backend,
        "unlimitedOcrSupportedBackends": sorted(UNLIMITED_OCR_SUPPORTED_BACKENDS),
        "operation": dict(model_runtime_operation),
        "ocrActiveCount": ocr_active_count + controller_lease_count,
        "controllerOcrLeaseCount": controller_lease_count,
        "controllerOcrLeaseStore": controller_ocr_lease_store_status(),
        "maxConcurrentOcr": MAX_CONCURRENT_OCR,
        "runningModelIds": running_models,
        "readyModelIds": ready_models,
        "exclusivityViolation": exclusivity["exclusivityViolation"],
        "gpuPreflight": gpu_preflight,
        "models": models,
    }


def add_model_runtime_warning(message: str) -> None:
    model_runtime_operation["warning"] = "\n".join(filter(None, [model_runtime_operation.get("warning"), message]))


def set_model_runtime_operation(state: str, message: str = "", target_model_id: str | None = None) -> None:
    now = time.time()
    if target_model_id:
        model_runtime_operation["targetModelId"] = target_model_id
    model_runtime_operation["state"] = state
    model_runtime_operation["message"] = message
    model_runtime_operation["updatedAt"] = now
    model_runtime_operation["progress"] = None
    if state == "switching":
        model_runtime_operation["startedAt"] = now
        model_runtime_operation["diagnostics"] = None
        model_runtime_operation["warning"] = None


def controller_ocr_lease_store_status() -> dict:
    if not CONTROLLER_OCR_LEASE_STORE_ENABLED:
        state = "disabled"
    elif not controller_ocr_lease_store_loaded:
        state = "error" if controller_ocr_lease_store_error else "not-loaded"
    elif controller_ocr_lease_store_error:
        state = "error"
    else:
        state = "ready"
    return {
        "enabled": CONTROLLER_OCR_LEASE_STORE_ENABLED,
        "state": state,
        "healthy": state in {"disabled", "ready"},
        "error": controller_ocr_lease_store_error,
    }


def _reject_duplicate_controller_lease_json_keys(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key in lease store: {key!r}")
        result[key] = value
    return result


def _validate_controller_ocr_lease(lease_id: str, raw_lease: object) -> dict:
    if not isinstance(lease_id, str) or not lease_id:
        raise ValueError("lease id must be a non-empty string")
    if not isinstance(raw_lease, dict):
        raise ValueError(f"lease {lease_id!r} must be an object")
    if raw_lease.get("leaseId") != lease_id:
        raise ValueError(f"lease {lease_id!r} has a mismatched leaseId")
    model_id = raw_lease.get("modelId")
    if not isinstance(model_id, str) or not model_id:
        raise ValueError(f"lease {lease_id!r} has an invalid modelId")

    created_at = raw_lease.get("createdAt")
    if (
        isinstance(created_at, bool)
        or not isinstance(created_at, (int, float))
        or not math.isfinite(float(created_at))
    ):
        raise ValueError(f"lease {lease_id!r} has an invalid createdAt")
    expires_at = raw_lease.get("expiresAt")
    if expires_at is not None and (
        isinstance(expires_at, bool)
        or not isinstance(expires_at, (int, float))
        or not math.isfinite(float(expires_at))
    ):
        raise ValueError(f"lease {lease_id!r} has an invalid expiresAt")
    if expires_at is not None and float(expires_at) < float(created_at):
        raise ValueError(f"lease {lease_id!r} expires before it was created")

    return {
        "leaseId": lease_id,
        "modelId": model_id,
        "createdAt": float(created_at),
        "expiresAt": float(expires_at) if expires_at is not None else None,
    }


def _controller_ocr_lease_store_payload(leases: dict[str, dict]) -> dict:
    return {
        "version": CONTROLLER_OCR_LEASE_STORE_VERSION,
        "leases": {lease_id: dict(lease) for lease_id, lease in leases.items()},
    }


def _persist_controller_ocr_leases(leases: dict[str, dict]) -> None:
    """Durably replace the controller-only lease snapshot before publishing it in memory."""
    global controller_ocr_lease_store_error
    if not CONTROLLER_OCR_LEASE_STORE_ENABLED:
        return
    if not controller_ocr_lease_store_loaded:
        raise RuntimeError("controller OCR lease store was not loaded successfully")

    path = CONTROLLER_OCR_LEASE_STORE_FILE
    temp_path = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            _controller_ocr_lease_store_payload(leases),
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        with temp_path.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        if os.name != "nt":
            with contextlib.suppress(OSError):
                os.chmod(temp_path, 0o600)
        os.replace(temp_path, path)
        controller_ocr_lease_store_error = None
    except Exception as error:
        controller_ocr_lease_store_error = (
            f"Failed to persist controller OCR leases: {type(error).__name__}: {error}"
        )
        with contextlib.suppress(OSError):
            temp_path.unlink()
        raise


def _commit_controller_ocr_leases(leases: dict[str, dict]) -> None:
    next_leases = {lease_id: dict(lease) for lease_id, lease in leases.items()}
    _persist_controller_ocr_leases(next_leases)
    controller_ocr_leases.clear()
    controller_ocr_leases.update(next_leases)


def load_controller_ocr_leases() -> bool:
    """Restore controller leases before any startup model scheduling is allowed."""
    global controller_ocr_lease_store_error, controller_ocr_lease_store_loaded
    if not CONTROLLER_OCR_LEASE_STORE_ENABLED:
        controller_ocr_lease_store_loaded = True
        controller_ocr_lease_store_error = None
        return True

    try:
        if CONTROLLER_OCR_LEASE_STORE_FILE.exists():
            raw_store = json.loads(
                CONTROLLER_OCR_LEASE_STORE_FILE.read_text(encoding="utf-8-sig"),
                object_pairs_hook=_reject_duplicate_controller_lease_json_keys,
            )
            if not isinstance(raw_store, dict):
                raise ValueError("lease store root must be an object")
            if (
                isinstance(raw_store.get("version"), bool)
                or raw_store.get("version") != CONTROLLER_OCR_LEASE_STORE_VERSION
            ):
                raise ValueError("unsupported controller OCR lease store version")
            raw_leases = raw_store.get("leases")
            if not isinstance(raw_leases, dict):
                raise ValueError("lease store leases must be an object")
            restored = {
                lease_id: _validate_controller_ocr_lease(lease_id, raw_lease)
                for lease_id, raw_lease in raw_leases.items()
            }
        else:
            restored = {}
    except Exception as error:
        controller_ocr_lease_store_loaded = False
        controller_ocr_lease_store_error = (
            f"Failed to load controller OCR leases: {type(error).__name__}: {error}"
        )
        logger.error(
            "Controller OCR lease store is unavailable; model operations remain fail-closed: %s",
            CONTROLLER_OCR_LEASE_STORE_FILE,
            exc_info=True,
        )
        return False

    controller_ocr_leases.clear()
    controller_ocr_leases.update(restored)
    controller_ocr_lease_store_loaded = True
    controller_ocr_lease_store_error = None
    if not prune_controller_ocr_leases():
        return False
    logger.info("Restored %d controller OCR lease(s)", len(controller_ocr_leases))
    return True


def require_controller_ocr_lease_store_ready() -> None:
    if CONTROLLER_OCR_LEASE_STORE_ENABLED and not controller_ocr_lease_store_loaded:
        detail = controller_ocr_lease_store_error or "Controller OCR lease store is not loaded"
        raise HTTPException(
            status_code=503,
            detail=f"{detail}. Model operations are fail-closed until the store is repaired.",
        )


def prune_controller_ocr_leases(now: float | None = None) -> bool:
    if CONTROLLER_OCR_LEASE_STORE_ENABLED and not controller_ocr_lease_store_loaded:
        return False
    current = time.time() if now is None else now
    expired = [
        lease_id
        for lease_id, lease in controller_ocr_leases.items()
        if lease.get("expiresAt") is not None and float(lease["expiresAt"]) <= current
    ]
    if not expired:
        return True
    next_leases = {
        lease_id: lease
        for lease_id, lease in controller_ocr_leases.items()
        if lease_id not in expired
    }
    try:
        _commit_controller_ocr_leases(next_leases)
    except Exception:
        logger.exception(
            "Failed to persist pruning of %d expired controller OCR lease(s); retaining them fail-closed",
            len(expired),
        )
        return False
    logger.warning("Expired %d stale controller OCR lease(s)", len(expired))
    return True


def controller_ocr_lease_count() -> int:
    prune_controller_ocr_leases()
    return len(controller_ocr_leases)


async def acquire_controller_ocr_lease(model_id: str) -> dict:
    """Atomically reserve the active model against controller switches."""
    if model_id not in MODEL_RUNTIME_CONFIG:
        raise HTTPException(status_code=400, detail="Unknown model id")

    if model_runtime_task and not model_runtime_task.done():
        # The switch holds the lock until it ends. Say so at once instead of waiting.
        raise HTTPException(status_code=409, detail="Model runtime is switching. Wait before starting OCR.")
    async with model_runtime_lock:
        require_controller_ocr_lease_store_ready()
        if not prune_controller_ocr_leases():
            raise HTTPException(
                status_code=503,
                detail="Controller OCR lease cleanup could not be persisted; OCR remains fail-closed.",
            )
        if model_runtime_task and not model_runtime_task.done():
            raise HTTPException(status_code=409, detail="Model runtime is switching. Wait before starting OCR.")
        if model_runtime_operation.get("state") == "switching":
            raise HTTPException(status_code=409, detail="Model runtime is switching. Wait before starting OCR.")
        leased_model_ids = {str(lease.get("modelId") or "") for lease in controller_ocr_leases.values()}
        if leased_model_ids and leased_model_ids != {model_id}:
            raise HTTPException(status_code=409, detail="Another model has active OCR work.")
        if len(controller_ocr_leases) >= MAX_CONCURRENT_OCR:
            raise HTTPException(status_code=429, detail="The controller OCR concurrency limit is reached.")

        statuses = {
            runtime_model_id: await model_runtime_status(runtime_model_id)
            for runtime_model_id in MODEL_RUNTIME_CONFIG
        }
        exclusivity = await runtime_exclusivity_snapshot(statuses)
        if exclusivity["exclusivityViolation"]:
            running = ", ".join(exclusivity["runningModelIds"]) or "none"
            ready = ", ".join(exclusivity["readyModelIds"]) or "none"
            raise HTTPException(
                status_code=409,
                detail=f"Model exclusivity violation: running={running}; ready={ready}",
            )
        status = statuses[model_id]
        if not status.get("ready"):
            raise HTTPException(status_code=503, detail=f"{model_id} is not ready")
        if exclusivity["runningModelIds"] != [model_id] or exclusivity["readyModelIds"] != [model_id]:
            raise HTTPException(
                status_code=503,
                detail=f"{model_id} is not the unique running and ready model",
            )

        lease_id = uuid.uuid4().hex
        created_at = time.time()
        expires_at = (
            created_at + CONTROLLER_OCR_LEASE_TTL_SECONDS
            if CONTROLLER_OCR_LEASE_TTL_SECONDS > 0
            else None
        )
        lease = {
            "leaseId": lease_id,
            "modelId": model_id,
            "createdAt": created_at,
            "expiresAt": expires_at,
        }
        next_leases = dict(controller_ocr_leases)
        next_leases[lease_id] = lease
        try:
            _commit_controller_ocr_leases(next_leases)
        except Exception as error:
            logger.exception("Failed to persist controller OCR lease acquisition")
            raise HTTPException(
                status_code=503,
                detail="Controller OCR lease could not be persisted; OCR did not start.",
            ) from error
        return dict(lease)


async def release_controller_ocr_lease(lease_id: str) -> bool:
    # Without the lock that a switch holds for minutes. Nothing here waits, so
    # no other request can change the leases in between.
    require_controller_ocr_lease_store_ready()
    if not prune_controller_ocr_leases():
        raise HTTPException(
            status_code=503,
            detail="Controller OCR lease cleanup could not be persisted; release remains fail-closed.",
        )
    if lease_id not in controller_ocr_leases:
        return False
    next_leases = dict(controller_ocr_leases)
    next_leases.pop(lease_id)
    try:
        _commit_controller_ocr_leases(next_leases)
    except Exception as error:
        logger.exception("Failed to persist controller OCR lease release")
        raise HTTPException(
            status_code=503,
            detail="Controller OCR lease release could not be persisted; the lease remains active.",
        ) from error
    return True


async def reconcile_controller_ocr_leases(active_lease_ids: list[str]) -> int:
    """Drop leases the Web process no longer holds, for example after it was killed."""
    active = set(active_lease_ids)
    require_controller_ocr_lease_store_ready()
    kept = {
        lease_id: lease
        for lease_id, lease in controller_ocr_leases.items()
        if lease_id in active
    }
    released = len(controller_ocr_leases) - len(kept)
    if not released:
        return 0
    try:
        _commit_controller_ocr_leases(kept)
    except Exception as error:
        logger.exception("Failed to persist controller OCR lease reconciliation")
        raise HTTPException(
            status_code=503,
            detail="Controller OCR lease reconciliation could not be persisted; the leases remain active.",
        ) from error
    logger.warning("Released %d OCR lease(s) that the Web process no longer holds", released)
    return released


async def wait_model_ready(model_id: str, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = await model_runtime_status(model_id)
        if status["ready"]:
            return
        if status.get("state") == "error":
            health = status.get("health") or {}
            reason = (health.get("transformers") or health).get("modelError")
            raise RuntimeError(f"{model_id} could not load its model" + (f": {reason}" if reason else ""))
        await asyncio.sleep(3)
    raise TimeoutError(f"Timed out waiting for {model_id} to become ready")


async def wait_container_runtime_ready(container_name: str, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    restarts = exit_code = None
    while time.monotonic() < deadline:
        status = await inspect_container(container_name)
        if not status["exists"]:
            raise RuntimeError(f"Docker container {container_name} is missing. Run docker compose up --no-start first.")
        if status["running"] and status["health"] in {"healthy", "none"}:
            return
        count = int(status.get("restartCount") or 0)
        restarts = count if restarts is None else restarts
        # Docker keeps restarting a service that cannot start, and reports exit code 0 while it runs again.
        ended = status.get("state") in {"exited", "dead"}
        exit_code = status.get("exitCode") if ended else status.get("exitCode") or exit_code
        if ended or count - restarts >= 2:
            details = [f"exit code {exit_code}" if ended or exit_code else f"started {count - restarts + 1} times"]
            if status.get("outOfMemory"):
                details.append("out of memory")
            if status.get("error"):
                details.append(status["error"])
            raise RuntimeError(f"Docker container {container_name} stopped while starting ({', '.join(details)})")
        await asyncio.sleep(3)
    raise TimeoutError(f"Timed out waiting for Docker container {container_name} to become healthy")


def unlimited_ocr_adapter_base_url() -> str:
    return UNLIMITED_OCR_SERVICE_URL.rsplit("/", 1)[0]


async def call_unlimited_ocr_adapter_control(path: str, *, timeout: float | None = None) -> dict:
    control_timeout = timeout if timeout is not None else MODEL_SWITCH_TIMEOUT
    async with internal_client(control_timeout) as client:
        response = await client.post(f"{unlimited_ocr_adapter_base_url()}{path}")
    if response.status_code >= 400:
        raise RuntimeError(f"Unlimited-OCR-2 adapter control failed ({response.status_code}): {response.text}")
    try:
        data = response.json()
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


async def wait_unlimited_ocr_backend_ready(backend: str, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = await model_runtime_status("unlimited-ocr")
        if status.get("unlimitedOcrBackend") == backend:
            if status.get("ready"):
                return
            if status.get("state") == "error":
                raise RuntimeError(status.get("error") or f"Unlimited-OCR-2 {backend} backend could not be loaded")
        await asyncio.sleep(3)
    raise TimeoutError(f"Timed out waiting for Unlimited-OCR-2 {backend} backend to become ready")


async def wait_unlimited_ocr_adapter_http(timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        health_ok, _ = await fetch_http_health(unlimited_ocr_adapter_base_url() + "/health")
        if health_ok:
            return
        await asyncio.sleep(2)
    raise TimeoutError("Timed out waiting for Unlimited-OCR-2 adapter API")


async def ensure_unlimited_ocr_backend_runtime(
    backend: str,
    timeout: float,
    *,
    gpu_release_gate_passed: bool = False,
) -> None:
    await wait_unlimited_ocr_adapter_http(timeout)
    docker_control = model_control_available()
    if docker_control:
        # Backend changes can be requested independently of a logical-model
        # switch.  Refuse to start either Unlimited worker if any other model
        # group is resident, even when free VRAM would otherwise look adequate.
        await assert_non_target_model_containers_stopped("unlimited-ocr")
    if backend == "sglang":
        await call_unlimited_ocr_adapter_control("/backend/transformers/unload", timeout=min(180, timeout))
        if docker_control:
            await ensure_runtime_service_created("unlimited-ocr-sglang")
            # The Transformers unload happened after any outer model-switch
            # gate, so SGLang always needs fresh release evidence of its own.
            await wait_for_stable_gpu_release("unlimited-ocr", timeout=timeout)
            await docker_container_action("unlimited-ocr-sglang", "start")
            await wait_container_runtime_ready("unlimited-ocr-sglang", timeout)
        await wait_unlimited_ocr_backend_ready("sglang", timeout)
        return

    if docker_control:
        await docker_container_action("unlimited-ocr-sglang", "stop")
        await assert_containers_stopped_twice(
            [("unlimited-ocr:unlimited-ocr-sglang", "unlimited-ocr-sglang")],
            context="Unlimited-OCR-2 backend release check failed; SGLang is still running",
        )
        if not gpu_release_gate_passed:
            await wait_for_stable_gpu_release("unlimited-ocr", timeout=timeout)
    await call_unlimited_ocr_adapter_control("/backend/transformers/preload", timeout=timeout)
    await wait_unlimited_ocr_backend_ready("transformers", timeout)


def model_runtime_container_names(model_id: str) -> list[str]:
    names: list[str] = []
    for config in (
        MODEL_RUNTIME_CONFIG.get(model_id) or {},
        MODEL_RUNTIME_CONTAINER_GROUPS.get(model_id) or {},
    ):
        for key in ("containers", "stop_order", "start_order"):
            for name in config.get(key, []):
                if name not in names:
                    names.append(name)
    return names


def model_runtime_group_ids() -> list[str]:
    return list(dict.fromkeys([*MODEL_RUNTIME_CONTAINER_GROUPS, *MODEL_RUNTIME_CONFIG]))


def model_runtime_stop_order(model_id: str) -> list[str]:
    names: list[str] = []
    for config in (
        MODEL_RUNTIME_CONFIG.get(model_id) or {},
        MODEL_RUNTIME_CONTAINER_GROUPS.get(model_id) or {},
    ):
        for name in config.get("stop_order", []):
            if name not in names:
                names.append(name)
    return names or list(reversed(model_runtime_container_names(model_id)))


async def stop_non_target_model_containers(target_model_id: str) -> None:
    errors: list[str] = []
    for model_id in model_runtime_group_ids():
        if model_id == target_model_id:
            continue
        for container_name in model_runtime_stop_order(model_id):
            try:
                await docker_container_action(container_name, "stop")
            except Exception as stop_error:
                errors.append(f"{container_name}: {stop_error}")
                logger.exception("Failed to stop non-target model container %s", container_name)
    if errors:
        raise RuntimeError("Failed to stop all non-target model containers: " + "; ".join(errors))


async def assert_containers_stopped_twice(
    containers: list[tuple[str, str]],
    *,
    context: str,
) -> None:
    """Require two consecutive Docker inspect samples with Running=false."""
    if not containers:
        return
    for sample_index in range(2):
        running: list[str] = []
        for label, container_name in containers:
            status = await inspect_container(container_name)
            if status.get("running"):
                running.append(label)
        if running:
            raise RuntimeError(f"{context}: " + ", ".join(running))
        if sample_index == 0:
            await asyncio.sleep(GPU_RELEASE_SAMPLE_INTERVAL_SECONDS)


async def assert_non_target_model_containers_stopped(target_model_id: str) -> None:
    containers: list[tuple[str, str]] = []
    for model_id in model_runtime_group_ids():
        if model_id == target_model_id:
            continue
        for container_name in model_runtime_container_names(model_id):
            entry = (f"{model_id}:{container_name}", container_name)
            if entry not in containers:
                containers.append(entry)
    await assert_containers_stopped_twice(
        containers,
        context="Model exclusivity check failed; non-target containers are still running",
    )


async def assert_target_model_ready_and_exclusive(target_model_id: str) -> None:
    statuses = {
        model_id: await model_runtime_status(model_id)
        for model_id in MODEL_RUNTIME_CONFIG
    }
    exclusivity = await runtime_exclusivity_snapshot(statuses)
    running_model_ids = exclusivity["runningModelIds"]
    ready_model_ids = exclusivity["readyModelIds"]
    if running_model_ids != [target_model_id] or ready_model_ids != [target_model_id]:
        raise RuntimeError(
            f"Model switch verification failed for {target_model_id}; "
            f"running={','.join(running_model_ids) or 'none'}; "
            f"ready={','.join(ready_model_ids) or 'none'}"
        )


async def cleanup_model_runtime_containers(model_id: str) -> list[str]:
    """Best-effort fail-closed cleanup after a target startup failure."""
    errors: list[str] = []
    for container_name in model_runtime_stop_order(model_id):
        try:
            await docker_container_action(container_name, "stop")
        except Exception as cleanup_error:
            errors.append(f"{container_name}: {cleanup_error}")
            logger.exception("Failed to clean up model container %s", container_name)
    return errors


async def target_model_is_unique_running_and_ready(model_id: str) -> bool:
    """Return true only when an already-loaded target is the sole GPU runtime."""
    config = MODEL_RUNTIME_CONFIG.get(model_id) or {}
    if not config.get("containers") or not config.get("health_url"):
        return False
    statuses = {
        runtime_model_id: await model_runtime_status(runtime_model_id)
        for runtime_model_id in MODEL_RUNTIME_CONFIG
    }
    exclusivity = await runtime_exclusivity_snapshot(statuses)
    return (
        exclusivity.get("runningModelIds") == [model_id]
        and exclusivity.get("readyModelIds") == [model_id]
        and not exclusivity.get("exclusivityViolation")
    )


async def stop_target_model_containers_for_restart(model_id: str) -> None:
    """Fully release an unhealthy/partial target before its clean restart."""
    config = MODEL_RUNTIME_CONFIG.get(model_id) or {}
    if not config.get("containers"):
        return
    errors: list[str] = []
    for container_name in model_runtime_stop_order(model_id):
        try:
            await docker_container_action(container_name, "stop")
        except Exception as stop_error:
            errors.append(f"{container_name}: {stop_error}")
            logger.exception("Failed to stop target model container %s before restart", container_name)
    if errors:
        raise RuntimeError("Failed to stop target model for a clean restart: " + "; ".join(errors))

    await assert_containers_stopped_twice(
        [
            (f"{model_id}:{container_name}", container_name)
            for container_name in model_runtime_container_names(model_id)
        ],
        context="Target restart release check failed; target containers are still running",
    )


async def start_model_containers(model_id: str) -> None:
    """Start a model whose containers exist, after the GPU became free."""
    deadline = time.monotonic() + MODEL_SWITCH_TIMEOUT

    def remaining() -> float:
        return max(3, deadline - time.monotonic())

    # A partial or backend-mismatched target can itself retain VRAM. Stop and
    # double-inspect it before the release samples so the gate measures a
    # genuinely empty hand-off, then perform a clean start.
    await stop_target_model_containers_for_restart(model_id)
    if MODEL_RUNTIME_CONFIG[model_id].get("gpu_memory"):
        probed = (cached_gpu_preflight() or {}).get("status") == "ready"
        await ensure_model_gpu_compatible(model_id, refresh=not probed)
        await wait_for_stable_gpu_release(model_id, timeout=remaining())
    for container_name in MODEL_RUNTIME_CONFIG[model_id]["start_order"]:
        await docker_container_action(container_name, "start")
        await wait_container_runtime_ready(container_name, remaining())
    if model_id == "unlimited-ocr":
        await ensure_unlimited_ocr_backend_runtime(
            unlimited_ocr_runtime_backend, remaining(), gpu_release_gate_passed=True,
        )
    await wait_model_ready(model_id, remaining())
    await assert_non_target_model_containers_stopped(model_id)
    await assert_target_model_ready_and_exclusive(model_id)


async def restore_model_after_failed_switch(model_id: str, target_model_id: str, reason: str) -> str:
    """Bring back the model that worked before; returns what to tell the user."""
    set_model_runtime_operation("switching", f"{reason}; starting {model_id} again", target_model_id)
    try:
        await stop_non_target_model_containers(model_id)
        await assert_non_target_model_containers_stopped(model_id)
        await start_model_containers(model_id)
        return f"{model_id} is running again"
    except Exception as error:
        logger.exception("The previous model %s could not be started again", model_id)
        await cleanup_model_runtime_containers(model_id)
        return f"{model_id} could not be started again: {describe_error(error)}"


async def activate_model_runtime(model_id: str, *, backend: str | None = None, deploy: bool = False) -> bool:
    """Make one model the only user of the GPU.

    Everything that can fail without touching the running model comes first,
    and a switch that fails later brings that model back.
    """
    global unlimited_ocr_runtime_backend
    if model_id not in MODEL_RUNTIME_CONFIG:
        raise ValueError(f"Unknown model id: {model_id}")
    if not model_control_available():
        raise RuntimeError("Docker model control is not available")

    async with model_runtime_lock:
        set_model_runtime_operation("switching", f"{'Deploying' if deploy else 'Switching to'} {model_id}", model_id)
        began = time.time()
        previous_backend = unlimited_ocr_runtime_backend
        previous_model_id = None
        containers_touched = False
        try:
            # Whether a model is ready depends on the backend that is in use so far.
            snapshot = await runtime_exclusivity_snapshot()
            if backend:
                unlimited_ocr_runtime_backend = normalize_unlimited_ocr_backend(backend)
            services = services_for_model_deploy(model_id, unlimited_ocr_runtime_backend)
            if not deploy and not any([(await inspect_container(name)).get("exists") for name in services]):
                raise RuntimeError(f"{model_id} is not deployed yet")
            if snapshot["exclusivityViolation"]:
                # Two models share the GPU right now. Ending that comes first.
                containers_touched = True
                await stop_non_target_model_containers(model_id)
                await assert_non_target_model_containers_stopped(model_id)
            elif snapshot["readyModelIds"] and snapshot["runningModelIds"] == snapshot["readyModelIds"]:
                previous_model_id = snapshot["readyModelIds"][0]

            gpu_required = bool(MODEL_RUNTIME_CONFIG[model_id].get("gpu_memory"))
            if gpu_required and previous_model_id != model_id and await gpu_probe_image(model_id):
                await ensure_model_gpu_compatible(model_id)
            # Replacing an outdated container of the running model stops it.
            containers_touched = containers_touched or previous_model_id == model_id
            await ensure_model_runtime_created(model_id, unlimited_ocr_runtime_backend)
            model_runtime_operation["progress"] = None

            containers_touched = True
            await stop_non_target_model_containers(model_id)
            await assert_non_target_model_containers_stopped(model_id)
            # A request for the model that already runs must not compare free
            # VRAM against a model that is intentionally still loaded.
            if await target_model_is_unique_running_and_ready(model_id):
                await assert_target_model_ready_and_exclusive(model_id)
            else:
                await start_model_containers(model_id)
            if backend:
                save_runtime_settings({"unlimitedOcrBackend": unlimited_ocr_runtime_backend})
            set_model_runtime_operation("ready", f"{model_id} is ready", model_id)
            return True
        except Exception as err:
            logger.exception("Model runtime switch failed")
            message = describe_error(err)
            diagnostics = await model_failure_diagnostics(model_id, err, since=began)
            if containers_touched:
                cleanup_errors = await cleanup_model_runtime_containers(model_id)
                if cleanup_errors:
                    message += "; cleanup failed: " + "; ".join(cleanup_errors)
            backend_changed = unlimited_ocr_runtime_backend != previous_backend
            unlimited_ocr_runtime_backend = previous_backend
            # Starting the same model with the same settings would only fail again.
            if containers_touched and previous_model_id and (previous_model_id != model_id or backend_changed):
                if previous_model_id == model_id:
                    with contextlib.suppress(Exception):
                        await ensure_model_runtime_created(model_id, previous_backend)
                message += "; " + await restore_model_after_failed_switch(previous_model_id, model_id, message)
            set_model_runtime_operation("error", message, model_id)
            model_runtime_operation["diagnostics"] = diagnostics
            return False


def require_idle_model_runtime(action: str) -> None:
    require_controller_ocr_lease_store_ready()
    if ocr_active_count > 0 or controller_ocr_lease_count() > 0:
        raise HTTPException(status_code=409, detail=f"OCR is running. Wait for the active task before {action}.")
    if model_runtime_task and not model_runtime_task.done():
        raise HTTPException(status_code=409, detail="Model runtime is already busy. Wait for it to finish.")


async def schedule_model_runtime_activation(
    model_id: str, *, backend: str | None = None, deploy: bool = False, action: str = "switching models",
) -> None:
    global model_runtime_task
    if model_id not in MODEL_RUNTIME_CONFIG:
        raise HTTPException(status_code=400, detail="Unknown model id")
    if not model_control_available():
        raise HTTPException(status_code=503, detail="Docker model control is not available")
    # A switch holds the lock until it ends. Say so at once instead of waiting.
    require_idle_model_runtime(action)
    async with model_runtime_lock:
        require_idle_model_runtime(action)
        set_model_runtime_operation("switching", f"{'Deploying' if deploy else 'Switching to'} {model_id}", model_id)
        model_runtime_task = asyncio.create_task(activate_model_runtime(model_id, backend=backend, deploy=deploy))




async def schedule_model_runtime_deploy(model_id: str, backend: str | None = None) -> None:
    backend = normalize_unlimited_ocr_backend(backend) if backend and model_id == "unlimited-ocr" else None
    await schedule_model_runtime_activation(model_id, backend=backend, deploy=True, action="deploying models")




async def schedule_unlimited_ocr_backend_activation(backend: str) -> None:
    global unlimited_ocr_runtime_backend
    if not ENABLE_UNLIMITED_OCR:
        raise HTTPException(status_code=404, detail="Unlimited-OCR-2 is not enabled")
    resolved_backend = normalize_unlimited_ocr_backend(backend)
    require_idle_model_runtime("switching backends")
    async with model_runtime_lock:
        require_idle_model_runtime("switching backends")
        changed = unlimited_ocr_runtime_backend != resolved_backend
        running = changed and (await model_runtime_status("unlimited-ocr")).get("running")
        if not running or not model_control_available():
            # The next start of the model uses it.
            unlimited_ocr_runtime_backend = resolved_backend
            save_runtime_settings({"unlimitedOcrBackend": resolved_backend})
            return
    await schedule_model_runtime_deploy("unlimited-ocr", resolved_backend)


@asynccontextmanager
async def lifespan(_: FastAPI):
    await run_in_threadpool(remove_leftover_files)
    if model_control_available():
        await schedule_model_runtime_activation(DEFAULT_RUNTIME_MODEL_ID)
    if MODEL_CONTROL_MODE == "remote" and MODEL_CONTROLLER_URL:
        # This process holds no leases yet, so anything the controller still
        # remembers belongs to a Web process that was killed mid-request.
        schedule_controller_lease_reconcile()
    yield
    if _lease_reconcile_task:
        _lease_reconcile_task.cancel()


app = FastAPI(
    title="PaddleOCR Local WebUI",
    version=APP_VERSION,
    docs_url="/docs" if ENABLE_API_DOCS else None,
    redoc_url="/redoc" if ENABLE_API_DOCS else None,
    openapi_url="/api/openapi.json",
    lifespan=lifespan,
)

# Windows registry MIME mappings may classify .mjs as plain text, preventing
# both the app bootstrap and PDF.js from executing in standards-compliant browsers.
mimetypes.add_type('application/javascript', '.mjs')
app.mount("/static", StaticFiles(directory="static"), name="static")


SAFE_API_METHODS = {"GET", "HEAD", "OPTIONS"}
BROWSER_CODE_ASSET_PATHS = {
    "/static/app.js",
    "/static/bootstrap.mjs",
    "/static/i18n.js",
    "/static/index.html",
    "/static/style.css",
}


def normalize_origin(value: str) -> str:
    try:
        parsed = urlsplit(value.strip())
        host, port = parsed.hostname, parsed.port
    except ValueError:
        return ""
    if not parsed.scheme or not host:
        return ""
    scheme = parsed.scheme.lower()
    host = f"[{host}]" if ":" in host else host
    # Browsers leave out the default port, configuration files often do not.
    if port is None or (scheme, port) in (("http", 80), ("https", 443)):
        return f"{scheme}://{host}"
    return f"{scheme}://{host}:{port}"


def configured_origins_for_request(request: Request) -> set[str]:
    origins = {normalize_origin(origin) for origin in CORS_ORIGINS if origin != "*"}
    return {origin for origin in origins if origin}


def request_origin_is_allowed(request: Request) -> bool:
    if not ENFORCE_ORIGIN_CHECK or not request.scope["path"].startswith("/api/") or "*" in CORS_ORIGINS:
        return True
    origin = request.headers.get("origin")
    if origin and normalize_origin(origin) in configured_origins_for_request(request):
        return True
    if request.method in SAFE_API_METHODS:
        # Following a link to a document is fine. Another site must not embed it.
        return (request.headers.get("sec-fetch-site") != "cross-site"
                or request.headers.get("sec-fetch-mode") == "navigate" or bool(origin))
    return not origin and request.headers.get("sec-fetch-site") != "cross-site"


def request_host_is_allowed(request: Request) -> bool:
    """Stop another site from renaming itself to this address (DNS rebinding).

    Only names can be redirected that way, so addresses are always accepted.
    A token protects against it as well, because browsers do not send it.
    """
    if API_TOKEN or not ENFORCE_ORIGIN_CHECK or "*" in CORS_ORIGINS or "*" in ALLOWED_HOSTS:
        return True
    try:
        host = urlsplit(f"//{request.headers.get('host', '')}").hostname or ""
    except ValueError:
        return False
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    names = {urlsplit(origin).hostname for origin in configured_origins_for_request(request)}
    return host in names | ALLOWED_HOSTS or host == "localhost" or host.endswith(".localhost")


CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    # Lets PDF.js run its bundled image decoders. JavaScript eval stays blocked.
    "script-src 'self' 'wasm-unsafe-eval'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "font-src 'self' data:; "
    "connect-src 'self'; "
    "worker-src 'self' blob:; "
    "object-src 'none'; "
    "form-action 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'"
)
# FastAPI's optional documentation pages load their viewer from a CDN.
API_DOCS_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://fonts.googleapis.com; "
    "font-src https://fonts.gstatic.com; img-src 'self' data: https://fastapi.tiangolo.com; "
    "worker-src 'self' blob:; object-src 'none'; base-uri 'self'; frame-ancestors 'none'"
)


class RequestGuard:
    """Check who sends a request, and how much, before any endpoint reads it."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = Request(scope)
        rejection = self.rejection(request)
        if rejection:
            status, detail = rejection
            return await JSONResponse(status_code=status, content={"detail": detail})(scope, receive, send)
        received = 0

        async def limited_receive():
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            # Chunked requests announce no length, so count what arrives.
            if MAX_HTTP_BODY_BYTES > 0 and received > MAX_HTTP_BODY_BYTES:
                raise HTTPException(413, body_limit_message())
            return message

        await self.app(scope, limited_receive, send)

    @staticmethod
    def rejection(request: Request) -> tuple[int, str] | None:
        # The routing path cannot be influenced by a malformed Host header.
        is_api = request.scope["path"].startswith("/api/")
        if is_api and not request_host_is_allowed(request):
            return 403, "This host name is not allowed. Add it to PANDOCR_ALLOWED_HOSTS."
        if not request_origin_is_allowed(request):
            origin = normalize_origin(request.headers.get("origin", "")) or "another site"
            return 403, (
                f"Cross-origin API request is not allowed from {origin}. "
                "Add this address to PANDOCR_CORS_ORIGINS if you open the workspace there."
            )
        # The API description contains no data; the documentation pages load it without the token.
        is_public = ENABLE_API_DOCS and request.scope["path"] == app.openapi_url
        if API_TOKEN and is_api and not is_public and not request_is_authenticated(request):
            return 401, "Missing or invalid API token"
        length = request.headers.get("content-length", "")
        if MAX_HTTP_BODY_BYTES > 0 and length.isdigit() and int(length) > MAX_HTTP_BODY_BYTES:
            return 413, body_limit_message()
        return None


def body_limit_message() -> str:
    return f"Request body is too large. Max HTTP body size is {MAX_HTTP_BODY_BYTES / 1024 / 1024:.0f} MB."


class ResponseHeaders:
    """Add security headers to every response, including rejected requests."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope["path"]

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                if path in BROWSER_CODE_ASSET_PATHS:
                    # Module imports can otherwise survive a normal browser reload after a
                    # container upgrade. Revalidate the small application assets so the UI
                    # and the running API always come from the same deployed revision.
                    headers["Cache-Control"] = "no-cache, must-revalidate"
                elif path.startswith("/api/"):
                    # Shared computers must not keep documents after the token is gone.
                    headers.setdefault("Cache-Control", "no-store")
                    if not API_TOKEN:
                        headers.setdefault("X-Pandocr-Auth-Warning", "PANDOCR_API_TOKEN is not set")
                headers.setdefault("X-Content-Type-Options", "nosniff")
                headers.setdefault("X-Frame-Options", "DENY")
                headers.setdefault("Referrer-Policy", "no-referrer")
                headers.setdefault(
                    "Content-Security-Policy",
                    API_DOCS_SECURITY_POLICY if path in ("/docs", "/redoc") else CONTENT_SECURITY_POLICY,
                )
            await send(message)

        await self.app(scope, receive, send_with_headers)


# The last one added runs first. Preflight requests carry no token, so CORS
# answers them before the guard, and rejections still carry CORS headers.
app.add_middleware(RequestGuard)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"] if "*" in CORS_ORIGINS else [origin for origin in map(normalize_origin, CORS_ORIGINS) if origin],
    allow_credentials="*" not in CORS_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(ResponseHeaders)
app.add_middleware(RequestLog, level=os.getenv("PANDOCR_LOG_LEVEL", ""))


@app.get("/")
async def read_root():
    return FileResponse(
        "static/index.html",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/healthz", include_in_schema=False)
async def healthz():
    return {"status": "ok"}


readiness_cache: dict = {"checked_at": 0.0, "problems": []}


@app.get("/readyz", include_in_schema=False)
async def readyz():
    """Whether documents can be stored and models controlled. A stopped model is not a fault."""
    if time.monotonic() - readiness_cache["checked_at"] > 5:
        problems = []
        try:
            await run_in_threadpool(check_task_storage)
        except OSError as error:
            logger.error("The task storage is not usable: %s", error)
            problems.append("task storage is not writable")
        if MODEL_CONTROL_MODE == "remote":
            try:
                if (await controller_api_request("GET", "/health")).get("status") != "ok":
                    problems.append("model controller reports a problem")
            except HTTPException as error:
                logger.error("The model controller is not usable: %s", error.detail)
                problems.append("model controller is not usable")
        readiness_cache.update(checked_at=time.monotonic(), problems=problems)
    problems = readiness_cache["problems"]
    return JSONResponse({"status": "unavailable" if problems else "ok", "version": APP_VERSION, "problems": problems},
                        status_code=503 if problems else 200)


def check_task_storage() -> None:
    ensure_task_data_dir()
    with tempfile.TemporaryFile(dir=TASK_DATA_DIR):
        pass


@app.get("/api/models")
async def get_models():
    """Return OCR models available through this proxy."""
    return {
        "default": ENGINE_SETTINGS.default if ENGINE_SETTINGS else DEFAULT_RUNTIME_MODEL_ID,
        "data": model_catalog(),
        "version": APP_VERSION,
        "commit": APP_COMMIT or None,
        "sourceDigest": source_digest(),
        "maxUploadBytes": MAX_REQUEST_BYTES,
        "authRequired": bool(API_TOKEN),
        "originProtection": ENFORCE_ORIGIN_CHECK,
        "apiDocsEnabled": ENABLE_API_DOCS,
        "openapiUrl": app.openapi_url,
        "maxConcurrentOcr": MAX_CONCURRENT_OCR,
    }


@app.get("/api/model-runtime")
async def get_model_runtime():
    return await build_model_runtime_payload()


@app.post("/api/model-runtime/switch")
async def switch_model_runtime(request: ModelSwitchRequest):
    if ENGINE_SETTINGS:
        raise HTTPException(409, "External API engines are user-managed; select the modelId when parsing")
    if request.modelId not in MODEL_CATALOG_IDS:
        raise HTTPException(400, "Unknown or disabled model id")
    if MODEL_CONTROL_MODE == "remote":
        async with model_runtime_lock:
            if ocr_active_count > 0:
                raise HTTPException(status_code=409, detail="OCR is running. Wait before switching models.")
        await controller_api_request("POST", "/model-runtime/switch", json=request.model_dump())
        return await build_model_runtime_payload()
    await schedule_model_runtime_activation(request.modelId)
    return await build_model_runtime_payload()


@app.post("/api/model-runtime/deploy")
async def deploy_model_runtime(request: ModelDeployRequest):
    if ENGINE_SETTINGS:
        raise HTTPException(409, "External API engines are deployed by the user")
    if request.modelId not in MODEL_CATALOG_IDS:
        raise HTTPException(400, "Unknown or disabled model id")
    if MODEL_CONTROL_MODE == "remote":
        async with model_runtime_lock:
            if ocr_active_count > 0:
                raise HTTPException(status_code=409, detail="OCR is running. Wait before deploying models.")
        await controller_api_request("POST", "/model-runtime/deploy", json=request.model_dump())
        return await build_model_runtime_payload()
    await schedule_model_runtime_deploy(request.modelId, request.backend)
    return await build_model_runtime_payload()


@app.get("/api/unlimited-ocr/backend")
async def get_unlimited_ocr_backend():
    if not ENABLE_UNLIMITED_OCR:
        raise HTTPException(status_code=404, detail="Unlimited-OCR-2 is not enabled")
    if MODEL_CONTROL_MODE == "remote":
        return await controller_api_request("GET", "/unlimited-ocr/backend")
    return {
        "backend": unlimited_ocr_runtime_backend,
        "supportedBackends": sorted(UNLIMITED_OCR_SUPPORTED_BACKENDS),
        "runtime": await model_runtime_status("unlimited-ocr"),
    }


@app.post("/api/unlimited-ocr/backend")
async def switch_unlimited_ocr_backend(request: UnlimitedOcrBackendRequest):
    if MODEL_CONTROL_MODE == "remote":
        async with model_runtime_lock:
            if ocr_active_count > 0:
                raise HTTPException(status_code=409, detail="OCR is running. Wait before switching backends.")
        await controller_api_request("POST", "/unlimited-ocr/backend", json=request.model_dump())
        return await build_model_runtime_payload()
    await schedule_unlimited_ocr_backend_activation(request.backend)
    return await build_model_runtime_payload()


def request_is_authenticated(request: Request) -> bool:
    if not API_TOKEN:
        return True
    header = request.headers.get("authorization", "")
    token = ""
    if header.lower().startswith("bearer "):
        token = header.split(" ", 1)[1].strip()
    token = token or request.headers.get("x-pandocr-token", "").strip()
    # Comparing text fails on characters outside ASCII instead of saying no.
    return bool(token) and secrets.compare_digest(token.encode(), API_TOKEN.encode())


def validate_task_data_dir() -> None:
    task_dir = TASK_DATA_DIR.resolve()
    forbidden = {
        Path(task_dir.anchor).resolve(),
        PROJECT_ROOT.resolve(),
        PROJECT_ROOT.parent.resolve(),
        Path.home().resolve(),
    }
    if task_dir in forbidden:
        raise RuntimeError(f"Unsafe PANDOCR_TASK_DATA_DIR: {task_dir}")


def ensure_task_data_dir() -> None:
    validate_task_data_dir()
    TASK_DATA_DIR.mkdir(parents=True, exist_ok=True)
    marker = TASK_DATA_DIR / TASK_STORE_MARKER
    if not marker.exists():
        marker.write_text("PaddleOCR Local task store\n", encoding="utf-8")


def safe_task_id(task_id: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{6,80}", task_id or ""):
        raise HTTPException(status_code=400, detail="Invalid task id")
    return task_id


def task_file_path(task_id: str) -> Path:
    return TASK_DATA_DIR / safe_task_id(task_id) / "task.json"


def task_result_path(task_id: str) -> Path:
    return task_dir_path(task_id) / TASK_RESULT_FILE


def task_dir_path(task_id: str) -> Path:
    return TASK_DATA_DIR / safe_task_id(task_id)


def task_source_path(task_id: str) -> Path:
    return task_dir_path(task_id) / "source.bin"


def task_source_url(task_id: str) -> str:
    return f"/api/tasks/{safe_task_id(task_id)}/source"


def _has_stored_result(task_id: str, task: dict) -> bool:
    """An explicit null resultPath supersedes leftover files from older saves."""
    storage = task.get("_storage") if isinstance(task.get("_storage"), dict) else {}
    declared = storage.get("resultPath")
    if "resultPath" not in storage:
        return task_result_path(task_id).is_file()
    if not declared:
        return False
    if declared != TASK_RESULT_FILE or not task_result_path(task_id).is_file():
        raise OSError("Saved task result is missing")
    return True


def _pop_task_results(stored: dict) -> dict:
    result_payload = {}
    for key in ("markdown", "images", "ocrResults", "ovisResult"):
        if key in stored:
            result_payload[key] = stored.pop(key)

    batches = stored.get("batches") if isinstance(stored.get("batches"), list) else []
    compact_batches = []
    batch_markdown = {}
    for batch in batches:
        if not isinstance(batch, dict):
            continue
        compact = dict(batch)
        compact.pop("payloadDataUrl", None)
        compact.pop("payloadBlob", None)
        if "markdown" in compact:
            batch_id = compact.get("id")
            if batch_id:
                batch_markdown[str(batch_id)] = compact.pop("markdown")
            else:
                compact.pop("markdown", None)
        compact_batches.append(compact)
    if batch_markdown:
        result_payload["batchMarkdown"] = batch_markdown
    stored["batches"] = compact_batches
    return result_payload


def split_task_for_storage(task: dict) -> tuple[dict, dict | None]:
    """Keep task.json as metadata and move heavy OCR results into result.json."""
    task_id = task.get("id")
    source_url = task.get("sourceUrl")
    stored = dict(task)
    stored.pop("detailLoaded", None)
    if source_url or (isinstance(task_id, str) and task_source_path(task_id).exists()):
        stored["sourceUrl"] = source_url or task_source_url(task_id)
        stored.pop("sourceDataUrl", None)

    result_payload = _pop_task_results(stored)
    if stored.pop("_preserveResult", False) and not any(result_payload.values()) and isinstance(task_id, str):
        previous_path = task_file_path(task_id)
        try:
            previous = read_task_file(previous_path) if previous_path.exists() else {}
        except ValueError as error:
            raise OSError("Cannot preserve results from invalid task metadata") from error
        has_file = _has_stored_result(task_id, previous)
        if has_file or not task_needs_compaction(previous):
            state = previous.get("_resultState")
            stored["_resultState"] = state if isinstance(state, dict) else {}
            stored["_storage"] = {"version": 2, "resultPath": TASK_RESULT_FILE if has_file else None}
            return stored, None
        # Older tasks can still have all results embedded in task.json.
        result_payload = _pop_task_results(previous)

    stored["_storage"] = {
        "version": 2,
        "resultPath": TASK_RESULT_FILE if any(result_payload.values()) else None,
    }
    stored["_resultState"] = {
        "hasMarkdown": bool(result_payload.get("markdown") or result_payload.get("batchMarkdown")),
        "hasImages": bool(result_payload.get("images")),
        "hasOcrResults": bool(result_payload.get("ocrResults")),
    }
    return stored, result_payload


def task_summary(task: dict) -> dict:
    batches = task.get("batches") if isinstance(task.get("batches"), list) else []
    result_state = task.get("_resultState") if isinstance(task.get("_resultState"), dict) else {}
    completed_pages = sum(
        int(batch.get("pageCount") or 0)
        for batch in batches
        if isinstance(batch, dict) and batch.get("status") == "completed"
    )
    return {
        "id": task.get("id"),
        "name": task.get("name"),
        "originalName": task.get("originalName"),
        "sourceKind": task.get("sourceKind"),
        "mimeType": task.get("mimeType"),
        "size": task.get("size"),
        "createdAt": task.get("createdAt"),
        "updatedAt": task.get("updatedAt"),
        "revision": task.get("revision"),
        "status": task.get("status"),
        "pageCount": task.get("pageCount"),
        "pdfBatchSize": task.get("pdfBatchSize"),
        "sourceUrl": task.get("sourceUrl"),
        "modelId": task.get("modelId"),
        "modelName": task.get("modelName"),
        "comparisonGroupId": task.get("comparisonGroupId"),
        "comparisonSourceName": task.get("comparisonSourceName"),
        "benchmark": task.get("benchmark"),
        "ovisOptions": task.get("ovisOptions"),
        "ovisEnhancementStatus": task.get("ovisEnhancementStatus"),
        "error": task.get("error"),
        "completedPages": completed_pages,
        "batchCount": len(batches),
        "hasMarkdown": bool(result_state.get("hasMarkdown") or task.get("markdown")),
        "hasOcrResults": bool(result_state.get("hasOcrResults") or task.get("ocrResults")),
        "detailLoaded": False,
    }


def read_json_file(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as f:
        payload = json.load(f)
    if not isinstance(payload, dict):
        raise ValueError(f"{path.name} must contain a JSON object")
    return payload


def read_task_file(path: Path) -> dict:
    return read_json_file(path)


def replace_path(source: Path, target: Path) -> None:
    """Rename, waiting briefly for a scanner or sync client to let go of the file."""
    for delay in (0.05, 0.1, 0.2, 0.4, 0.8):
        try:
            source.replace(target)
            return
        except PermissionError:
            if os.name != "nt":
                raise
            time.sleep(delay)
    source.replace(target)


def storage_error(error: OSError, detail: str) -> HTTPException:
    if error.errno in (errno.ENOSPC, errno.EDQUOT):
        return HTTPException(507, "The disk that stores the tasks is full. Free some space and try again.")
    return HTTPException(500, detail)


def write_json_file(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    # Encoding in one step is several times faster than writing token by token.
    content = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
    try:
        with temp_path.open("xb") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        replace_path(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)


def _task_lock(task_id: str):
    return _TASK_LOCKS[hash(safe_task_id(task_id).casefold()) % len(_TASK_LOCKS)]


def _recover_task_write(directory: Path) -> None:
    """Roll back an interrupted update. Repeating a partial rollback is safe."""
    marker = directory / _TASK_JOURNAL
    if not marker.is_file():
        return
    changes = read_json_file(marker)
    if not changes or any(name not in _TASK_COMPONENTS or type(existed) is not bool
                          for name, existed in changes.items()):
        raise ValueError("Invalid task write journal")
    for name, existed in changes.items():
        backup = directory / f".{name}.previous"
        if existed:
            if backup.exists():
                replace_path(backup, directory / name)
        else:
            (directory / name).unlink(missing_ok=True)
    marker.unlink()


def _commit_task_files(directory: Path, files: dict[str, dict | None]) -> None:
    # Retain the v2 filenames and rename the previous generation in place.
    # The commit point is removal of the journal after ALL files are written.
    marker = directory / _TASK_JOURNAL
    backups = {name: directory / f".{name}.previous" for name in files}
    for backup in backups.values():
        backup.unlink(missing_ok=True)
    changes = {name: (directory / name).exists() for name in files}
    write_json_file(marker, changes)
    try:
        for name, payload in files.items():
            path = directory / name
            if changes[name]:
                replace_path(path, backups[name])
            if payload is not None:
                write_json_file(path, payload)
        marker.unlink()
    except Exception:
        _recover_task_write(directory)
        raise
    for backup in backups.values():
        try:
            backup.unlink(missing_ok=True)
        except OSError:
            logger.warning("Could not remove old task component %s", backup)


class TaskConflict(ValueError):
    """The saved task is not the version this change was made to."""


class TaskDeleted(ValueError):
    """The task was deleted after this change was started."""


def _next_task_revision(task_id: str, task: dict) -> int:
    path = task_file_path(task_id)
    try:
        saved = read_task_file(path).get("revision") if path.is_file() else None
    except ValueError:
        saved = 0
    current = saved if type(saved) is int else 0
    expected = task.get("revision")
    # Clients that do not track revisions keep the last-writer-wins behaviour.
    if type(expected) is int and expected != current:
        if not path.is_file():
            raise TaskDeleted("The task was deleted.")
        raise TaskConflict("The task was changed in another window. Reload it before saving.")
    return current + 1


def write_task_bundle(task_id: str, task: dict) -> dict:
    ensure_task_data_dir()
    with _task_lock(task_id):
        directory = task_dir_path(task_id)
        _recover_task_write(directory)
        revision = _next_task_revision(task_id, task)
        stored_task, result_payload = split_task_for_storage(task)
        stored_task["revision"] = revision
        # Never read by anything, and as large as the picture itself.
        if len(str(stored_task.get("thumbnail") or "")) > 256 * 1024:
            del stored_task["thumbnail"]
        files = {}
        if result_payload is not None:
            files[TASK_RESULT_FILE] = result_payload if stored_task["_storage"]["resultPath"] else None
        files["task.json"] = stored_task
        files[TASK_SUMMARY_FILE] = task_summary(stored_task)
        _commit_task_files(directory, files)
        return stored_task


def hydrate_task_detail(task_id: str, task: dict) -> dict:
    if _has_stored_result(task_id, task):
        result_path = task_result_path(task_id)
        try:
            result_payload = read_json_file(result_path)
            for key in ("markdown", "images", "ocrResults", "ovisResult"):
                if key in result_payload:
                    task[key] = result_payload[key]
            batch_markdown = result_payload.get("batchMarkdown")
            if isinstance(batch_markdown, dict) and isinstance(task.get("batches"), list):
                for batch in task["batches"]:
                    if isinstance(batch, dict) and batch.get("id") in batch_markdown:
                        batch["markdown"] = batch_markdown[batch["id"]]
        except (OSError, ValueError, json.JSONDecodeError) as err:
            if isinstance(task.get("_storage"), dict) and task["_storage"].get("resultPath"):
                raise OSError("Saved task result cannot be read") from err
            logger.warning("Failed to hydrate task result %s: %s", result_path, err)
    task.setdefault("markdown", "")
    task.setdefault("images", {})
    task.setdefault("ocrResults", [])
    if task.get('modelId') in {'ovisocr2', 'ovisocr3'} and task.get('sourceKind') in {'pdf', 'office'} and task['ocrResults']:
        source_path = task_source_path(task_id)
        if source_path.exists():
            try:
                from ovisocr3_pdf import enrich_ovis_pdf_result, needs_source_recovery
                if needs_source_recovery(task):
                    enrich_ovis_pdf_result(task, source_path)
                original_images = task.pop('originalImages', {})
                if original_images:
                    task.setdefault('ovisResult', {}).setdefault('originalImages', {}).update(original_images)
                if task.get('sourceOrder') and 'originalMarkdown' in task:
                    task.setdefault('ovisResult', {}).setdefault('sourceOrderOriginalMarkdown', task.pop('originalMarkdown'))
            except Exception:
                logger.warning('Source PDF figure recovery failed for task %s; keeping parsed results', task_id, exc_info=True)
    return task


def task_needs_compaction(task: dict) -> bool:
    if any(key in task for key in ("markdown", "images", "ocrResults", "ovisResult", "detailLoaded")):
        return True
    batches = task.get("batches") if isinstance(task.get("batches"), list) else []
    return any(
        isinstance(batch, dict) and any(key in batch for key in ("markdown", "payloadDataUrl", "payloadBlob"))
        for batch in batches
    )


def task_sort_timestamp(task: dict) -> float:
    value = task.get("updatedAt") or task.get("createdAt")
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return 0
        try:
            return float(text)
        except ValueError:
            pass
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return 0
    return 0


def _task_directories():
    for path in TASK_DATA_DIR.iterdir():
        if (re.fullmatch(r"[A-Za-z0-9_-]{6,80}", path.name) and path.is_dir()
                and path.resolve() == path.absolute()):
            yield path


def _read_task_summary(directory: Path) -> dict | None:
    # The summary is replaced in one step, so reading it needs no lock and does
    # not wait for a task that is being exported or saved.
    if not (directory / _TASK_JOURNAL).exists():
        try:
            summary = read_json_file(directory / TASK_SUMMARY_FILE)
            if summary.get("id") == directory.name:
                return summary
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            logger.warning("Rebuilding invalid task summary in %s", directory)
    with _task_lock(directory.name):
        _recover_task_write(directory)
        path = directory / "task.json"
        if not path.is_file():
            return None
        task = read_task_file(path)
        if task.get("id") != directory.name:
            return None
        try:
            if task_needs_compaction(task) and not _has_stored_result(directory.name, task):
                task = write_task_bundle(directory.name, task)
            else:
                write_json_file(directory / TASK_SUMMARY_FILE, task_summary(task))
        except OSError as err:
            # The summary only speeds up the next listing.
            logger.warning("Could not store the summary of task %s: %s", directory.name, err)
        return task_summary(task)


def list_task_summaries() -> list[dict]:
    ensure_task_data_dir()
    tasks = []
    for directory in _task_directories():
        try:
            if summary := _read_task_summary(directory):
                tasks.append(summary)
        except (OSError, ValueError) as err:
            logger.warning("Skipping invalid task directory %s: %s", directory, err)
    tasks.sort(key=task_sort_timestamp, reverse=True)
    return tasks


TRASH_PREFIX = ".trash-"
ORPHAN_AGE_SECONDS = 24 * 60 * 60


def _discard_directory(path: Path) -> None:
    """Take a task away in one step. A file in use must not leave half of it behind."""
    trash = TASK_DATA_DIR / f"{TRASH_PREFIX}{uuid.uuid4().hex}"
    try:
        replace_path(path, trash)
    except PermissionError as error:
        raise HTTPException(409, "The document is in use. Close it and try again.") from error
    # Whatever cannot be removed now is removed at the next start.
    shutil.rmtree(trash, ignore_errors=True)


def remove_task_dir(task_id: str) -> None:
    ensure_task_data_dir()
    with _task_lock(task_id):
        path = task_dir_path(task_id)
        if path.resolve().parent != TASK_DATA_DIR or path.resolve() != path.absolute():
            raise HTTPException(status_code=400, detail="Invalid task path")
        if path.exists():
            _discard_directory(path)


def _is_unsaved_upload(directory: Path) -> bool:
    """An upload whose task was never saved: only this application's source files."""
    names = [entry.name for entry in directory.iterdir()]
    return bool(names) and all(
        name == "source.bin" or re.fullmatch(r"\.source\.[0-9a-f]{32}\.tmp", name) for name in names
    )


def clear_task_dirs() -> list[str]:
    """Remove every task and unsaved upload. Return the tasks that are still in use."""
    ensure_task_data_dir()
    kept = []
    for path in _task_directories():
        with _task_lock(path.name):
            try:
                _recover_task_write(path)
                metadata = path / "task.json"
                owned = (read_task_file(metadata).get("id") == path.name if metadata.is_file()
                         else _is_unsaved_upload(path))
                if owned:
                    remove_task_dir(path.name)
            except HTTPException:
                kept.append(path.name)
            except (OSError, ValueError) as err:
                logger.warning("Keeping unreadable task directory %s: %s", path, err)
    return kept


def remove_leftover_files() -> None:
    """Finish interrupted deletions and drop uploads that never became a task."""
    ensure_task_data_dir()
    for path in TASK_DATA_DIR.glob(f"{TRASH_PREFIX}*"):
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)
    for path in _task_directories():
        try:
            if (path / "task.json").is_file():
                for leftover in path.glob(".source.*.tmp"):
                    leftover.unlink(missing_ok=True)
            elif _is_unsaved_upload(path) and time.time() - path.stat().st_mtime > ORPHAN_AGE_SECONDS:
                remove_task_dir(path.name)
        except (OSError, HTTPException) as err:
            logger.warning("Could not remove unsaved upload %s: %s", path, err)


def extract_pdf_pages(source_path: Path, start_page: int, end_page: int) -> bytes:
    """Return a page range that looks exactly as it does in the whole document."""
    total_pages = pdf_page_count(source_path)
    if start_page < 1 or end_page < start_page or start_page > total_pages:
        raise ValueError(f"Invalid page range {start_page}-{end_page} for {total_pages} pages")
    return pdf_slice(source_path, start_page - 1, min(end_page, total_pages))


def clone_task_source_file(source_task_id: str, target_task_id: str) -> int:
    """Copy a persisted source locally for an independent comparison task."""
    source_path = task_source_path(source_task_id)
    if not source_path.exists():
        raise FileNotFoundError("Task source not found")
    target_path = task_source_path(target_task_id)
    with _task_lock(target_task_id):
        if target_path.exists():
            raise FileExistsError("Target task source already exists")
        target_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = target_path.with_name(f".source.{uuid.uuid4().hex}.tmp")
        try:
            shutil.copy2(source_path, temporary)
            temporary.replace(target_path)
        finally:
            temporary.unlink(missing_ok=True)
        return target_path.stat().st_size


def _publish_task_source(task_id: str, temp_path: Path):
    with _task_lock(task_id):
        replace_path(temp_path, task_source_path(task_id))


@app.post("/api/tasks/{task_id}/source")
async def upload_task_source(task_id: str, file: UploadFile = File(...)):
    """Persist the original uploaded source outside task.json."""
    temp_path = task_dir_path(task_id) / f".source.{uuid.uuid4().hex}.tmp"
    try:
        size = await write_upload_to_path(file, temp_path, MAX_REQUEST_BYTES)
        await run_in_threadpool(_publish_task_source, task_id, temp_path)
    except OSError as err:
        logger.exception("Could not store the source of task %s", task_id)
        raise storage_error(err, "Could not store the uploaded file") from err
    finally:
        temp_path.unlink(missing_ok=True)
    return {
        "ok": True,
        "url": task_source_url(task_id),
        "size": size,
        "filename": Path(file.filename or "source").name,
        "contentType": file.content_type or "application/octet-stream",
    }


def _task_source_response(task_id: str) -> FileResponse:
    with _task_lock(task_id):
        _recover_task_write(task_dir_path(task_id))
        source_path = task_source_path(task_id)
        if not source_path.is_file():
            raise HTTPException(status_code=404, detail="Task source not found")
        try:
            task = read_task_file(task_file_path(task_id))
        except (OSError, ValueError):
            task = {}
        # Office documents and TIFF scans are stored as the PDF made from them.
        original = str(task.get("originalName") or "")
        name = str(task.get("name") or "")
        if not original or (task.get("mimeType") == "application/pdf" and not original.lower().endswith(".pdf")):
            original = name or original
        return FileResponse(
            source_path,
            media_type=task.get("mimeType") or "application/octet-stream",
            filename=original or "source",
            headers={"Cache-Control": "private, no-cache", "Vary": "Authorization, X-Pandocr-Token"},
        )


@app.get("/api/tasks/{task_id}/source")
async def get_task_source(task_id: str):
    """Return the stored source for previewing or resumable parsing.

    Office documents and multi-page TIFF scans are stored as converted PDFs.
    """
    return await run_in_threadpool(_task_source_response, task_id)


@app.post("/api/tasks/{source_task_id}/clone-source/{target_task_id}")
async def clone_task_source(source_task_id: str, target_task_id: str):
    """Clone a task source without sending a large local document through the browser again."""
    if source_task_id == target_task_id:
        raise HTTPException(status_code=400, detail="Source and target task ids must differ")
    try:
        size = await run_in_threadpool(clone_task_source_file, source_task_id, target_task_id)
    except FileNotFoundError as err:
        raise HTTPException(status_code=404, detail=str(err)) from err
    except FileExistsError as err:
        raise HTTPException(status_code=409, detail=str(err)) from err
    except OSError as err:
        logger.exception("Failed to clone task source")
        raise storage_error(err, "Failed to clone task source") from err
    return {"ok": True, "url": task_source_url(target_task_id), "size": size}


@app.get("/api/tasks/{task_id}/source/pages")
async def get_task_source_pages(
    task_id: str,
    start_page: int = Query(..., ge=1),
    end_page: int = Query(..., ge=1),
):
    """Return a compact PDF containing only a page range from the source PDF."""
    source_path = task_source_path(task_id)
    if not source_path.exists():
        raise HTTPException(status_code=404, detail="Task source not found")
    if end_page < start_page:
        raise HTTPException(status_code=400, detail="end_page must be greater than or equal to start_page")

    try:
        pdf_content = await run_in_threadpool(extract_pdf_pages, source_path, start_page, end_page)
    except HTTPException:
        raise
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    except Exception as err:
        logger.exception("Failed to extract PDF pages")
        raise HTTPException(status_code=500, detail="Failed to extract PDF pages") from err

    return Response(content=pdf_content, media_type="application/pdf")


def search_tasks(query: str) -> list[dict]:
    """Tasks whose name or recognized text contains the query, with the place in the text."""
    needle = " ".join(query.split()).casefold()
    found = []
    for summary in list_task_summaries():
        name = " ".join(str(summary.get(key) or "") for key in ("name", "originalName", "comparisonSourceName"))
        excerpt = None
        try:
            path = task_result_path(summary["id"])
            text = " ".join(str(read_json_file(path).get("markdown") or "").split()) if path.is_file() else ""
        except (OSError, ValueError, HTTPException):
            text = ""
        position = text.casefold().find(needle)
        if position >= 0:
            start = max(0, position - 8)
            excerpt = ("…" if start else "") + text[start:position + len(needle) + 40]
        if excerpt or needle in name.casefold():
            found.append({**summary, "excerpt": excerpt})
    return found


@app.get("/api/tasks")
async def list_tasks(q: Optional[str] = Query(None, max_length=200, description="Only tasks whose name or text contains this")):
    """List locally persisted document parsing task summaries."""
    if q and q.strip():
        async with task_search_lock:
            return {"tasks": await run_in_threadpool(search_tasks, q)}
    tasks = await run_in_threadpool(list_task_summaries)
    return {"tasks": tasks}


# A search reads every saved result. One at a time is enough for a local tool.
task_search_lock = asyncio.Lock()


def read_task_detail(task_id: str) -> dict:
    with _task_lock(task_id):
        _recover_task_write(task_dir_path(task_id))
        path = task_file_path(task_id)
        if not path.is_file():
            raise FileNotFoundError("Task not found")
        task = read_task_file(path)
        if task_source_path(task_id).exists() and not task.get("sourceUrl"):
            task["sourceUrl"] = task_source_url(task_id)
        return hydrate_task_detail(task_id, task)


@app.get("/api/tasks/{task_id}")
async def get_task(task_id: str):
    """Return one full locally persisted task."""
    def encoded_task() -> bytes:
        # A long document takes seconds to encode, which must not stop other requests.
        task = {**read_task_detail(task_id), "detailLoaded": True}
        return json.dumps(task, ensure_ascii=False, allow_nan=False).encode("utf-8")

    try:
        content = await run_in_threadpool(encoded_task)
    except FileNotFoundError as err:
        raise HTTPException(status_code=404, detail="Task not found") from err
    except (OSError, ValueError) as err:
        logger.warning("Failed to read task %s: %s", task_id, err)
        raise HTTPException(status_code=500, detail="Failed to read task") from err
    return Response(content=content, media_type="application/json")


ExportFormat = Literal["docx", "xlsx", "csv", "searchable-pdf"]
TASK_EXPORT_METADATA = {
    "docx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", "docx"),
    "xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx"),
    "csv": ("text/csv; charset=utf-8", "csv"),
    "searchable-pdf": ("application/pdf", "searchable.pdf"),
}
# A document with several tables is exported as one archive of CSV files.
CSV_ARCHIVE_METADATA = ("application/zip", "csv.zip")
TASK_EXPORT_RESPONSE_CONTENT = {
    media_type.partition(";")[0]: {"schema": {"type": "string", "format": "binary"}}
    for media_type, _suffix in (*TASK_EXPORT_METADATA.values(), CSV_ARCHIVE_METADATA)
}


class ExportDependenciesUnavailable(RuntimeError):
    """Raised when an upgraded source tree is running against an older image."""


def task_exporter(export_format: ExportFormat):
    try:
        from exporters import build_csv, build_docx, build_searchable_pdf, build_xlsx
    except ImportError as error:
        raise ExportDependenciesUnavailable(
            "Export dependencies are unavailable. Rebuild the pandocr-web image before using DOCX, XLSX, CSV, or searchable PDF export."
        ) from error
    return {
        "docx": build_docx,
        "xlsx": build_xlsx,
        "csv": build_csv,
        "searchable-pdf": build_searchable_pdf,
    }[export_format]


@contextmanager
def task_snapshot(task_id: str):
    """The saved task with the source it belongs to, without locking it for a long export."""
    with _task_lock(task_id):
        task = read_task_detail(task_id)
        source = task_source_path(task_id)
        copy = source.with_name(f".source.{uuid.uuid4().hex}.tmp")
        if source.is_file():
            try:
                os.link(source, copy)
            except OSError:  # Not every file system has hard links.
                shutil.copyfile(source, copy)
    try:
        yield task, copy if copy.exists() else source
    finally:
        copy.unlink(missing_ok=True)


def build_task_export(task_id: str, export_format: ExportFormat) -> tuple[bytes, str, str]:
    exporter = task_exporter(export_format)
    media_type, suffix = TASK_EXPORT_METADATA[export_format]
    if export_format == "searchable-pdf":
        with task_snapshot(task_id) as (task, source):
            content = exporter(task, source)
    else:
        task = read_task_detail(task_id)
        content = exporter(task)
        if export_format == "csv" and content.startswith(b"PK"):
            media_type, suffix = CSV_ARCHIVE_METADATA
    base_name = Path(str(task.get("name") or "ocr-result")).stem
    safe_name = re.sub(r"[^\w.-]+", "-", base_name, flags=re.UNICODE).strip(".-") or "ocr-result"
    return content, media_type, f"{safe_name}.{suffix}"


@app.get(
    "/api/tasks/{task_id}/export/{export_format}",
    response_class=Response,
    responses={
        200: {
            "description": "Binary task export",
            "content": TASK_EXPORT_RESPONSE_CONTENT,
        },
        404: {"description": "Task not found"},
        422: {"description": "The saved task cannot be exported in this format"},
        503: {"description": "Export dependencies are unavailable; rebuild the Web image"},
    },
)
async def export_task(task_id: str, export_format: ExportFormat):
    """Export a saved OCR task as DOCX, XLSX, CSV, or a searchable PDF."""
    safe_task_id(task_id)
    try:
        content, media_type, filename = await run_in_threadpool(build_task_export, task_id, export_format)
    except FileNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ExportDependenciesUnavailable as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except Exception as error:
        logger.exception("Failed to export task %s as %s", task_id, export_format)
        raise HTTPException(status_code=500, detail="Failed to generate export") from error
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


def _validate_task_update(task_id: str, task: dict) -> None:
    if not isinstance(task, dict):
        raise HTTPException(status_code=400, detail="Task payload must be a JSON object")
    if task.get("id") != task_id:
        raise HTTPException(status_code=400, detail="Task id mismatch")
    for field, kind in (("markdown", str), ("batches", list), ("ocrResults", list),
                        ("images", dict), ("_preserveResult", bool)):
        if field in task and not isinstance(task[field], kind):
            raise HTTPException(status_code=422, detail=f"Invalid task field: {field}")
    seen = set()
    for batch in task.get("batches", []):
        if not isinstance(batch, dict):
            raise HTTPException(status_code=422, detail="Each batch must be an object")
        batch_id = batch.get("id")
        if batch_id is not None:
            if not isinstance(batch_id, str) or not batch_id or batch_id in seen:
                raise HTTPException(status_code=422, detail="Batch ids must be unique nonempty strings")
            seen.add(batch_id)
        count = batch.get("pageCount", 0)
        if type(count) is not int or count < 0:
            raise HTTPException(status_code=422, detail="Invalid batch page count")


@app.put("/api/tasks/{task_id}")
async def save_task(task_id: str, request: Request):
    """Persist one task to the local project data directory."""
    safe_task_id(task_id)
    try:
        task = await run_in_threadpool(json.loads, await request.body())
        _validate_task_update(task_id, task)
        stored_task = await run_in_threadpool(write_task_bundle, task_id, task)
    except TaskConflict as err:
        raise HTTPException(status_code=409, detail=str(err)) from err
    except TaskDeleted as err:
        raise HTTPException(status_code=410, detail=str(err)) from err
    except ValueError as err:
        raise HTTPException(status_code=400, detail="Invalid task JSON") from err
    except OSError as err:
        logger.exception("Could not persist task %s", task_id)
        raise storage_error(err, "Could not persist task") from err
    return {"ok": True, "task": task_summary(stored_task)}


@app.delete("/api/tasks/{task_id}")
async def delete_task(task_id: str):
    """Delete one locally persisted task."""
    await run_in_threadpool(remove_task_dir, task_id)
    return {"ok": True}


@app.delete("/api/tasks")
async def clear_tasks():
    """Delete all locally persisted tasks. `kept` lists those whose files are in use."""
    kept = await run_in_threadpool(clear_task_dirs)
    return {"ok": not kept, "kept": kept}


OFFICE_ERRORS = {
    413: "The Office file is too large",
    422: "The Office file could not be opened. It may be damaged or protected by a password",
    503: "The Office converter is busy or unavailable. Try again shortly",
    504: "File conversion timed out",
    507: "Not enough temporary space to convert this file",
}


@app.post("/api/convert/to-pdf")
async def convert_to_pdf(file: UploadFile = File(...)):
    """Convert PPT/PPTX/DOC/DOCX, or a scanned TIFF, to PDF."""
    if Path(file.filename or "").suffix.lower() in (".tif", ".tiff"):
        # Browsers cannot display TIFF, and most models read only its first page.
        content = await read_upload_bytes(file, MAX_REQUEST_BYTES)
        return Response(content=await run_in_threadpool(image_to_pdf, content), media_type="application/pdf")
    extension = office_extension(file.filename)
    if OFFICE_CONVERTER_URL:
        if MAX_REQUEST_BYTES > 0 and (file.size or 0) > MAX_REQUEST_BYTES:
            raise HTTPException(413, OFFICE_ERRORS[413])
        timeout = None if PADDLE_REQUEST_TIMEOUT <= 0 else PADDLE_REQUEST_TIMEOUT
        try:
            async with internal_client(timeout) as client:
                response = await client.post(
                    OFFICE_CONVERTER_URL,
                    # Sent from its temporary file, never held in memory.
                    files={"file": (f"document{extension}", file.file, "application/octet-stream")},
                )
        except httpx.TimeoutException as error:
            raise HTTPException(504, OFFICE_ERRORS[504]) from error
        except httpx.HTTPError as error:
            raise HTTPException(503, "Office converter is unavailable") from error
        if response.status_code != 200:
            status = response.status_code if response.status_code in OFFICE_ERRORS else 502
            raise HTTPException(status, OFFICE_ERRORS.get(status, "Office conversion failed"))
        return Response(content=checked_pdf(response.content), media_type="application/pdf")

    if not find_soffice():
        raise HTTPException(
            status_code=503,
            detail="LibreOffice was not found. Install it, or set PANDOCR_SOFFICE_PATH to the soffice program.",
        )
    try:
        return Response(content=await convert_upload(upload_chunks(file, MAX_REQUEST_BYTES), extension), media_type="application/pdf")
    except HTTPException:
        raise
    except Exception as error:
        logger.exception("Error during conversion")
        raise HTTPException(500, "Office conversion failed") from error


class OCRRequest(CompatibleModelRequest):
    model_config = {"allow_inf_nan": False}
    image: Optional[str] = None
    modelId: Optional[str] = None
    fileType: Optional[int] = Field(default=None, ge=0, le=1)
    useLayoutDetection: bool = True
    useLayoutDeform: Optional[bool] = None
    restructurePages: Optional[bool] = Field(default=None, description="Apply PaddleOCR-VL 1.8 document post-processing within this PDF request.")
    mergeTables: Optional[bool] = Field(default=None, description="Merge tables across pages when restructurePages is enabled.")
    relevelTitles: Optional[bool] = Field(default=None, description="Infer heading levels when restructurePages is enabled.")
    useDocUnwarping: bool = False
    useDocOrientationClassify: bool = False
    useTextlineOrientation: bool = False
    useChartRecognition: bool = False
    useSealRecognition: bool = True
    formatBlockContent: bool = True
    showFormulaNumber: bool = True
    markdownIgnoreLabels: List[str] = Field(default_factory=list)
    # A value for all kinds of blocks, or one for each class number.
    layoutThreshold: Optional[Union[float, dict[str, float]]] = None
    layoutNms: Optional[bool] = None
    layoutUnclipRatio: Optional[Union[float, list[float], dict[str, Union[float, list[float]]]]] = None
    layoutMergeBboxesMode: Optional[Union[str, dict[str, str]]] = None
    pages: Optional[str] = Field(default=None, max_length=2000, description="Pages of a PDF to recognize, for example 1-3,8,20-")
    promptLabel: Optional[Literal["ocr", "formula", "table", "chart", "seal", "spotting"]] = Field(
        default=None, description="What the whole picture shows, for useLayoutDetection=false.")
    repetitionPenalty: Optional[float] = None
    temperature: Optional[float] = None
    topP: Optional[float] = None
    minPixels: Optional[int] = None
    maxPixels: Optional[int] = None
    visualize: Optional[bool] = None
    task: Optional[str] = None
    taskOptions: dict = Field(default_factory=dict)
    crossPageTables: bool = False
    enhanceOnly: bool = False
    pageResults: list = Field(default_factory=list)
    _unknown: list[str] = PrivateAttr(default_factory=list)
    _pages: list[int] = PrivateAttr(default_factory=list)

    @field_validator("layoutThreshold", "layoutUnclipRatio", "layoutMergeBboxesMode", mode="before")
    @classmethod
    def decode_form_value(cls, value):
        return json.loads(value) if isinstance(value, str) and value.lstrip().startswith(("{", "[")) else value

    @classmethod
    def read(cls, values: dict) -> "OCRRequest":
        """Check the parameters of a request. Name the wrong ones, but not their values."""
        try:
            parsed = cls.model_validate(values)
        except ValidationError as error:
            problems = {".".join(map(str, item["loc"][:1])) or "body": item["msg"] for item in error.errors()}
            raise HTTPException(422, "Invalid OCR request parameters: " + "; ".join(
                f"{name}: {message}" for name, message in problems.items())) from error
        parsed._unknown = sorted(set(values) - set(cls.model_fields))
        return parsed


RawOCRInput = Union[bytes, str]
MAX_OCR_FORM_FIELD_BYTES = 32 * 1024 * 1024

UNIFIED_PARSE_MODEL_IDS = [
    "paddleocr-vl-1.8",
    "pp-ocrv6",
    "unlimited-ocr",
    "ovisocr2",
    "hpd-parsing",
    "navidc-ocr",
]


def unified_parse_openapi_extra() -> dict:
    """Describe both body formats accepted by the raw Request parser."""
    json_schema = OCRRequest.model_json_schema()
    json_properties = json_schema.setdefault("properties", {})
    json_properties["image"] = {
        "type": "string",
        "description": "Base64 data or a data URL containing the image/PDF payload.",
    }
    json_properties["modelId"] = {
        "type": "string",
        "enum": list(EXTERNAL_ENGINES) if ENGINE_SETTINGS else UNIFIED_PARSE_MODEL_IDS,
        "description": "An enabled OCR model ID. Omit to use the server default.",
    }
    json_schema["required"] = ["image"]

    multipart_properties = {
        "file": {
            "type": "string",
            "format": "binary",
            "description": "Image or PDF file to parse.",
        },
        **{
            key: value
            for key, value in json_properties.items()
            if key != "image"
        },
    }
    return {
        "requestBody": {
            "required": True,
            "content": {
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "required": ["file"],
                        "properties": multipart_properties,
                    }
                },
                "application/json": {"schema": json_schema},
            },
        },
        "responses": {
            "400": {"description": "Invalid input or unknown/disabled modelId"},
            "409": {"description": "Model runtime is switching or busy"},
            "413": {"description": "OCR input exceeds the configured size limit"},
            "503": {"description": "Selected model is not ready"},
        },
    }


def parse_markdown_ignore_labels(value) -> List[str]:
    if value in (None, ""):
        return []
    if isinstance(value, list):
        labels: List[str] = []
        for item in value:
            labels.extend(parse_markdown_ignore_labels(item))
        return labels
    text = str(value).strip()
    if not text:
        return []
    try:
        parsed = json.loads(text)
        if isinstance(parsed, list):
            return [str(item) for item in parsed]
    except Exception:
        pass
    return [text]


def parse_ovis_json_field(value, expected):
    if value is None or value == '':
        return expected()
    try:
        parsed = json.loads(value) if isinstance(value, str) else value
    except ValueError as exc:
        raise HTTPException(422, 'Invalid OvisOCR3 task options JSON') from exc
    if not isinstance(parsed, expected):
        raise HTTPException(422, 'Invalid OvisOCR3 task options type')
    return parsed


@app.get('/api/ovisocr3/capabilities')
async def ovisocr3_capabilities():
    from ovisocr3_tasks import TASKS
    return {'tasks': list(TASKS.values()), 'crossPageTables': True,
            **OVISOCR3_PAGE_LIMITS}


@app.post('/api/ovisocr3/crosspage')
async def proxy_ovisocr3_pair(request: Request):
    from ovisocr3_tasks import PairRequest
    if not ENABLE_OVISOCR2:
        raise HTTPException(404, 'OvisOCR3 is not enabled')
    body = await request.body()
    if len(body) > min(MAX_REQUEST_BYTES or 72 * 1024 * 1024, 72 * 1024 * 1024):
        raise HTTPException(413, 'Cross-page request exceeds size limit')
    try:
        pair = PairRequest.model_validate_json(body)
    except ValidationError as exc:
        raise HTTPException(422, 'Expected two base64 images and two page Markdown strings') from exc

    async def recognize_pair():
        lease = await acquire_ocr_slot('ovisocr2', 'OvisOCR3 service is not ready')
        try:
            async with internal_client(PADDLE_REQUEST_TIMEOUT or None) as client:
                response = await client.post(OVISOCR2_SERVICE_URL.rsplit('/', 1)[0] + '/crosspage', json=pair.model_dump())
                if response.status_code != 200:
                    raise HTTPException(response.status_code, response.text)
                return response.json()
        finally:
            await release_ocr_slot(lease)

    return await until_disconnected(request, recognize_pair())


async def parse_ocr_input(request: Request) -> tuple[OCRRequest, RawOCRInput]:
    content_type = request.headers.get("content-type", "").lower()
    if "multipart/form-data" in content_type:
        # Multi-page Ovis reconstruction sends cached raw page output as a text
        # field. Starlette's default 1 MiB field limit is too low for a book.
        form = await request.form(max_part_size=MAX_OCR_FORM_FIELD_BYTES, max_files=1)
        try:
            upload = form.get("file")
            if not upload or not hasattr(upload, "read"):
                raise HTTPException(status_code=400, detail="Missing multipart field: file")
            values = {name: value for name, value in form.items() if name not in ("file", "image") and value != ""}
            labels = (form.getlist("markdownIgnoreLabels") if hasattr(form, "getlist")
                      else form.get("markdownIgnoreLabels"))
            values["markdownIgnoreLabels"] = parse_markdown_ignore_labels(labels)
            values["taskOptions"] = parse_ovis_json_field(form.get("taskOptions"), dict)
            values["pageResults"] = parse_ovis_json_field(form.get("pageResults"), list)
            parsed = OCRRequest.read(values)
            content = await read_upload_bytes(upload, MAX_REQUEST_BYTES)
        finally:
            if hasattr(form, "close"):
                await form.close()
    else:
        body = await request.body()
        if MAX_HTTP_BODY_BYTES > 0 and len(body) > MAX_HTTP_BODY_BYTES:
            raise HTTPException(413, "OCR HTTP body is too large")
        try:
            payload = await run_in_threadpool(json.loads, body)
        except ValueError as exc:
            if MAX_REQUEST_BYTES > 0 and len(body) > MAX_REQUEST_BYTES:
                raise HTTPException(413, "OCR input is too large") from exc
            raise HTTPException(400, "Invalid JSON payload") from exc
        if not isinstance(payload, dict):
            raise HTTPException(422, "The JSON body must be an object")
        parsed = OCRRequest.read(payload)
        if not parsed.image:
            raise HTTPException(400, "Missing JSON field: image")
        validate_proxy_input_size(parsed.image)
        content = await run_in_threadpool(raw_input_to_bytes, parsed.image)
        # Downstream adapters receive the input separately from model options.
        parsed.image = None

    if not content:
        raise HTTPException(400, "The OCR input is empty")
    content, parsed.fileType = await run_in_threadpool(normalize_input, content, parsed.fileType)
    if parsed.pages:
        if parsed.fileType != 0:
            raise HTTPException(422, "pages: only a PDF has pages to choose from")
        parsed._pages = select_pages(parsed.pages, await run_in_threadpool(pdf_page_count, content))
        content = await run_in_threadpool(pdf_pages, content, [page - 1 for page in parsed._pages])
    return parsed, content


def normalize_raw_input_to_base64(raw_input: RawOCRInput) -> str:
    if isinstance(raw_input, bytes):
        return base64.b64encode(raw_input).decode("utf-8")
    if "base64," in raw_input:
        return raw_input.split("base64,")[1]
    return raw_input


def raw_input_to_bytes(raw_input: RawOCRInput) -> bytes:
    if isinstance(raw_input, bytes):
        return raw_input
    normalized = raw_input.split("base64,")[1] if "base64," in raw_input else raw_input
    try:
        return base64.b64decode(normalized, validate=True)
    except Exception as err:
        raise HTTPException(status_code=400, detail="Invalid base64 input") from err


def prepare_service_input(ocr_request: OCRRequest, raw_input: RawOCRInput) -> tuple[str, int]:
    content, file_type = normalize_input(raw_input_to_bytes(raw_input), ocr_request.fileType)
    return base64.b64encode(content).decode("ascii"), file_type


def build_pipeline_payload(request: OCRRequest, base64_data: str, file_type: int) -> dict:
    payload = {
        "file": base64_data,
        "fileType": file_type,
        "useLayoutDetection": request.useLayoutDetection,
        "useDocUnwarping": request.useDocUnwarping,
        "useDocOrientationClassify": request.useDocOrientationClassify,
        "useChartRecognition": request.useChartRecognition,
        "useSealRecognition": request.useSealRecognition,
        "formatBlockContent": request.formatBlockContent,
        "showFormulaNumber": request.showFormulaNumber,
        "prettifyMarkdown": True,
    }
    optional_params = [
        "useLayoutDeform",
        "restructurePages",
        "mergeTables",
        "relevelTitles",
        "markdownIgnoreLabels",
        "layoutThreshold",
        "layoutNms",
        "layoutUnclipRatio",
        "layoutMergeBboxesMode",
        "promptLabel",
        "repetitionPenalty",
        "temperature",
        "topP",
        "minPixels",
        "maxPixels",
        "visualize",
    ]
    for param in optional_params:
        val = getattr(request, param)
        if val is not None:
            payload[param] = val
    return payload


def build_ppocr_payload(request: OCRRequest, base64_data: str, file_type: int) -> dict:
    payload = {
        "file": base64_data,
        "fileType": file_type,
        "useDocOrientationClassify": request.useDocOrientationClassify,
        "useDocUnwarping": request.useDocUnwarping,
        "useTextlineOrientation": request.useTextlineOrientation,
    }
    # Page pictures would make up nearly all of a stored task. They are also
    # scaled down, so they do not tell the size that the positions refer to.
    payload["visualize"] = bool(request.visualize)
    return payload


def build_unlimited_ocr_payload(request: OCRRequest, base64_data: str, file_type: int) -> dict:
    payload = {
        "file": base64_data,
        "fileType": file_type,
        "backend": unlimited_ocr_runtime_backend,
    }
    optional_params = [
        "temperature",
        "topP",
        "visualize",
    ]
    for param in optional_params:
        val = getattr(request, param)
        if val is not None:
            payload[param] = val
    return payload


async def build_managed_unlimited_ocr_payload(request: OCRRequest, base64_data: str, file_type: int) -> dict:
    payload = build_unlimited_ocr_payload(request, base64_data, file_type)
    if MODEL_CONTROL_MODE == "remote":
        # The lease is already held: backend switches cannot race this lookup.
        # A separate Web process must not route with its startup-time snapshot.
        runtime = await controller_api_request("GET", "/unlimited-ocr/backend")
        payload["backend"] = normalize_unlimited_ocr_backend(runtime.get("backend"))
    return payload


def build_ovisocr2_payload(request: OCRRequest, base64_data: str, file_type: int) -> dict:
    payload = {
        "file": base64_data,
        "fileType": file_type,
    }
    from ovisocr3_tasks import validate_options
    task = request.task or 'document_auto'
    validate_options(task, request.taskOptions)
    payload.update(task=task, taskOptions=request.taskOptions,
                   crossPageTables=True if request.task is None else request.crossPageTables,
                   enhanceOnly=request.enhanceOnly, pageResults=request.pageResults)
    return payload


def build_hpd_parsing_payload(base64_data: str, file_type: int) -> dict:
    return {
        "file": base64_data,
        "fileType": file_type,
    }


def build_navidc_ocr_payload(request: OCRRequest, base64_data: str, file_type: int) -> dict:
    return {
        "file": base64_data,
        "fileType": file_type,
        "markdownIgnoreLabels": request.markdownIgnoreLabels,
    }


def parse_pipeline_response(data: dict, image_prefix: str = "") -> dict:
    result = data.get("result") if isinstance(data, dict) else None
    pages = result.get("layoutParsingResults") if isinstance(result, dict) else None
    normalized = document_result(pages, image_prefix)
    normalized["markdown"] += "\n\n"
    return normalized


def as_jsonable(value):
    if hasattr(value, "tolist"):
        return value.tolist()
    if isinstance(value, dict):
        return {key: as_jsonable(nested) for key, nested in value.items()}
    if isinstance(value, list):
        return [as_jsonable(item) for item in value]
    return value


def pick_indexed_value(values, index):
    if isinstance(values, list) and index < len(values):
        return as_jsonable(values[index])
    return None


def order_tilted_lines(pruned_result: dict) -> None:
    """Put the lines of a slightly turned page in reading order.

    PP-OCR sorts lines by height. On a photo that is one degree askew, the right
    end of a row is higher than its left end, and rows of a table come out
    reversed. All lists are kept in step because edits refer to positions in them.
    """
    polys = pruned_result.get("rec_polys")
    texts = pruned_result.get("rec_texts")
    if not isinstance(polys, list) or not isinstance(texts, list) or len(polys) != len(texts):
        return
    try:
        corners = [[(float(x), float(y)) for x, y in poly] for poly in polys]
        slopes = []
        for (x0, y0), (x1, y1), _, (x3, y3) in corners:
            width, height = math.hypot(x1 - x0, y1 - y0), math.hypot(x3 - x0, y3 - y0)
            if width > 4 * height > 0 and x1 > x0:  # The direction of short words is unreliable.
                slopes.append((math.atan2(y1 - y0, x1 - x0), width))
    except (TypeError, ValueError):
        return
    if len(slopes) < 3:
        return
    slopes.sort()
    middle, passed = sum(width for _, width in slopes) / 2, 0.0
    for angle, width in slopes:
        passed += width
        if passed >= middle:
            break
    xs = [x for poly in corners for x, _ in poly]
    # Below ten pixels PP-OCR itself treats lines as one row.
    if not 10 < abs(math.tan(angle)) * (max(xs) - min(xs)) or abs(angle) > math.radians(20):
        return

    cos, sin = math.cos(angle), math.sin(angle)
    places = []
    for index, poly in enumerate(corners):
        level = [(x * cos + y * sin, y * cos - x * sin) for x, y in poly]
        top, bottom = min(y for _, y in level), max(y for _, y in level)
        places.append(((top + bottom) / 2, min(x for x, _ in level), bottom - top, index))
    places.sort()
    rows: list[list[tuple]] = []
    for place in places:
        if rows and place[0] - rows[-1][0][0] < min(place[2], rows[-1][0][2]) / 2:
            rows[-1].append(place)
        else:
            rows.append([place])
    order = [place[3] for row in rows for place in sorted(row, key=lambda place: place[1])]
    for name in ("rec_texts", "rec_scores", "rec_polys", "rec_boxes", "textline_orientation_angles"):
        values = pruned_result.get(name)
        if isinstance(values, list) and len(values) == len(order):
            pruned_result[name] = [values[index] for index in order]


def extract_ppocr_lines(pruned_result: dict) -> list[dict]:
    texts = pruned_result.get("rec_texts") if isinstance(pruned_result.get("rec_texts"), list) else []
    scores = pruned_result.get("rec_scores") if isinstance(pruned_result.get("rec_scores"), list) else []
    boxes = pruned_result.get("rec_boxes")
    polys = pruned_result.get("rec_polys")
    if hasattr(boxes, "tolist"):
        boxes = boxes.tolist()
    if hasattr(polys, "tolist"):
        polys = polys.tolist()

    lines = []
    for index, text in enumerate(texts):
        line = {
            "text": str(text),
            "score": pick_indexed_value(scores, index),
        }
        box = pick_indexed_value(boxes, index)
        poly = pick_indexed_value(polys, index)
        if box is not None:
            line["box"] = box
        if poly is not None:
            line["poly"] = poly
        lines.append(line)
    return lines


def parse_ppocr_response(data: dict) -> dict:
    result = data.get("result") if isinstance(data, dict) else None
    results = result.get("ocrResults") if isinstance(result, dict) else None
    if not isinstance(results, list) or not results:
        raise HTTPException(502, "PP-OCR service returned no document pages")

    sizes = _ppocr_page_sizes(result.get("dataInfo"))
    pages = []
    for page_index, page_result in enumerate(results):
        pruned = page_result.get("prunedResult") if isinstance(page_result, dict) else None
        if not isinstance(pruned, dict):
            raise HTTPException(502, "PP-OCR service returned an invalid document page")
        pruned = as_jsonable(pruned)
        order_tilted_lines(pruned)
        lines = extract_ppocr_lines(pruned)
        markdown_text = "\n".join(line["text"] for line in lines if line.get("text"))
        pages.append(
            {
                "model": PPOCR_V6_MODEL_NAME,
                "parser": "pp-ocrv6",
                "page_index": pruned.get("page_index", page_index),
                "pageImage": page_result.get("inputImage") if isinstance(page_result, dict) else None,
                "markdown": {
                    "text": markdown_text,
                    "images": {},
                },
                "ocrLines": lines,
                "prunedResult": pruned,
            }
        )
        if page_index < len(sizes) and sizes[page_index]:
            width, height = sizes[page_index]
            # Positions refer to the page as it was read, after it was turned.
            if source_rotation(pages[-1]) in (90, 270):
                width, height = height, width
            pages[-1].update(width=width, height=height)

    return _ppocr_document(pages)


def _ppocr_page_sizes(info) -> list[tuple[int, int] | None]:
    if not isinstance(info, dict):
        return []
    entries = info["pages"] if isinstance(info.get("pages"), list) else [info]
    sizes = []
    for entry in entries:
        size = (entry.get("width"), entry.get("height")) if isinstance(entry, dict) else (None, None)
        sizes.append(size if all(isinstance(value, int) and value > 0 for value in size) else None)
    return sizes


def _ppocr_document(pages: list[dict]) -> dict:
    texts = (page["markdown"]["text"] for page in pages)
    return {
        "markdown": "\n\n".join(text for text in texts if text),
        "images": {},
        "layoutParsingResults": pages,
    }


UNLIMITED_OCR_DET_RE = re.compile(r"<\|det\|>\s*([A-Za-z_][\w-]*)\s*(\[[^\]]*\])?\s*<\|/det\|>(?:\s*<LEVEL(\d+)>)?")
UNLIMITED_OCR_SKIP_MARKDOWN_LABELS = {"header", "footer", "number", "page_number", "page_num"}
UNLIMITED_OCR_CAPTION_LABELS = {"image_caption", "figure_caption", "table_caption"}
UNLIMITED_OCR_TITLE_LABELS = {"title", "section_title"}


def compact_markdown_block(text: str) -> str:
    text = str(text).replace("\r\n", "\n").replace("\r", "\n")
    return text.strip()


def format_unlimited_ocr_block(label: str, content: str, *, seen_title: bool,
                               preserve_labels: bool = False, heading_level: int | None = None) -> tuple[str, bool]:
    normalized_label = label.lower().strip()
    text = compact_markdown_block(content)
    if not text or (not preserve_labels and normalized_label in UNLIMITED_OCR_SKIP_MARKDOWN_LABELS):
        return "", seen_title

    if normalized_label in UNLIMITED_OCR_TITLE_LABELS:
        if text.startswith('#'):
            return text, True
        level = "#" * max(1, min(6, heading_level)) if heading_level else ("##" if seen_title else "#")
        return f"{level} {text}", True

    if normalized_label in UNLIMITED_OCR_CAPTION_LABELS:
        return (text if preserve_labels else f"*{text}*"), seen_title

    if normalized_label in {"formula", "display_formula", "equation", "equation_block"}:
        if text.startswith(("$", r"\(", r"\[")):
            return text, seen_title
        return f"$$\n{text}\n$$", seen_title

    if normalized_label in {"image", "chart"}:
        if preserve_labels:
            return text, seen_title
        return f"**{normalized_label.replace('_', ' ').title()}:** {text}", seen_title

    return text, seen_title


def clean_unlimited_ocr_markdown(markdown: str) -> str:
    text = str(markdown).replace("\r\n", "\n").replace("\r", "\n")
    if "<|det|>" not in text:
        return compact_markdown_block(text)

    matches = list(UNLIMITED_OCR_DET_RE.finditer(text))
    if not matches:
        return compact_markdown_block(re.sub(r"<\|/?det\|>", "", text))

    blocks = []
    prefix = compact_markdown_block(text[: matches[0].start()])
    if prefix:
        blocks.append(prefix)

    seen_title = False
    for index, match in enumerate(matches):
        next_start = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        block, seen_title = format_unlimited_ocr_block(match.group(1), text[match.end() : next_start],
                                                      seen_title=seen_title, preserve_labels=True,
                                                      heading_level=int(match.group(3)) if match.group(3) else None)
        if block:
            blocks.append(block)

    return compact_markdown_block("\n\n".join(blocks))


def parse_unlimited_ocr_response(data: dict, expected_pages: int | None = None) -> dict:
    if not isinstance(data, dict):
        raise HTTPException(502, "Unexpected response format from Unlimited-OCR-2 service")

    # Old single-image adapters return a string under text or result. Preserve
    # the empty string for a real blank page, but never coerce errors to text.
    markdown = next((data[key] for key in ("markdown", "text", "result") if data.get(key) is not None), None)
    images = data.get("images", {})
    pages = data.get("layoutParsingResults", [{
        "model": UNLIMITED_OCR_MODEL_NAME,
        "parser": "unlimited-ocr",
        "markdown": {"text": markdown, "images": images},
    }])
    return _normalize_unlimited_document(
        {"markdown": markdown, "images": images, "layoutParsingResults": pages}, expected_pages,
    )


def _normalize_unlimited_document(result: dict, expected_pages: int | None) -> dict:
    _check_document_result(result, "Unlimited-OCR-2", expected_pages)
    pages = [
        {**page, "markdown": {**page["markdown"], "text": clean_unlimited_ocr_markdown(page["markdown"]["text"])}}
        for page in result["layoutParsingResults"]
    ]
    return {**result, "markdown": clean_unlimited_ocr_markdown(result["markdown"]), "layoutParsingResults": pages}


# Controller leases never expire by default, because an expiry could allow a
# model switch during a long OCR job. The Web process therefore reports the
# leases it still holds whenever the two sides may disagree: after a restart, a
# failed release, or an acquisition whose response was lost.
_held_controller_leases: set[str] = set()
_controller_leases_dirty = False
_lease_reconcile_task: asyncio.Task | None = None
LEASE_RECONCILE_RETRY_SECONDS = (1, 2, 5, 10, 30)


async def _reconcile_held_controller_leases() -> None:
    """Caller must hold model_runtime_lock so no lease is being acquired meanwhile."""
    global _controller_leases_dirty
    # Clear the flag first: a failure reported while the request is in flight
    # is not covered by this snapshot and must trigger another round.
    _controller_leases_dirty = False
    try:
        await controller_api_request(
            "POST",
            "/ocr-leases/reconcile",
            json={"activeLeaseIds": sorted(_held_controller_leases)},
            timeout=30,
        )
    except BaseException as error:
        if isinstance(error, HTTPException) and error.status_code == 404:
            logger.warning("The model controller is too old to reconcile OCR leases; update it")
            return
        _controller_leases_dirty = True
        raise


async def _reconcile_controller_leases_until_done() -> None:
    attempt = 0
    while _controller_leases_dirty:
        try:
            async with model_runtime_lock:
                if _controller_leases_dirty:
                    await _reconcile_held_controller_leases()
            continue
        except Exception as error:
            log = logger.warning if attempt == 0 else logger.debug
            log("Could not reconcile controller OCR leases yet, retrying: %s", error)
        await asyncio.sleep(LEASE_RECONCILE_RETRY_SECONDS[min(attempt, len(LEASE_RECONCILE_RETRY_SECONDS) - 1)])
        attempt += 1


def schedule_controller_lease_reconcile() -> None:
    global _controller_leases_dirty, _lease_reconcile_task
    _controller_leases_dirty = True
    if _lease_reconcile_task is None or _lease_reconcile_task.done():
        _lease_reconcile_task = asyncio.create_task(_reconcile_controller_leases_until_done())


async def acquire_ocr_slot(model_id: str, not_ready_message: str) -> str | None:
    if ENGINE_SETTINGS:
        raise HTTPException(409, "External engines use /api/parse with modelId")
    if MODEL_CATALOG_ENV and model_id not in MODEL_CATALOG_IDS:
        raise HTTPException(404, "Model is not enabled")
    global ocr_active_count
    await ocr_semaphore.acquire()
    controller_lease_id: str | None = None
    lease_requested = False
    try:
        async with model_runtime_lock:
            operation = model_runtime_operation
            if operation.get("state") == "switching":
                target = operation.get("targetModelId") or "requested model"
                raise HTTPException(status_code=409, detail=f"Model runtime is switching to {target}. Try again when it is ready.")
            if MODEL_CONTROL_MODE == "remote":
                if _controller_leases_dirty:
                    await _reconcile_held_controller_leases()
                lease_requested = True
                lease = await controller_api_request(
                    "POST", "/ocr-leases/acquire", json={"modelId": model_id}
                )
                controller_lease_id = str(lease.get("leaseId") or "")
                if not controller_lease_id:
                    raise HTTPException(status_code=502, detail="Model controller omitted the OCR lease id")
                _held_controller_leases.add(controller_lease_id)
            else:
                runtime = await model_runtime_status(model_id)
                if not runtime["ready"]:
                    raise HTTPException(status_code=503, detail=not_ready_message)
            ocr_active_count += 1
        return controller_lease_id
    except BaseException as error:
        # Cancellation while probing readiness/acquiring a remote lease must
        # release the local slot too, or all later OCR requests can hang.
        # A 4xx answer proves that the controller granted nothing.
        lease_unknown = lease_requested and not (
            isinstance(error, HTTPException) and error.status_code < 500
        )
        try:
            if controller_lease_id:
                _held_controller_leases.discard(controller_lease_id)
                with contextlib.suppress(Exception):
                    await controller_api_request(
                        "DELETE", f"/ocr-leases/{quote(controller_lease_id, safe='')}"
                    )
                    lease_unknown = False
        finally:
            ocr_semaphore.release()
            if lease_unknown:
                schedule_controller_lease_reconcile()
        raise


_pending_slot_releases: set[asyncio.Task] = set()


async def release_ocr_slot(controller_lease_id: str | None = None) -> None:
    # Disconnects must not interrupt the controller DELETE or strand a local
    # semaphore permit. Retain a reference until the cleanup actually exits.
    cleanup = asyncio.create_task(_finish_ocr_slot_release(controller_lease_id))
    _pending_slot_releases.add(cleanup)
    cleanup.add_done_callback(_pending_slot_releases.discard)
    await asyncio.shield(cleanup)


async def _finish_ocr_slot_release(controller_lease_id: str | None) -> None:
    global ocr_active_count
    async with model_runtime_lock:
        try:
            if MODEL_CONTROL_MODE == "remote" and controller_lease_id:
                _held_controller_leases.discard(controller_lease_id)
                await controller_api_request(
                    "DELETE", f"/ocr-leases/{quote(controller_lease_id, safe='')}"
                )
        except Exception:
            # Keep the controller lease fail-closed.  By default leases do not
            # expire, so a transient release failure cannot permit an unsafe
            # switch while OCR may still be using GPU memory. This request has
            # ended, so reconciliation releases it once the controller answers.
            logger.exception("Failed to release controller OCR lease %s", controller_lease_id)
            schedule_controller_lease_reconcile()
        finally:
            ocr_active_count = max(0, ocr_active_count - 1)
            ocr_semaphore.release()


class OCRSlotReleaseGuard:
    """Run controller/local OCR-slot cleanup once across competing stream exits."""

    def __init__(self, controller_lease_id: str | None = None):
        self.controller_lease_id = controller_lease_id
        self._lock = asyncio.Lock()
        self._release_task: asyncio.Task | None = None

    async def release_once(self) -> None:
        async with self._lock:
            if self._release_task is None:
                self._release_task = asyncio.create_task(
                    release_ocr_slot(self.controller_lease_id)
                )
            release_task = self._release_task
        # A disconnect may cancel the body iterator while the response itself
        # is also unwinding.  Shield the single cleanup task so either caller
        # can finish waiting for the same controller/semaphore release.
        await asyncio.shield(release_task)


class OCRSlotStreamingResponse(StreamingResponse):
    """Tie an acquired OCR slot to the complete ASGI response lifecycle."""

    def __init__(self, *args, release_guard: OCRSlotReleaseGuard, **kwargs):
        super().__init__(*args, **kwargs)
        self._release_guard = release_guard

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            try:
                close_iterator = getattr(self.body_iterator, "aclose", None)
                if close_iterator is not None:
                    await close_iterator()
            except Exception:
                logger.exception("Failed to close Unlimited-OCR-2 response iterator")
            finally:
                await self._release_guard.release_once()


# PaddleX OCR's default serving configuration returns only the first 10
# images with HTTP 200. Keep older installations working after a Web upgrade.
PPOCR_PDF_WINDOW = 10


def _upstream_error(name: str, response: httpx.Response) -> HTTPException:
    """Pass on why one of our own adapters failed, for example the page number."""
    try:
        detail = response.json().get("detail")
    except (ValueError, AttributeError):
        detail = None
    reason = f": {detail.strip()[:500]}" if isinstance(detail, str) and detail.strip() else ""
    status = response.status_code
    return HTTPException(status if 400 <= status < 600 else 502, f"{name} service returned HTTP {status}{reason}")


async def _post_ocr_json(client, service_url, payload, name):
    try:
        response = await client.post(
            service_url, json=payload, headers={"Content-Type": "application/json"},
        )
    except httpx.TimeoutException as exc:
        raise HTTPException(504, f"{name} service request timed out") from exc
    except httpx.RequestError as exc:
        raise HTTPException(502, f"Could not connect to {name} service") from exc
    if response.status_code != 200:
        raise _upstream_error(name, response)
    try:
        data = response.json()
    except ValueError as exc:
        raise HTTPException(502, f"{name} service returned invalid JSON") from exc
    if not isinstance(data, dict):
        raise HTTPException(502, f"{name} service returned no document")
    return data


def _checked_paddle_result(data, parse, expected_pages):
    result = parse(data)
    count = len(result["layoutParsingResults"])
    if expected_pages is not None and count != expected_pages:
        raise HTTPException(502, f"Expected {expected_pages} PDF pages but received {count} from PaddleOCR")
    return result


async def _post_paddle(client, service_url, payload, parse, expected_pages):
    data = await _post_ocr_json(client, service_url, payload, "PaddleOCR")
    return _checked_paddle_result(data, parse, expected_pages)


async def _restructure_vl_document(client, service_url, payload, count):
    """Keep original physical page text even when VL moves a table to its first page."""
    # Request raw blocks once. Reformatting their HTML before sending them to
    # the document postprocessor would change the structure used for merging.
    layout = {**payload, "restructurePages": False, "formatBlockContent": False}
    raw = await _post_ocr_json(client, service_url, layout, "PaddleOCR")
    _checked_paddle_result(raw, parse_pipeline_response, count)
    # Keep page-local image names until the final response is assembled.
    pages = raw["result"]["layoutParsingResults"]
    inputs = []
    for page in pages:
        pruned = page.get("prunedResult")
        blocks = pruned.get("parsing_res_list") if isinstance(pruned, dict) else None
        if not isinstance(blocks, list) or any(not isinstance(block, dict) for block in blocks):
            raise HTTPException(502, "PaddleOCR-VL returned invalid page blocks for document processing")
        inputs.append({"prunedResult": pruned, "markdownImages": page["markdown"].get("images", {})})
    options = {
        "pages": inputs,
        "mergeTables": payload.get("mergeTables", True),
        "relevelTitles": payload.get("relevelTitles", True),
        "concatenatePages": False,
        "prettifyMarkdown": payload["prettifyMarkdown"],
        "showFormulaNumber": payload["showFormulaNumber"],
    }
    url = urlsplit(service_url)
    prefix = url.path.rstrip("/").rpartition("/")[0]
    endpoint = url._replace(path=f"{prefix}/restructure-pages").geturl()
    try:
        result = await _post_paddle(client, endpoint, options, parse_pipeline_response, count)
    except HTTPException as exc:
        if exc.status_code == 404:
            raise HTTPException(502, "The PaddleOCR-VL service does not provide /restructure-pages") from exc
        raise
    for source, page in zip(pages, result["layoutParsingResults"], strict=True):
        page["sourceTextBlocks"] = source["prunedResult"]["parsing_res_list"]
        for key in ("inputImage", "outputImages"):
            if key in source:
                page[key] = source[key]
    return result


async def _run_paddle_request(ocr_request: OCRRequest, raw_input: RawOCRInput, *, layout: bool) -> dict:
    model_id = "paddleocr-vl-1.8" if layout else "pp-ocrv6"
    name = "PaddleOCR-VL" if layout else "PP-OCRv6"
    service_url = PADDLE_SERVICE_URL if layout else PADDLE_OCR_SERVICE_URL
    build = build_pipeline_payload if layout else build_ppocr_payload
    parse = parse_pipeline_response if layout else parse_ppocr_response
    lease = await acquire_ocr_slot(
        model_id, f"{name} service is not ready. Switch to this model and wait for it to become ready.",
    )
    try:
        content = raw_input if isinstance(raw_input, bytes) else await run_in_threadpool(raw_input_to_bytes, raw_input)
        has_pages = ocr_request.fileType == 0 or (ocr_request.fileType is None and is_pdf(content))
        count = await run_in_threadpool(pdf_page_count, content) if has_pages else None
        timeout = PADDLE_REQUEST_TIMEOUT if PADDLE_REQUEST_TIMEOUT > 0 else None
        async with internal_client(timeout) as client:
            if layout or count is None or count <= PPOCR_PDF_WINDOW:
                # VL uses its native multi-page layout batch. Do not split it.
                encoded, file_type = await run_in_threadpool(prepare_service_input, ocr_request, content)
                payload = build(ocr_request, encoded, file_type)
                if layout and ocr_request.restructurePages and count and count > 1:
                    return await _restructure_vl_document(client, service_url, payload, count)
                return await _post_paddle(client, service_url, payload, parse, count)

            pages = []
            for start in range(0, count, PPOCR_PDF_WINDOW):
                end = min(start + PPOCR_PDF_WINDOW, count)
                part = await run_in_threadpool(pdf_slice, content, start, end)
                encoded = await run_in_threadpool(normalize_raw_input_to_base64, part)
                result = await _post_paddle(client, service_url, build(ocr_request, encoded, 0), parse, end - start)
                for index, page in enumerate(result["layoutParsingResults"], start):
                    page["page_index"] = index
                    page["prunedResult"]["page_index"] = index
                    pages.append(page)
            return _ppocr_document(pages)
    finally:
        await release_ocr_slot(lease)


async def run_ocr_request(ocr_request: OCRRequest, raw_input: RawOCRInput) -> dict:
    return await _run_paddle_request(ocr_request, raw_input, layout=True)


async def run_ppocrv6_request(ocr_request: OCRRequest, raw_input: RawOCRInput) -> dict:
    return await _run_paddle_request(ocr_request, raw_input, layout=False)


def _prepare_adapter_input(request, raw_input):
    encoded, file_type = prepare_service_input(request, raw_input)
    count = pdf_page_count(raw_input_to_bytes(raw_input)) if file_type == 0 else 1
    return encoded, file_type, count


def _check_document_result(data, name, expected):
    if not isinstance(data, dict) or not isinstance(data.get("markdown"), str):
        raise HTTPException(502, f"{name} service returned invalid document text")
    pages = data.get("layoutParsingResults")
    if not isinstance(pages, list) or not isinstance(data.get("images", {}), dict):
        raise HTTPException(502, f"{name} service returned an invalid document")
    if expected is not None and len(pages) != expected:
        raise HTTPException(502, f"Expected {expected} pages but received {len(pages)} from {name}")
    for page in pages:
        markdown = page.get("markdown") if isinstance(page, dict) else None
        if (not isinstance(markdown, dict) or not isinstance(markdown.get("text"), str)
                or not isinstance(markdown.get("images", {}), dict)):
            raise HTTPException(502, f"{name} service returned an invalid document page")
    return data


async def _run_document_adapter(request, raw_input, model_id, name, enabled, url, build):
    if not enabled:
        raise HTTPException(404, f"{name} is not enabled")
    lease = await acquire_ocr_slot(
        model_id, f"{name} service is not ready. Switch to this model and wait for it to become ready.",
    )
    try:
        content, file_type = await run_in_threadpool(
            lambda: normalize_input(raw_input_to_bytes(raw_input), request.fileType))
        # A reconstruction of the whole document needs all of its pages at once.
        limit = None if request.enhanceOnly else document_page_limit(model_id)
        count = await run_in_threadpool(pdf_page_count, content) if file_type == 0 else 1
        across_parts = limit is not None and count > limit and model_id == "ovisocr2" and (
            request.task is None or request.crossPageTables)
        if across_parts:
            # Tables may also continue from one part to the next.
            options = request.model_copy(update={"task": request.task or "document_auto", "crossPageTables": False})
        else:
            options = request
        timeout = PADDLE_REQUEST_TIMEOUT if PADDLE_REQUEST_TIMEOUT > 0 else None
        async with internal_client(timeout) as client:
            async def recognize_part(part, pages, options=options):
                encoded = await run_in_threadpool(base64.b64encode, part)
                payload = build(options, encoded.decode("ascii"), file_type)
                if inspect.isawaitable(payload):
                    payload = await payload
                data = await _post_ocr_json(client, url, payload, name)
                if model_id == "unlimited-ocr":
                    return parse_unlimited_ocr_response(data, pages)
                if model_id == "ovisocr2":
                    if options.task and data.get("task") != options.task:
                        raise HTTPException(503, "OvisOCR3 model service is outdated; rebuild/redeploy the OvisOCR3 image to enable document parsing")
                    if options.enhanceOnly:
                        # This request only regenerates the merged document from cached pages.
                        pages = 0
                return _check_document_result(data, name, pages)

            result = await in_parts(content, file_type, limit, recognize_part)
            if across_parts:
                await _join_tables_across_parts(result, content, options, recognize_part)
            return result
    finally:
        await release_ocr_slot(lease)


def document_page_limit(model_id: str) -> int | None:
    """How many pages the service of a model accepts in one request."""
    model = next((item for item in model_catalog() if item["id"] == model_id), {})
    limit = model.get("capabilities", {}).get("maxPages")
    return min(limit, model.get("recommendedPdfBatchSize") or limit) if limit else None


async def _join_tables_across_parts(result: dict, content: bytes, options, recognize_part) -> None:
    """Let OvisOCR3 reconstruct the tables of a document that was recognized in parts."""
    cached = [
        {key: page.get(key) for key in ("pageIndex", "task", "sourceHash", "rawOutput", "documentExtras")}
        for page in result["layoutParsingResults"]
    ]
    try:
        if len(cached) > OVISOCR3_PAGE_LIMITS["maxDocumentPages"]:
            raise HTTPException(413, f"Tables are only joined across pages in documents of up to {OVISOCR3_PAGE_LIMITS['maxDocumentPages']} pages")
        whole = await recognize_part(content, 0, options.model_copy(update={"enhanceOnly": True, "pageResults": cached}))
    except HTTPException as error:
        if error.status_code == 499:
            raise
        # The recognized pages are complete without this step.
        result["enhancement"] = {"status": "partial", "crossPageTables": [], "warnings": [{"message": str(error.detail)}]}
        return
    result["enhancement"] = whole.get("enhancement", {})
    if result["enhancement"].get("crossPageTables"):
        result["originalMarkdown"], result["markdown"] = result["markdown"], whole["markdown"]
        for key in ("images", "originalImages"):
            if whole.get(key):
                result.setdefault(key, {}).update(whole[key])


async def run_unlimited_ocr_request(ocr_request: OCRRequest, raw_input: RawOCRInput) -> dict:
    return await _run_document_adapter(
        ocr_request, raw_input, "unlimited-ocr", "Unlimited-OCR-2", ENABLE_UNLIMITED_OCR,
        UNLIMITED_OCR_SERVICE_URL, build_managed_unlimited_ocr_payload,
    )


async def run_ovisocr2_request(ocr_request: OCRRequest, raw_input: RawOCRInput) -> dict:
    return await _run_document_adapter(
        ocr_request, raw_input, "ovisocr2", "OvisOCR3", ENABLE_OVISOCR2,
        OVISOCR2_SERVICE_URL, build_ovisocr2_payload,
    )


async def run_hpd_parsing_request(ocr_request: OCRRequest, raw_input: RawOCRInput) -> dict:
    return await _run_document_adapter(
        ocr_request, raw_input, "hpd-parsing", "HPD-Parsing", ENABLE_HPD_PARSING,
        HPD_PARSING_SERVICE_URL, lambda _, encoded, kind: build_hpd_parsing_payload(encoded, kind),
    )


async def run_navidc_ocr_request(ocr_request: OCRRequest, raw_input: RawOCRInput) -> dict:
    return await _run_document_adapter(
        ocr_request, raw_input, "navidc-ocr", "NaviDC-OCR", ENABLE_NAVIDC_OCR,
        NAVIDC_OCR_SERVICE_URL, build_navidc_ocr_payload,
    )


async def stream_unlimited_ocr_events(
    ocr_request: OCRRequest,
    raw_input: RawOCRInput,
    controller_lease_id: str | None = None,
    release_guard: OCRSlotReleaseGuard | None = None,
):
    slot_release = release_guard or OCRSlotReleaseGuard(controller_lease_id)
    try:
        base64_data, file_type, count = await run_in_threadpool(_prepare_adapter_input, ocr_request, raw_input)
        payload = await build_managed_unlimited_ocr_payload(ocr_request, base64_data, file_type)
        stream_url = UNLIMITED_OCR_SERVICE_URL.rsplit("/", 1)[0] + "/ocr/stream"
        timeout = PADDLE_REQUEST_TIMEOUT if PADDLE_REQUEST_TIMEOUT > 0 else None

        async with internal_client(timeout) as client:
            async with client.stream(
                "POST",
                stream_url,
                json=payload,
                headers={"Content-Type": "application/json"},
            ) as resp:
                if resp.status_code != 200:
                    await resp.aread()
                    raise _upstream_error("Unlimited-OCR-2", resp)
                async for line in resp.aiter_lines():
                    if not line.strip():
                        continue
                    event = json.loads(line)
                    if not isinstance(event, dict):
                        raise HTTPException(502, "Invalid Unlimited-OCR-2 stream event")
                    kind = event.get("type")
                    if kind == "final":
                        result = _normalize_unlimited_document(event.get("result"), count)
                        if result != event["result"]:
                            line = json.dumps({**event, "result": result}, ensure_ascii=False)
                    yield line + "\n"
                    if kind in ("final", "error"):
                        return
                raise HTTPException(502, "Unlimited-OCR-2 stream ended without a final result")
    except HTTPException as error:
        yield json.dumps({"type": "error", "detail": error.detail}, ensure_ascii=False) + "\n"
    except Exception:
        logger.exception("Unlimited-OCR-2 stream proxy failed")
        yield json.dumps({"type": "error", "detail": "Unlimited-OCR-2 stream failed"}) + "\n"
    finally:
        await slot_release.release_once()


def validate_proxy_input_size(raw_input: RawOCRInput) -> int:
    if isinstance(raw_input, bytes):
        decoded_size = len(raw_input)
        encoded_size = ((decoded_size + 2) // 3) * 4
    else:
        data = normalize_raw_input_to_base64(raw_input)
        encoded_size = len(data)
        padding = 2 if data.endswith("==") else int(data.endswith("="))
        decoded_size = (encoded_size * 3) // 4 - padding
    if MAX_REQUEST_BYTES > 0 and decoded_size > MAX_REQUEST_BYTES:
        max_mb = MAX_REQUEST_BYTES / 1024 / 1024
        raise HTTPException(status_code=413, detail=f"OCR input is too large. Max upload size is {max_mb:.0f} MB.")
    return encoded_size


def parse_response(result: dict, ocr_request: OCRRequest) -> dict:
    """Add which pages were chosen, and misspelled parameters, which older versions ignored silently."""
    if ocr_request._pages:
        result = {**result, "pages": ocr_request._pages}
    if ocr_request._unknown:
        warning = f"Unknown parameters were ignored: {', '.join(ocr_request._unknown)}"
        result = {**result, "warnings": [*result.get("warnings", []), warning]}
    return result


@app.post("/api/parse", openapi_extra=unified_parse_openapi_extra())
async def parse_with_selected_model(request: Request):
    """Stable model-agnostic OCR endpoint selected by the modelId field."""
    try:
        ocr_request, raw_input = await parse_ocr_input(request)
        model_id = ocr_request.modelId or (ENGINE_SETTINGS.default if ENGINE_SETTINGS else DEFAULT_RUNTIME_MODEL_ID)
        validate_proxy_input_size(raw_input)
        if ENGINE_SETTINGS:
            engine = EXTERNAL_ENGINES.get(model_id)
            if engine is None:
                raise HTTPException(400, detail=f"Unknown or disabled modelId: {model_id}")
            content = raw_input_to_bytes(raw_input)
            file_type = ocr_request.fileType
            if file_type is None:
                file_type = 0 if is_pdf(content) else 1
            # External services have no local lifecycle or controller lease.
            # Keep the same bounded request concurrency as managed models.
            async def recognize_externally():
                global ocr_active_count
                async with ocr_semaphore:
                    ocr_active_count += 1
                    try:
                        options = ocr_request.model_dump(exclude_none=True)
                        return await in_parts(
                            content, file_type, engine.maxPages,
                            lambda part, _: recognize(engine, part, file_type, options),
                        )
                    finally:
                        ocr_active_count -= 1

            return parse_response(await until_disconnected(request, recognize_externally()), ocr_request)
        runners = {
            "paddleocr-vl-1.8": run_ocr_request,
            "pp-ocrv6": run_ppocrv6_request,
            "unlimited-ocr": run_unlimited_ocr_request,
            "ovisocr2": run_ovisocr2_request,
            "hpd-parsing": run_hpd_parsing_request,
            "navidc-ocr": run_navidc_ocr_request,
        }
        runner = runners.get(model_id)
        if runner is None or model_id not in MODEL_CATALOG_IDS:
            raise HTTPException(status_code=400, detail=f"Unknown or disabled modelId: {model_id}")
        logger.info("Received unified OCR request for model %s", model_id)
        return parse_response(await until_disconnected(request, runner(ocr_request, raw_input)), ocr_request)
    except HTTPException:
        raise
    except Exception as err:
        logger.exception("Unified OCR endpoint error")
        raise HTTPException(500, "Document recognition failed") from err


async def _proxy_document(request: Request, runner):
    try:
        options, raw = await parse_ocr_input(request)
        validate_proxy_input_size(raw)
        # Closing the page or a client timeout must free the graphics card.
        return await until_disconnected(request, runner(options, raw))
    except HTTPException:
        raise
    except Exception as error:
        logger.exception("OCR proxy failed for %s", request.url.path)
        raise HTTPException(500, "Document recognition failed") from error


@app.post("/api/paddleocr-vl-1.6", deprecated=True)
@app.post("/api/paddleocr-vl-1.8")
async def proxy_paddleocr_vl(request: Request):
    """Proxy request to PaddleOCR-VL Pipeline Service."""
    return await _proxy_document(request, run_ocr_request)


@app.post("/api/pp-ocrv6")
async def proxy_ppocrv6(request: Request):
    """Proxy request to PP-OCRv6 OCR Pipeline Service."""
    return await _proxy_document(request, run_ppocrv6_request)


@app.post("/api/unlimited-ocr")
async def proxy_unlimited_ocr(request: Request):
    """Proxy request to the optional Unlimited-OCR-2 adapter service."""
    return await _proxy_document(request, run_unlimited_ocr_request)


@app.post("/api/ovisocr3")
@app.post("/api/ovisocr2", include_in_schema=False)
async def proxy_ovisocr2(request: Request):
    """Proxy request to the optional OvisOCR3 vLLM adapter service."""
    return await _proxy_document(request, run_ovisocr2_request)


@app.post("/api/hpd-parsing")
async def proxy_hpd_parsing(request: Request):
    """Proxy a document to the optional official HPD-Parsing runtime."""
    return await _proxy_document(request, run_hpd_parsing_request)


@app.post("/api/navidc-ocr")
async def proxy_navidc_ocr(request: Request):
    """Proxy a document to the optional NaviDC-OCR runtime."""
    return await _proxy_document(request, run_navidc_ocr_request)


@app.post("/api/unlimited-ocr/stream")
async def proxy_unlimited_ocr_stream(request: Request):
    try:
        ocr_request, raw_image = await parse_ocr_input(request)
        base64_size = validate_proxy_input_size(raw_image)
        logger.info("Received streaming Unlimited-OCR-2 request. Base64 input size: %s bytes", base64_size)
        if not ENABLE_UNLIMITED_OCR:
            raise HTTPException(status_code=404, detail="Unlimited-OCR-2 is not enabled")
        controller_lease_id = await acquire_ocr_slot(
            "unlimited-ocr",
            "Unlimited-OCR-2 service is not ready. Switch to this model and wait for it to become ready.",
        )
        release_guard = OCRSlotReleaseGuard(controller_lease_id)
        return OCRSlotStreamingResponse(
            stream_unlimited_ocr_events(
                ocr_request,
                raw_image,
                controller_lease_id,
                release_guard,
            ),
            release_guard=release_guard,
            media_type="application/x-ndjson",
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Unlimited-OCR-2 Stream Proxy Error")
        raise HTTPException(500, "Document recognition failed") from e


if __name__ == "__main__":
    import uvicorn

    logger.info("Starting server. Target Pipeline: %s", PADDLE_SERVICE_URL)
    # Recognition can take long. Cancel it before Docker kills the process after
    # ten seconds, so that the model is released.
    uvicorn.run(app, host=PANDOCR_HOST, port=PANDOCR_PORT, timeout_graceful_shutdown=6)
