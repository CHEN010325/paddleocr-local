"""User-managed OCR services, independent of the UI and model controllers.

Adapters accept file bytes and options and return the WebUI's document schema.
Adding a wire protocol requires one adapter and an ADAPTERS registry entry.
"""
import asyncio
import base64
import io
import json
import logging
import os
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ocr_assets import rewrite_image_references

logger = logging.getLogger(__name__)


class EngineConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}$")
    label: str = Field(min_length=1, max_length=120)
    protocol: Literal["openai", "paddle", "unified"]
    url: str
    model: str = ""
    apiKeyEnv: str = ""
    healthUrl: str | None = None
    timeout: float = Field(default=300, gt=0, le=7200, allow_inf_nan=False)
    maxTokens: int = Field(default=8192, ge=1, le=131072)
    # Recognition must not vary between runs. null leaves the choice to the service.
    temperature: float | None = Field(default=0, ge=0, le=2, allow_inf_nan=False)
    topP: float | None = Field(default=None, gt=0, le=1, allow_inf_nan=False)
    # More request fields of one service, for example {"repetition_penalty": 1.05}.
    extraBody: dict = Field(default_factory=dict)
    prompt: str = "Recognize all text in this document image and return Markdown. Preserve tables and formulas."
    pdfDpi: int = Field(default=150, ge=72, le=300)
    maxPages: int = Field(default=50, ge=1, le=500)
    maxPixels: int = Field(default=20000000, ge=1, le=60000000)

    @model_validator(mode="after")
    def validate_connection(self):
        for value in (self.url, self.healthUrl):
            if value is None:
                continue
            parsed = urlsplit(value)
            # Accessing port validates malformed and out-of-range ports now,
            # instead of crashing the first recognition request.
            _ = parsed.port
            if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
                raise ValueError("Service URLs must be HTTP(S), without credentials or fragments")
        if self.protocol == "openai" and not self.model.strip():
            raise ValueError("OpenAI-compatible engines require a model name")
        if reserved := {"model", "messages", "stream", "n"} & self.extraBody.keys():
            raise ValueError(f"extraBody must not contain {', '.join(sorted(reserved))}")
        return self

    def headers(self):
        if not self.apiKeyEnv:
            return {}
        key = os.getenv(self.apiKeyEnv, "").strip()
        if not key:
            raise HTTPException(503, f"OCR service API key environment variable {self.apiKeyEnv} is not set")
        if not (key.isascii() and key.isprintable()):
            # Copied keys can carry invisible characters that no HTTP header may contain.
            raise HTTPException(503, f"The API key in environment variable {self.apiKeyEnv} contains invalid characters")
        return {"Authorization": f"Bearer {key}"}

    def public(self):
        # Connection URLs and credentials are deliberately server-side only.
        return {
            "id": self.id, "name": self.model or self.label, "label": self.label,
            "kind": "document_parsing", "endpoint": "/api/parse",
            "managed": False, "protocol": self.protocol,
            "capabilities": {"pdf": True, "streaming": False, "maxPages": self.maxPages,
                             "layoutOptions": self.protocol == "paddle"},
        }


class EngineSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    default: str
    engines: list[EngineConfig] = Field(min_length=1, max_length=50)

    @model_validator(mode="after")
    def validate_ids(self):
        ids = [engine.id for engine in self.engines]
        if len(set(ids)) != len(ids) or self.default not in ids:
            raise ValueError("Engine IDs must be unique and default must name an engine")
        return self


def load_engine_settings(path: str) -> EngineSettings | None:
    if not path:
        return None
    # Invalid explicit configuration must fail startup, never deploy a fallback model.
    return EngineSettings.model_validate(json.loads(Path(path).read_text(encoding="utf-8-sig")))


def document_result(pages: list[dict], image_prefix: str = "", *, document_images=None) -> dict:
    """Keep page text, embedded image references and document assets consistent."""
    if not isinstance(pages, list) or not pages:
        raise HTTPException(502, "OCR service returned no document pages")
    images = dict(document_images or {})
    normalized = []
    for index, page in enumerate(pages, 1):
        if not isinstance(page, dict) or not isinstance(page.get("markdown"), dict) or not isinstance(page["markdown"].get("text"), str):
            raise HTTPException(502, "OCR service returned an invalid document page")
        markdown = page["markdown"]
        page_images = markdown.get("images", {})
        if not isinstance(page_images, dict):
            raise HTTPException(502, "OCR service returned invalid page images")
        names = {}
        for source, payload in page_images.items():
            target = f"{image_prefix}_{source}" if image_prefix else source
            if target in images and images[target] != payload:
                target = f"page_{index}/{target}"
                while target in images and images[target] != payload:
                    target = f"page_{index}/{target}"
            images[target] = payload
            names[source] = target
        if any(src != dst for src, dst in names.items()):
            markdown = {**markdown, "text": rewrite_image_references(markdown["text"], names),
                        "images": {names[src]: data for src, data in page_images.items()}}
            page = {**page, "markdown": markdown}
        normalized.append(page)
    return {"markdown": "\n\n".join(page["markdown"]["text"] for page in normalized),
            "images": images, "layoutParsingResults": normalized}


