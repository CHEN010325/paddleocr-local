"""PDF rasterization shared by local OCR adapters.

Do not pass a live MuPDF document or page across an await or between workers.
Each process sends native PDF work to one dedicated thread. Callers own the
returned PIL images and release each bounded group after inference.
"""

import asyncio
import contextvars
import io
import logging
import os
import re
import signal
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import wraps
import threading

import anyio
import fitz
from fastapi import HTTPException
from PIL import Image, ImageOps


logger = logging.getLogger(__name__)
_worker = threading.local()
_request_id = contextvars.ContextVar("request_id", default="-")

# Open pages and health checks ask for these every few seconds.
ROUTINE_PATHS = {"/health", "/healthz", "/readyz", "/ready", "/model-runtime", "/api/model-runtime"}


class _LogContext(logging.Filter):
    def filter(self, record):
        record.request_id = _request_id.get()
        if record.name != "uvicorn.access" or not isinstance(record.args, tuple) or len(record.args) != 5:
            return True
        _, method, path, _, status = record.args
        return not (method == "GET" and str(path).partition("?")[0] in ROUTINE_PATHS and int(status) < 400)


def configure_logging(level: str = "") -> None:
    """Give all messages of a service, those of Uvicorn included, a time and the id of their request."""
    number = logging.getLevelName((level or "INFO").strip().upper())
    logging.basicConfig()
    root = logging.getLogger()
    root.setLevel(number if isinstance(number, int) else logging.INFO)
    if not isinstance(number, int):
        logger.warning("Unknown log level %r; using INFO", level)
    formatter = logging.Formatter("%(asctime)s %(levelname)s [%(request_id)s] %(name)s: %(message)s", "%Y-%m-%dT%H:%M:%S%z")
    for name in ("", "uvicorn", "uvicorn.access"):
        for handler in logging.getLogger(name).handlers:
            handler.setFormatter(formatter)
            if not any(isinstance(item, _LogContext) for item in handler.filters):
                handler.addFilter(_LogContext())


def request_id_header() -> dict[str, str]:
    """Header that lets the next service log under the same id."""
    return {} if _request_id.get() == "-" else {"X-Request-ID": _request_id.get()}


class RequestLog:
    """Give every request an id, returned as X-Request-ID, that its log lines carry."""

    def __init__(self, app, level: str = ""):
        self.app, self.level = app, level

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            configure_logging(self.level)  # Uvicorn has set up its own handlers by now.
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        supplied = dict(scope["headers"]).get(b"x-request-id", b"").decode("latin-1")
        identifier = supplied if re.fullmatch(r"[\w-]{1,64}", supplied, re.ASCII) else uuid.uuid4().hex[:12]
        token = _request_id.set(identifier)

        async def send_with_id(message):
            if message["type"] == "http.response.start":
                headers = [item for item in message.get("headers", []) if item[0].lower() != b"x-request-id"]
                message = {**message, "headers": [*headers, (b"x-request-id", identifier.encode())]}
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        finally:
            _request_id.reset(token)


def check_engine(error: BaseException):
    """Restart the service when its inference engine has died.

    vLLM cannot recover from this error. Without a restart every request would
    fail while the health check still reports a loaded model. Docker and the
    controllers start the process again.
    """
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if type(error).__name__ == "EngineDeadError":
            logger.critical("The inference engine stopped unexpectedly; restarting the service")
            os.kill(os.getpid(), signal.SIGTERM)
            raise HTTPException(503, "The inference engine stopped unexpectedly. The model service is restarting.")
        error = error.__cause__ or error.__context__


# Without this, a model that repeats itself goes on until its output limit. The
# official HPD-Parsing values with twice the count, which spares the rows of an empty form.
REPETITION_DETECTION = {"min_pattern_size": 64, "max_pattern_size": 128, "min_count": 20}
REPETITION_WARNING = {
    "code": "repeated-output",
    "message": "The model repeated itself on this page. The repetition was removed, and text may be missing.",
}


class RepeatedOutput(str):
    """Text after which the model only repeated itself, without the repetition."""


def repeated_tail(text: str, max_period: int, min_chars: int, min_times: int) -> tuple[int, int] | None:
    """Where a text begins to repeat one piece until its end, and the length of that piece."""
    last = len(text) - 1
    for period in range(1, min(max_period, last) + 1):
        index = last
        while index >= period and text[index] == text[index - period]:
            index -= 1
        start = index + 1 - period
        total = len(text) - start
        if index < last and total >= min_chars and total // period >= min_times:
            return start, period
    return None


