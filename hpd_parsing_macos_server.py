"""HPD-Parsing Transformers/MPS OpenAI-compatible server for Apple Silicon."""

import asyncio
import base64
import importlib.util
import inspect
import io
import logging
import os
import tempfile
import threading
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from PIL import Image

DEFAULT_MODEL_ID = "PaddlePaddle/HPD-Parsing"
MODEL_ID = os.getenv("HPD_PARSING_MODEL_NAME", DEFAULT_MODEL_ID)
MODEL_REVISION = os.getenv("HPD_PARSING_MODEL_REVISION") or (
    "91de80054c23ab4238e3d7073fa2b83c2a7e301e" if MODEL_ID == DEFAULT_MODEL_ID else None
)
MODEL_NAME = os.getenv("HPD_PARSING_SERVED_MODEL_NAME", "HPD-Parsing")
MAX_TOKENS = max(1, int(os.getenv("HPD_PARSING_MAX_TOKENS", "8000")))
USE_MTP = os.getenv("HPD_PARSING_USE_MTP", "0").lower() in {"1", "true", "yes"}
MODEL_CACHE = os.getenv("HPD_PARSING_HF_HOME", str(Path("model_cache_hpd_parsing_macos").resolve()))
os.environ.setdefault("HF_HOME", MODEL_CACHE)
os.environ.setdefault("MAX_PATCHES_WITH_RESIZE", "true")

logger = logging.getLogger("hpd-parsing-macos")
_runtime = None
_lock = threading.Lock()


def load_runtime():
    """Caller holds the device lock or is running the single startup hook."""
    global _runtime
    if _runtime is not None:
        return _runtime
    import torch
    import transformers.modeling_utils as modeling_utils
    from huggingface_hub import snapshot_download
    from transformers import AutoModel, AutoTokenizer

    device = os.getenv("HPD_PARSING_DEVICE", "mps" if torch.backends.mps.is_available() else "cpu")
    dtype = getattr(torch, os.getenv("HPD_PARSING_DTYPE", "float16"))
    # The checkpoint includes custom Python code. Pin both the preprocessing
    # module and the model to the same revision without modifying sys.path.
    if Path(MODEL_ID).is_dir():
        model_path = str(Path(MODEL_ID).resolve())
    else:
        if not MODEL_REVISION:
            raise RuntimeError("Set HPD_PARSING_MODEL_REVISION for a custom remote model")
        model_path = snapshot_download(MODEL_ID, revision=MODEL_REVISION, cache_dir=MODEL_CACHE)
    spec = importlib.util.spec_from_file_location("hpd_image_preprocess", Path(model_path) / "image_preprocess.py")
    preprocess = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(preprocess)

    # HPD's custom InternVL class targets Transformers 4.x. Transformers 5.x
    # expects this attribute during generation.
    base = modeling_utils.PreTrainedModel
    temporary_default = not hasattr(base, "all_tied_weights_keys")
    if temporary_default:
        base.all_tied_weights_keys = {}
    try:
        model = AutoModel.from_pretrained(model_path, trust_remote_code=True, dtype=dtype).eval().to(device)
    finally:
        if temporary_default:
            del base.all_tied_weights_keys
    if not isinstance(getattr(model, "all_tied_weights_keys", None), dict):
        model.all_tied_weights_keys = {}
    tokenizer = AutoTokenizer.from_pretrained(model_path, trust_remote_code=True, use_fast=False)
    if USE_MTP and hasattr(model, "load_mtp_weights"):
        model.load_mtp_weights()
    _runtime = model, tokenizer, preprocess, dtype, device
    return _runtime


@asynccontextmanager
async def lifespan(_: FastAPI):
    await asyncio.to_thread(load_runtime)
    yield


app = FastAPI(title="HPD-Parsing macOS runtime", docs_url=None, redoc_url=None, lifespan=lifespan)


def decode_image(url: str) -> Image.Image:
    metadata, separator, data = url.partition(",")
    if not separator or not metadata.startswith("data:image/") or not metadata.endswith(";base64"):
        raise ValueError("Only base64 image data URLs are supported")
    with Image.open(io.BytesIO(base64.b64decode(data, validate=True))) as image:
        return image.convert("RGB")