def join_documents(parts: list[tuple[int, dict]], total: int) -> dict:
    """Make one document of the results for consecutive page ranges of it.

    ``parts`` holds the number of pages before each part and its result.
    """
    merged = {**parts[0][1], "images": {}, "layoutParsingResults": []}
    texts = []
    for number, (first, part) in enumerate(parts, 1):
        images = dict(part.get("images") or {})
        for page in part["layoutParsingResults"]:
            images.update(page["markdown"].get("images") or {})
        # Every part counts its pages, and names its images, from one.
        names = {name: f"part_{number}/{name}" if number > 1 else name for name in images}
        merged["images"].update({names[name]: data for name, data in images.items()})
        if part["markdown"]:
            texts.append(rewrite_image_references(part["markdown"], names))
        for page in part["layoutParsingResults"]:
            markdown = page["markdown"]
            page = {**page, "markdown": {
                **markdown, "text": rewrite_image_references(markdown["text"], names),
                "images": {names[name]: data for name, data in (markdown.get("images") or {}).items()},
            }}
            for key in ("pageIndex", "page_index"):
                if type(page.get(key)) is int:
                    page[key] += first
            if "page_count" in page:
                page["page_count"] = total
            merged["layoutParsingResults"].append(page)
        if number > 1:
            for key in ("taskResults", "rawOutputs"):
                if isinstance(merged.get(key), list) and isinstance(part.get(key), list):
                    merged[key] = [*merged[key], *part[key]]
    ruled = any("\n\n---\n\n" in text for text in texts)
    merged["markdown"] = ("\n\n---\n\n" if ruled else "\n\n").join(texts)
    return merged


async def in_parts(content: bytes, file_type: int, limit: int | None, recognize_part) -> dict:
    """Recognize a document that has more pages than its service accepts at once."""
    from ocr_pages import page_count, pdf_slice

    count = await asyncio.to_thread(page_count, content) if file_type == 0 else 1
    if not limit or count <= limit:
        return await recognize_part(content, count)
    parts = []
    for first in range(0, count, limit):
        end = min(first + limit, count)
        try:
            part = await asyncio.to_thread(pdf_slice, content, first, end)
            parts.append((first, await recognize_part(part, end - first)))
        except HTTPException as error:
            raise HTTPException(error.status_code, f"Pages {first + 1}-{end}: {error.detail}") from error
    return join_documents(parts, count)


async def post_json(client, config, payload):
    try:
        response = await client.post(config.url, json=payload, headers=config.headers())
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError("Expected an object")
        return data
    except httpx.TimeoutException as exc:
        raise HTTPException(504, "OCR service request timed out") from exc
    except httpx.HTTPStatusError as exc:
        # Do not expose upstream bodies, which can contain connection credentials.
        raise HTTPException(502, f"OCR service returned HTTP {exc.response.status_code}") from exc
    except httpx.RequestError as exc:
        raise HTTPException(502, "Could not connect to OCR service") from exc
    except ValueError as exc:
        raise HTTPException(502, "OCR service returned invalid JSON") from exc


async def document_adapter(client, config, content, file_type, options):
    from ocr_pages import page_count

    expected = (await asyncio.to_thread(page_count, content, config.maxPages, limit_status=413)
                if file_type == 0 else 1)
    encoded = await asyncio.to_thread(base64.b64encode, content)
    payload = {**options, "file": encoded.decode(), "fileType": file_type}
    payload.pop("image", None)
    payload.pop("modelId", None)
    if config.protocol == "unified":
        payload["image"] = payload.pop("file")
    if config.model and config.protocol == "unified":
        payload["modelId"] = config.model
    data = await post_json(client, config, payload)
    result = data.get("result", {}) if config.protocol == "paddle" else data
    pages = result.get("layoutParsingResults") if isinstance(result, dict) else None
    images = data.get("images", {}) if config.protocol == "unified" else {}
    if not isinstance(images, dict):
        raise HTTPException(502, "OCR service returned invalid document images")
    normalized = document_result(pages, document_images=images)
    if len(pages) != expected:
        raise HTTPException(502, f"OCR service returned {len(pages)} pages, expected {expected}")
    if config.protocol == "unified":
        # An upstream merge can deliberately differ from the per-page text.
        for key, kind in (("markdown", str), ("originalMarkdown", str), ("originalImages", dict),
                          ("enhancement", dict), ("task", str), ("sourceOrder", dict)):
            if key in data:
                if not isinstance(data[key], kind):
                    raise HTTPException(502, f"OCR service returned invalid {key}")
                normalized[key] = data[key]
        # If upstream just concatenated its pages, use the same separators
        # with the renamed references. Never regenerate a genuine merged table.
        mapped = normalized["layoutParsingResults"]
        if "markdown" in data and any(a is not b for a, b in zip(pages, mapped, strict=True)):
            for separator in ("\n\n", "\n\n---\n\n"):
                if data["markdown"] == separator.join(p["markdown"]["text"] for p in pages):
                    normalized["markdown"] = separator.join(p["markdown"]["text"] for p in mapped)
                    break
    return normalized