def without_repetition(text: str) -> RepeatedOutput | None:
    """What the model wrote before it repeated itself until it was stopped; None if it did not."""
    text = text.rstrip()
    found = repeated_tail(text, max_period=1000, min_chars=800, min_times=10)
    if not found:
        return None
    end, lower = sum(found), text.lower()
    table = lower.rfind("<table", 0, end)
    if table > lower.rfind("</table", 0, end):
        # An open table would take in everything that follows it. Finish the row the repetition is in.
        row, cell = (lower.find(tag, max(table, end - 5)) for tag in ("</tr>", "</td>"))
        if row >= 0:
            text = f"{text[:row]}</tr></table>"
        else:
            text = f"{text[:cell]}</td></tr></table>" if cell >= 0 else text[:table]
    else:
        text = text[:end]
    if text.count("$$") % 2:
        text += "\n$$"
    return RepeatedOutput(text.strip())


async def stop_if_disconnected(request):
    """End work between two pages when nobody is waiting for the result."""
    if await request.is_disconnected():
        raise HTTPException(499, "The client closed the request")


async def run_cancellable(request, function, *args, **kwargs):
    """Run a long native job that calls ``cancelled()`` between its steps."""
    disconnected = threading.Event()

    async def watch():
        while not await request.is_disconnected():
            await asyncio.sleep(1)
        disconnected.set()

    watcher = asyncio.create_task(watch())
    try:
        return await run_inference(function, *args, cancelled=disconnected.is_set, **kwargs)
    finally:
        watcher.cancel()


async def until_disconnected(request, work):
    """Await a coroutine, and cancel it when nobody is waiting for the result any more."""
    task = asyncio.ensure_future(work)

    async def watch():
        while not await request.is_disconnected():
            await asyncio.sleep(1)

    watcher = asyncio.create_task(watch())
    try:
        await asyncio.wait({task, watcher}, return_when=asyncio.FIRST_COMPLETED)
        if not task.done():
            raise HTTPException(499, "The client closed the request")
        return task.result()
    finally:
        watcher.cancel()
        if not task.done():
            # Cleaning up includes stopping the model and releasing its lock.
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def run_inference(function, *args, **kwargs):
    """Keep images and the caller's device lock alive until native inference ends."""
    job = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
    try:
        return await asyncio.shield(job)
    except HTTPException:
        raise
    except Exception as error:
        check_engine(error)
        raise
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


def is_pdf(data: bytes) -> bool:
    """PDF readers accept a byte-order mark or blank lines before the header."""
    return b"%PDF-" in data[:1024]


def resolve_file_type(data: bytes, file_type: int | None) -> int:
    return file_type if file_type is not None else 0 if is_pdf(data) else 1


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
    source = {"stream": data} if isinstance(data, bytes) else {"filename": data}
    try:
        with fitz.open(**source, filetype="pdf") as doc:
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
def pinned_model(name: str, revision: str) -> str:
    """Folder with exactly this revision. vLLM may look up single files without it (GHSA-3hxx-64c2-p36x)."""
    if os.path.isdir(name):
        return name
    from huggingface_hub import snapshot_download
    return snapshot_download(name, revision=revision)


def select_pages(selection: str, count: int) -> list[int]:
    """Page numbers of a selection such as "1-3,8,20-"."""
    pages: set[int] = set()
    for part in selection.replace("，", ",").split(","):
        match = re.fullmatch(r"\s*(\d+)\s*(?:(-)\s*(\d*)\s*)?", part)
        first = int(match[1]) if match else 0
        last = int(match[3] or count) if match and match[2] else first
        if not 1 <= first <= last <= count:
            raise HTTPException(422, f"pages: '{part.strip()}' is no page or range of this document of {count} pages. Example: 1-3,8,20-")
        pages.update(range(first, last + 1))
    return sorted(pages)


def pdf_slice(data, start: int, end: int) -> bytes:
    """Return pages [start, end) of a PDF given as bytes or as a path."""
    return pdf_pages(data, range(start, end))


