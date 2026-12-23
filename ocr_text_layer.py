"""Text-layer geometry and PDF rendering, independent of the OCR model runtime."""

from __future__ import annotations

import base64
import io
import math
from dataclasses import dataclass

import fitz
from PIL import Image

from ocr_pages import on_pdf_worker


@dataclass(frozen=True)
class SearchLine:
    text: str
    # Fractions of the displayed page, top-left origin, independent of raster DPI.
    box: tuple[float, float, float, float] | None = None


def coordinate_size(result: dict) -> tuple[float, float] | None:
    if result.get("parser") == "hpd-parsing":
        # HPD reports the raster size but its block coordinates are normalized.
        return 1000, 1000
    pruned = result.get("prunedResult")
    for source in (result, pruned):
        if isinstance(source, dict):
            try:
                w, h = float(source["width"]), float(source["height"])
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            if 0 < w < math.inf and 0 < h < math.inf:
                return w, h
    encoded = result.get("pageImage") or result.get("inputImage")
    if isinstance(encoded, str):
        try:
            # Header probing never decodes the full OCR raster into pixels.
            header = encoded.partition(",")[2] if encoded.startswith("data:") else encoded
            with Image.open(io.BytesIO(base64.b64decode(header[:131072]))) as image:
                return image.size
        except (OSError, ValueError, Image.DecompressionBombError):
            pass
    return None


def relative_box(raw, size):
    if size is None or not isinstance(raw, (tuple, list)):
        return None
    try:
        values = [float(v) for point in raw for v in (point if isinstance(point, (list, tuple)) else [point])]
    except (ValueError, TypeError, OverflowError):
        return None
    if len(values) not in (4, 8) or not all(math.isfinite(v) for v in values):
        return None
    xs = [max(0.0, min(1.0, x / size[0])) for x in values[0::2]]
    ys = [max(0.0, min(1.0, y / size[1])) for y in values[1::2]]
    if min(xs) >= max(xs) or min(ys) >= max(ys):
        return None
    return min(xs), min(ys), max(xs), max(ys)


def split_block(lines: list[str], box) -> list[SearchLine]:
    if not box or not lines:
        return [SearchLine(line) for line in lines]
    left, top, right, bottom = box
    height = (bottom - top) / len(lines)
    return [
        SearchLine(line, (left, top + i * height, right, top + (i + 1) * height))
        for i, line in enumerate(lines)
    ]


def page_transform(page):
    """Map a displayed, cropped page back to PDF user space without rotating its content."""
    crop = page.cropbox
    x, y, right, top = map(float, (crop.left, crop.bottom, crop.right, crop.top))
    w, h = right - x, top - y
    return {
        0: ((w, h), (1, 0, 0, 1, x, y)),
        90: ((h, w), (0, 1, -1, 0, right, y)),
        180: ((w, h), (-1, 0, 0, -1, right, top)),
        270: ((h, w), (0, -1, 1, 0, x, top)),
    }[page.rotation % 360]


def _render_page(page, lines, font, buffer):
    width, height = page.rect.width, page.rect.height
    wrap = max(80, int(width / 4))
    rows = []
    for item in lines:
        text = "".join(char for char in item.text.expandtabs(4) if char >= " ").strip()
        if not text:
            continue
        if item.box:
            rows.append(SearchLine(text, item.box))
        else:
            rows.extend(SearchLine(text[i : i + wrap]) for i in range(0, len(text), wrap))
    if not rows:
        return
    # One font resource and one content stream per page, even for dense OCR.
    # TextWriter can choose substitute fonts for scripts outside Droid Sans.
    # Use it once for an entire such page to preserve the extraction order.
    chars = {char for row in rows for char in row.text}
    needs_fallback = any(ord(char) > 0xFFFF or not font.has_glyph(ord(char)) for char in chars)
    if needs_fallback:
        writer = fitz.TextWriter(page.rect)
    else:
        page.insert_font(fontname="FontOCR", fontbuffer=buffer)
        shape = page.new_shape()
    unplaced = sum(row.box is None for row in rows)
    step = min(12, height * 0.96 / max(unplaced, 1))
    cursor = height * 0.02
    for row in rows:
        if row.box:
            left, top, right, bottom = row.box
            x, y, w, h = left * width, top * height, (right - left) * width, (bottom - top) * height
        else:
            x, y, w, h = width * 0.02, cursor, width * 0.96, step * 0.9
            cursor += step
        size = h / (font.ascender - font.descender)
        advance = font.text_length(row.text, fontsize=size)
        if advance <= 0 or size <= 0:
            continue
        scale = w / advance
        if not row.box:
            scale = min(scale, 1)
        baseline = fitz.Point(x, y + font.ascender * size)
        if needs_fallback:
            writer.append(baseline, row.text, font=font, fontsize=size * min(1, scale))
        else:
            shape.insert_text(
                baseline,
                row.text,
                fontname="FontOCR",
                fontsize=size,
                render_mode=3,
                morph=(baseline, fitz.Matrix(scale, 1)),
            )
    if needs_fallback:
        writer.write_text(page, render_mode=3)
    else:
        shape.commit()


@on_pdf_worker
def render_text_layers(sizes, pages: list[list[SearchLine]]) -> bytes:
    """Subset only added fonts. Never modify or rasterize the source document."""
    font = fitz.Font("cjk")
    buffer = font.buffer
    with fitz.open() as overlay:
        for (width, height), lines in zip(sizes, pages, strict=True):
            page = overlay.new_page(width=width, height=height)
            _render_page(page, lines, font, buffer)
        overlay.subset_fonts()
        return overlay.tobytes(garbage=4, deflate=True)