def image_pages(content, file_type, config):
    """Render lazily, limiting page count and pixels before allocating pixmaps."""
    if file_type == 0:
        from ocr_pages import page_count, render_pages
        count = page_count(content, config.maxPages, limit_status=413)
        for index in range(count):
            page, = render_pages(content, dpi=config.pdfDpi, max_pages=config.maxPages, max_pixels=config.maxPixels,
                                 start=index, limit=1, limit_status=413)
            try:
                output = io.BytesIO()
                page.save(output, format="PNG")
                size = page.size
            finally:
                page.close()
            yield output.getvalue(), *size
    else:
        from ocr_pages import load_image
        output = io.BytesIO()
        with load_image(content, config.maxPixels) as page:
            page.save(output, format="PNG")
            size = page.size
        yield output.getvalue(), *size


def openai_payload(config, png):
    content = [{"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png).decode()}}]
    # Some OCR models are trained on pictures alone, and any instruction confuses them.
    if config.prompt.strip():
        content.insert(0, {"type": "text", "text": config.prompt})
    payload = {
        "model": config.model, "max_tokens": config.maxTokens,
        "messages": [{"role": "user", "content": content}],
    }
    if config.temperature is not None:
        payload["temperature"] = config.temperature
    if config.topP is not None:
        payload["top_p"] = config.topP
    payload.update(config.extraBody)
    # Newer OpenAI models accept only this name for the limit.
    if "max_completion_tokens" in config.extraBody:
        payload.pop("max_tokens", None)
    return {key: value for key, value in payload.items() if value is not None}


def openai_text(data):
    """Text of a finished answer. An empty one is a blank page only when the model chose to stop."""
    try:
        choice = data["choices"][0]
        text = choice["message"]["content"]
        reason = choice.get("finish_reason")
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        raise HTTPException(502, "OCR service returned no recognition text") from exc
    if reason == "length":
        raise HTTPException(502, "OCR output was truncated; increase maxTokens or reduce page size")
    if text is None and reason == "stop":
        text = ""
    if not isinstance(text, str) or (not text.strip() and reason != "stop"):
        raise HTTPException(502, "OCR service returned no recognition text")
    return text


async def openai_adapter(client, config, content, file_type, options):
    from starlette.concurrency import run_in_threadpool
    pages = []
    iterator = image_pages(content, file_type, config)
    try:
        while True:
            page = await run_in_threadpool(next, iterator, None)
            if page is None:
                break
            png, width, height = page
            payload = await run_in_threadpool(openai_payload, config, png)
            text = openai_text(await post_json(client, config, payload))
            pages.append({"pageIndex": len(pages), "width": width, "height": height,
                          "markdown": {"text": text, "images": {}}, "prunedResult": {}})
    finally:
        iterator.close()
    return document_result(pages)


ADAPTERS = {"openai": openai_adapter, "paddle": document_adapter, "unified": document_adapter}


async def recognize(config, content, file_type, options):
    if file_type not in (0, 1):
        raise HTTPException(400, "fileType must be 0 (PDF) or 1 (image)")
    async with httpx.AsyncClient(timeout=config.timeout, follow_redirects=False) as client:
        try:
            return await asyncio.wait_for(
                ADAPTERS[config.protocol](client, config, content, file_type, options),
                timeout=config.timeout,
            )
        except asyncio.TimeoutError as exc:
            raise HTTPException(504, "OCR service request timed out") from exc


async def engine_status(config):
    ready = True
    state = "configured"
    try:
        headers = config.headers()
        if config.healthUrl:
            async with httpx.AsyncClient(timeout=5, follow_redirects=False) as client:
                response = await client.get(config.healthUrl, headers=headers)
                ready = response.is_success
                state = "ready" if ready else "unavailable"
    except Exception as error:
        # One broken engine must not hide the state of the others.
        if not isinstance(error, (httpx.RequestError, HTTPException)):
            logger.exception("Could not check OCR engine %s", config.id)
        ready, state = False, "unavailable"
    return {"id": config.id, "managed": False, "ready": ready, "running": ready,
            "state": state, "containers": []}