@contextmanager
def hpd_cache_compat(model):
    """Adapt HPD's absolute prefix lengths to Transformers' removal-count API.

    Only the checkpoint's own import is rebound, under the generation lock.
    This preserves the serial, low-memory fork path and the optional MTP path.
    """
    module = inspect.getmodule(type(model))
    cache_type = getattr(module, "DynamicCache", None)
    if (type(model).__name__ != "InternVLChatModel" or cache_type is None or
            "tokens_to_remove" not in inspect.signature(cache_type.crop).parameters):
        yield
        return

    class PrefixCache(cache_type):
        def crop(self, max_length):
            delta = max_length - self.get_seq_length() if max_length >= 0 else max_length
            if delta < 0:
                super().crop(delta)

    module.DynamicCache = PrefixCache
    try:
        yield
    finally:
        module.DynamicCache = cache_type


@contextmanager
def truncation_watch(model):
    """Collect branches that ended at the token limit; the checkpoint does not report them."""
    truncated = []
    decode = model._decode_from

    def watched(cache, first_embeds, eos_ids, max_new_tokens, *args, **kwargs):
        result = decode(cache, first_embeds, eos_ids, max_new_tokens, *args, **kwargs)
        tokens = result[0]
        if len(tokens) >= max_new_tokens and tokens[-1] not in eos_ids:
            truncated.append(len(tokens))
        return result

    model._decode_from = watched
    try:
        yield truncated
    finally:
        model._decode_from = decode


def generate(image: Image.Image, prompt: str, max_tokens: int) -> tuple[str, str]:
    """Return the text and the OpenAI finish reason."""
    model, tokenizer, preprocess, dtype, device = load_runtime()
    # The official tiler opens its input by filename. Close the writer first.
    with tempfile.TemporaryDirectory(prefix="hpd-page-") as folder:
        filename = Path(folder) / "page.png"
        image.save(filename, format="PNG")
        pixel_values = preprocess.load_image(str(filename)).to(dtype=dtype, device=device)
    with hpd_cache_compat(model), truncation_watch(model) as truncated:
        text = model.generate_hpd(
            tokenizer, pixel_values, prompt, {"max_new_tokens": max_tokens},
            use_mtp=USE_MTP, num_speculative_tokens=6, batch_children=False,
        )
    return text, "length" if truncated else "stop"


@app.get("/health")
async def health():
    if _runtime is None:
        raise HTTPException(503, "HPD-Parsing is not ready")
    device = str(_runtime[-1]).split(":")[0]
    return {"status": "ok", "model": MODEL_NAME, "backend": f"transformers-{device}"}


@app.get("/v1/models")
async def models():
    return {"object": "list", "data": [{"id": MODEL_NAME, "object": "model", "owned_by": "paddlepaddle"}]}


@app.post("/v1/chat/completions")
def chat(payload: dict):
    # FastAPI dispatches a synchronous handler to its worker pool. Cancelling
    # the client cannot release the GPU lock while generation is still running.
    messages = payload.get("messages")
    if not isinstance(messages, list) or not messages or not isinstance(messages[-1], dict):
        raise HTTPException(400, "HPD requires a message with image content")
    content = messages[-1].get("content")
    if not isinstance(content, list) or not all(isinstance(item, dict) for item in content):
        raise HTTPException(400, "HPD requires image content")
    image = next((item.get("image_url") for item in content if item.get("type") == "image_url"), None)
    if not isinstance(image, dict) or not isinstance(image.get("url"), str):
        raise HTTPException(400, "Missing image_url")
    prompt = next((item.get("text") for item in content if item.get("type") == "text"), "document parsing with fork.")
    tokens = payload.get("max_tokens", MAX_TOKENS)
    if type(tokens) is not int or tokens < 1 or not isinstance(prompt, str):
        raise HTTPException(422, "Expected a text prompt and a positive max_tokens")
    with _lock:
        try:
            decoded = decode_image(image["url"])
        except (ValueError, OSError, Image.DecompressionBombError) as exc:
            raise HTTPException(400, "Unsupported or corrupt image") from exc
        with decoded:
            try:
                text, reason = generate(decoded, prompt, min(tokens, MAX_TOKENS))
            except Exception as exc:
                logger.exception("HPD-Parsing inference failed")
                raise HTTPException(500, "HPD-Parsing inference failed") from exc
    return {"id": "hpd-macos", "object": "chat.completion", "choices": [
        {"index": 0, "message": {"role": "assistant", "content": str(text)}, "finish_reason": reason}
    ]}