def pdf_pages(data, numbers) -> bytes:
    """Return some pages of a PDF, counted from zero.

    The pages must look the same as in the whole document. Other pages are
    removed from a private copy, because copying pages out would lose hidden
    layers and print colour profiles. Form entries are drawn into the page:
    some renderers show them only with the form dictionary of the document.
    """
    with _open_pdf(data, None, 400) as part:
        if not numbers or not all(0 <= number < len(part) for number in numbers):
            raise HTTPException(400, "Invalid PDF page range")
        part.select(numbers)
        # Navigation is useless for recognition and may refer to removed pages.
        part.set_toc([])
        for page in part:
            for link in page.get_links():
                page.delete_link(link)
        if part.is_form_pdf or any(page.first_widget for page in part):
            part.bake(annots=False, widgets=True)
        return part.tobytes(garbage=3, encryption=fitz.PDF_ENCRYPT_NONE)


def _page_raster(page, dpi, max_edge, max_pixels=0):
    """Choose the resolution. Posters and drawings are reduced instead of rejected."""
    scale = dpi / 72
    if max_edge and max_edge > 0:
        scale = min(scale, max_edge / max(page.rect.width, page.rect.height))
    while True:
        matrix = fitz.Matrix(scale, scale)
        bounds = (page.rect * matrix).irect
        pixels = bounds.width * bounds.height
        if max_pixels <= 0 or pixels <= max_pixels or scale < 1e-3:
            return matrix, pixels
        scale *= min(0.999, (max_pixels / pixels) ** 0.5)


@on_pdf_worker
def render_pngs(data: bytes, *, dpi: int, max_pages: int, max_pixels: int, max_edge=None, min_edge=0) -> list[bytes]:
    """Render the pages of a model that needs all of them together.

    The pages share the pixel limit. A large batch is rendered at a lower
    resolution, as long as ``min_edge`` is left for the longer side of a page.
    """
    with _open_pdf(data, max_pages, 413) as doc:
        while True:
            rasters = [_page_raster(page, dpi, max_edge) for page in doc]
            total = sum(pixels for _, pixels in rasters)
            if max_pixels <= 0 or total <= max_pixels:
                break
            longest = max(max(page.rect.width, page.rect.height) * matrix.a
                          for page, (matrix, _) in zip(doc, rasters, strict=True))
            reduced = int(longest * (max_pixels / total) ** 0.5) - 1
            if not min_edge or reduced < min_edge:
                break
            max_edge = reduced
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
    """Render upright pages. A memory-limited batch may return fewer pages than asked for."""
    pages = []
    used = 0
    try:
        with _open_pdf(data, max_pages, limit_status) as doc:
            stop = len(doc) if limit is None else min(len(doc), start + limit)
            for index in range(max(0, start), stop):
                page = doc[index]
                matrix, pixels = _page_raster(page, dpi, max_edge, max_pixels)
                if pixels < 1 or pixels > max_pixels:
                    raise HTTPException(413, f"Page {index + 1} cannot be rendered within {max_pixels:,} pixels")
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


def upright_image(image: Image.Image) -> Image.Image:
    """Apply the camera's EXIF rotation, as browsers and the PDF export do.

    Without it the model reads a portrait photo sideways, and its positions do
    not match the picture the user sees.
    """
    try:
        return ImageOps.exif_transpose(image)
    except Exception:
        # Damaged metadata says nothing about the pixels, which are still usable.
        return image


def page_image(image: Image.Image) -> Image.Image:
    """Return the picture as a browser shows it: upright, on white paper, 8-bit RGB."""
    image = upright_image(image)
    if image.mode in ("I", "F") or image.mode.startswith("I;16"):
        # Pillow would clip everything above 255 to white.
        with image.convert("F") as values:
            low, high = values.getextrema()
            # Scanners store 10, 12 or 14-bit samples in 16-bit files.
            white = next((bits for bits in (1, 255, 1023, 4095, 16383, 65535) if high <= bits), high)
            low = min(low, 0)
            return values.point(lambda value: value * (255 / (white - low)) - low * 255 / (white - low)).convert("RGB")
    if image.mode in ("RGBA", "LA", "PA", "RGBa", "La") or "transparency" in image.info:
        with image.convert("RGBA") as layer, Image.new("RGBA", layer.size, "white") as paper:
            return Image.alpha_composite(paper, layer).convert("RGB")
    return image.convert("RGB")


