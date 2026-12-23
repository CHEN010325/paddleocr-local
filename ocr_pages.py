"""PDF rasterization shared by local OCR adapters.

Do not pass a live MuPDF document or page across an await or between workers.
Each process sends native PDF work to one dedicated thread. Callers own the
returned PIL images and release each bounded group after inference.
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import wraps
import threading

import anyio
import fitz
from fastapi import HTTPException
from PIL import Image


_worker = threading.local()


async def run_inference(function, *args, **kwargs):
    """Keep images and the caller's device lock alive until native inference ends."""
    job = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
    try:
        return await asyncio.shield(job)
    except asyncio.CancelledError:
        # A second cancellation (shutdown after disconnect) must not release
        # the device or close a page that the native thread is still reading.
        with anyio.CancelScope(shield=True):
            while not job.done():
                try:
                    await asyncio.shield(job)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            if not job.cancelled():
                job.exception()
        raise


def input_file_type(value) -> int | None:
    if value in (None, ""):
        return None
    if str(value) not in ("0", "1"):
        raise HTTPException(422, "fileType must be 0 (PDF) or 1 (image)")
    return int(value)


def _init_worker():
    _worker.active = True


_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pdf", initializer=_init_worker)


def on_pdf_worker(function):
    @wraps(function)
    def call(*args, **kwargs):
        if getattr(_worker, "active", False):
            return function(*args, **kwargs)
        return _pool.submit(function, *args, **kwargs).result()

    return call


@contextmanager
def _open_pdf(data, max_pages, limit_status):
    try:
        with fitz.open(stream=data, filetype="pdf") as doc:
            if max_pages is not None and len(doc) > max_pages:
                raise HTTPException(limit_status, f"PDF exceeds the {max_pages}-page request limit")
            if doc.needs_pass or not len(doc):
                raise HTTPException(400, "PDF is encrypted or empty")
            yield doc
    except (ValueError, RuntimeError, fitz.FileDataError) as exc:
        raise HTTPException(400, "Unsupported PDF or corrupt file") from exc


@on_pdf_worker
def page_count(data: bytes, max_pages: int | None = None, *, limit_status=400) -> int:
    with _open_pdf(data, max_pages, limit_status) as doc:
        return len(doc)


@on_pdf_worker
def pdf_slice(data: bytes, start: int, end: int) -> bytes:
    """Copy [start, end) without rasterizing or sharing native state across awaits."""
    with _open_pdf(data, None, 400) as source, fitz.open() as part:
        if not 0 <= start < end <= len(source):
            raise HTTPException(400, "Invalid PDF page range")
        part.insert_pdf(source, from_page=start, to_page=end - 1)
        return part.tobytes()


def _page_raster(page, dpi, max_edge):
    scale = dpi / 72
    if max_edge and max_edge > 0:
        scale = min(scale, max_edge / max(page.rect.width, page.rect.height))
    matrix = fitz.Matrix(scale, scale)
    bounds = (page.rect * matrix).irect
    return matrix, bounds.width * bounds.height


@on_pdf_worker
def render_pngs(data: bytes, *, dpi: int, max_pages: int, max_pixels: int, max_edge=None) -> list[bytes]:
    """Preflight the full request when a model requires all input pages together."""
    with _open_pdf(data, max_pages, 413) as doc:
        rasters = [_page_raster(page, dpi, max_edge) for page in doc]
        total = sum(pixels for _, pixels in rasters)
        if any(pixels < 1 for _, pixels in rasters) or (max_pixels > 0 and total > max_pixels):
            raise HTTPException(413, f"PDF would render {total:,} pixels. Reduce the batch size or DPI.")
        return [
            page.get_pixmap(matrix=matrix, alpha=False, colorspace=fitz.csRGB).tobytes("png")
            for page, (matrix, _) in zip(doc, rasters, strict=True)
        ]


@on_pdf_worker
def render_pages(
    data: bytes,
    *,
    dpi: int,
    max_pages: int,
    max_pixels: int,
    start=0,
    limit=None,
    max_edge=None,
    batch_pixels=None,
    limit_status=400,
) -> list[Image.Image]:
    """Check exact raster bounds first. A memory-limited batch may return fewer pages."""
    pages = []
    used = 0
    try:
        with _open_pdf(data, max_pages, limit_status) as doc:
            stop = len(doc) if limit is None else min(len(doc), start + limit)
            for index in range(max(0, start), stop):
                page = doc[index]
                matrix, pixels = _page_raster(page, dpi, max_edge)
                if pixels < 1 or pixels > max_pixels:
                    raise HTTPException(
                        413, f"Page {index + 1} exceeds the {max_pixels:,}-pixel rendering limit"
                    )
                if batch_pixels and pages and used + pixels > batch_pixels:
                    break
                pix = page.get_pixmap(matrix=matrix, alpha=False, colorspace=fitz.csRGB)
                pages.append(Image.frombytes("RGB", (pix.width, pix.height), pix.samples))
                used += pixels
                del pix
    except BaseException:
        for page in pages:
            page.close()
        raise
    return pages