def load_image(data: bytes, max_pixels: int, max_edge: int = 0) -> Image.Image:
    """Decode an uploaded picture for a model, reduced when it exceeds the limits."""
    try:
        with Image.open(io.BytesIO(data)) as source:
            width, height = source.size
            scale = 1.0
            if max_pixels > 0:
                scale = min(scale, (max_pixels / (width * height)) ** 0.5)
            if max_edge > 0:
                scale = min(scale, max_edge / max(width, height))
            size = max(1, int(width * scale)), max(1, int(height * scale))
            if scale < 1:
                # JPEG can be decoded at a fraction of its size.
                source.draft(None, size)
            page = page_image(source)
    except Image.DecompressionBombError as error:
        raise HTTPException(413, "The image has too many pixels") from error
    except (OSError, ValueError, SyntaxError) as error:
        raise HTTPException(400, "Unsupported or corrupt image") from error
    if scale == 1:
        return page
    if (page.width < page.height) != (size[0] < size[1]):
        size = size[::-1]
    with page:
        return page.resize(size, Image.Resampling.LANCZOS)


def _is_plain(image: Image.Image) -> bool:
    """Whether every decoder shows this picture the same way."""
    return (
        image.format in ("JPEG", "PNG", "BMP", "WEBP", "TIFF")
        and image.mode in ("RGB", "L", "1", "CMYK")
        and "transparency" not in image.info
    )


# A page smaller than an inch or larger than this is rejected by PDF viewers.
_MIN_PAGE_EDGE, _MAX_PAGE_EDGE = 72.0, 14400.0
_EXIF_TURNS = {1: 0, 3: 180, 6: 90, 8: 270}


def _add_image_page(doc, image: Image.Image, original: bytes | None):
    """Place a picture on a page of its own without changing its pixels."""
    turn = _EXIF_TURNS.get(image.getexif().get(0x0112, 1))
    # A JPEG is stored as it is, so the PDF is no larger than the photo.
    if original is None or image.format != "JPEG" or image.mode not in ("RGB", "L") or turn is None:
        turn = 0
        with page_image(image) if image.mode not in ("1", "L", "RGB") else upright_image(image) as upright:
            size = upright.size
            buffer = io.BytesIO()
            upright.save(buffer, format="PNG", compress_level=6)
        original = buffer.getvalue()
    else:
        size = image.size
    scale = min(fitz.paper_size("a4")[0] / min(size), fitz.paper_size("a4")[1] / max(size))
    scale = max(scale, _MIN_PAGE_EDGE / min(size))
    scale = min(scale, _MAX_PAGE_EDGE / max(size))
    page = doc.new_page(width=size[0] * scale, height=size[1] * scale)
    page.insert_image(page.rect, stream=original, keep_proportion=False)
    page.set_rotation(turn)


@on_pdf_worker
def image_to_pdf(data: bytes, *, max_pixels: int = 0) -> bytes:
    """Wrap a picture, or every page of a scanned TIFF, in a PDF."""
    try:
        with Image.open(io.BytesIO(data)) as image, fitz.open() as doc:
            # Animations have frames too, but they are not pages.
            pages = getattr(image, "n_frames", 1) if image.format == "TIFF" else 1
            for index in range(pages):
                image.seek(index)
                if max_pixels > 0 and image.width * image.height > max_pixels:
                    raise HTTPException(413, f"Image page {index + 1} exceeds the {max_pixels:,}-pixel limit")
                _add_image_page(doc, image, data if pages == 1 else None)
            return doc.tobytes(garbage=1, deflate=True)
    except (OSError, ValueError, SyntaxError, RuntimeError, Image.DecompressionBombError) as exc:
        raise HTTPException(400, "Unsupported or corrupt image") from exc


def normalize_input(data: bytes, file_type: int | None) -> tuple[bytes, int]:
    """Give every model the same document, whatever its own decoder supports.

    Multi-page TIFF files become PDFs, transparent pictures get white paper,
    and 16-bit scans become 8-bit. Ordinary files are returned untouched.
    """
    if file_type == 0 or (file_type is None and is_pdf(data)):
        start = data.find(b"%PDF-", 0, 1024)
        return (data[start:] if start > 0 else data), 0
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.format == "TIFF" and getattr(image, "n_frames", 1) > 1:
                return image_to_pdf(data), 0
            if _is_plain(image):
                return data, 1
            with page_image(image) as page:
                buffer = io.BytesIO()
                page.save(buffer, format="PNG")
                return buffer.getvalue(), 1
    except HTTPException:
        raise
    except Exception:
        # The selected model reports what it cannot read.
        return data, 1
