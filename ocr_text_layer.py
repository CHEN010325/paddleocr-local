"""Text-layer geometry and PDF rendering, independent of the OCR model runtime."""

from __future__ import annotations

import base64
import io
import math
import unicodedata
import zlib
from collections import Counter
from dataclasses import dataclass

import fitz
import numpy as np
from PIL import Image

from ocr_pages import on_pdf_worker


@dataclass(frozen=True)
class SearchLine:
    text: str
    # Fractions of the displayed page, top-left origin, independent of raster DPI.
    box: tuple[float, float, float, float] | None = None
    # Corners of a slanted line in reading order, starting at its top left.
    quad: tuple[tuple[float, float], ...] | None = None
    # Clockwise direction in which the text runs on the displayed page.
    angle: int = 0
    # Lines cut from one recognized region share it, so the region can be laid
    # out over the printed lines it really contains.
    region: tuple[float, float, float, float] | None = None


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
                w, h = image.size
                # The picture shows the page before it was turned for reading.
                return (h, w) if source_rotation(result) in (90, 270) else (w, h)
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


def split_block(lines: list[str], box, angle: int = 0) -> list[SearchLine]:
    if not box or not lines:
        return [SearchLine(line) for line in lines]
    return [
        SearchLine(line, part, angle=angle, region=tuple(box))
        for line, part in zip(lines, _slices(box, len(lines), angle), strict=True)
    ]


def _slices(box, count: int, angle: int = 0):
    """Cut a box into equal lines, in the order in which they are read."""
    left, top, right, bottom = box
    width, height = (right - left) / count, (bottom - top) / count
    for i in range(count):
        if angle == 90:
            yield right - (i + 1) * width, top, right - i * width, bottom
        elif angle == 270:
            yield left + i * width, top, left + (i + 1) * width, bottom
        elif angle == 180:
            yield left, bottom - (i + 1) * height, right, bottom - i * height
        else:
            yield left, top + i * height, right, top + (i + 1) * height


def source_rotation(result: dict) -> int | None:
    """Return the counter-clockwise turn the service applied before recognition.

    None means the page was flattened, which has no inverse we could use.
    """
    detail = result.get("prunedResult")
    for source in (result, detail):
        info = source.get("doc_preprocessor_res") if isinstance(source, dict) else None
        if isinstance(info, dict):
            settings = info.get("model_settings")
            if isinstance(settings, dict) and settings.get("use_doc_unwarping"):
                return None
            angle = info.get("angle")
            return angle if angle in (90, 180, 270) else 0
    return 0


def unrotated_point(point, angle: int):
    x, y = point
    return {90: (1 - y, x), 180: (1 - x, 1 - y), 270: (y, 1 - x)}.get(angle, (x, y))


def unrotated_box(box, angle: int):
    """Move a box from the page the model read to the page the user uploaded."""
    if not box or not angle:
        return box
    (x0, y0), (x1, y1) = unrotated_point(box[:2], angle), unrotated_point(box[2:], angle)
    return min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)


def relative_quad(poly, size, angle: int = 0):
    """Corners of a visibly slanted line. Straight lines are described by their box."""
    if size is None or not isinstance(poly, (list, tuple)) or len(poly) != 4:
        return None
    try:
        points = [(float(x) / size[0], float(y) / size[1]) for x, y in poly]
    except (TypeError, ValueError, OverflowError, ZeroDivisionError):
        return None
    if not all(math.isfinite(v) and -0.05 <= v <= 1.05 for point in points for v in point):
        return None
    (x0, y0), (x1, y1) = ((x * size[0], y * size[1]) for x, y in points[:2])
    slope = abs(math.degrees(math.atan2(y1 - y0, x1 - x0)))
    if not 0.5 < slope < 45:
        return None
    return tuple(unrotated_point(point, angle) for point in points)




# An empty glyph under an identity encoding. Search text is never painted, so it
# needs no real glyphs, only character codes and widths. This covers every
# script, including rare Han characters that no bundled font contains.
_BLANK_FONT = zlib.decompress(base64.b64decode(
    "eNpjYGRgYOBgaGBgZmBIzk0sYOBhKGZgYBQAipqk51SmMYABow+IyEhNTIkXc3gAZPcAsVkGUIBZiVEPyD4CxCoZuSUVjF/A6jmA"
    "BFtOfnIiVL8LiJ+bWFEAtIcJyH4BxAoF+cUlIHuB8gEgPgPILUA869Lui/H8Nl8ZmJlfMOAGEJMYIHqYFf5bABlfECIogBEswgTn"
    "M6EbBtcJkQO5SgRIMoJpFqDbGIAkC5iv8P8/hPz/EMMeiE48AADkPiSv"
))
_ASCENT = 0.8


class _SearchFont:
    """Assign one code to every character used and describe it once per document."""

    def __init__(self):
        self.codes: dict[str, int] = {}
        self.widths: list[int] = []
        self.metrics = fitz.Font("cjk")
        self.xref = 0

    def width(self, char: str) -> int:
        if unicodedata.combining(char):
            return 0
        if self.metrics.has_glyph(ord(char)):
            return max(1, round(self.metrics.glyph_advance(ord(char)) * 1000))
        return 1000 if unicodedata.east_asian_width(char) in "WF" or ord(char) > 0xFFFF else 500

    def encode(self, text: str) -> tuple[str, float]:
        codes = []
        for char in text:
            if char not in self.codes:
                if len(self.codes) == 0xFFFE:
                    continue
                self.codes[char] = len(self.codes) + 1
                self.widths.append(self.width(char))
            codes.append(self.codes[char])
        return "".join(f"{code:04X}" for code in codes), sum(self.widths[code - 1] for code in codes) / 1000

    def advance(self, text: str) -> float:
        return sum(self.width(char) for char in text) / 1000

    def attach(self, page):
        xref = page.insert_font(fontname="OCRSearch", fontbuffer=_BLANK_FONT)
        self.xref = self.xref or xref

    def finish(self, doc):
        def stream(data: bytes, extra: str = "") -> int:
            xref = doc.get_new_xref()
            doc.update_object(xref, f"<<{extra}>>")
            doc.update_stream(xref, data)
            return xref

        entries = [
            f"<{code:04X}><{char.encode('utf-16-be', 'surrogatepass').hex().upper()}>"
            for char, code in self.codes.items()
        ]
        groups = [entries[i : i + 100] for i in range(0, len(entries), 100)]
        cmap = "\n".join([
            "/CIDInit /ProcSet findresource begin 12 dict begin begincmap",
            "/CIDSystemInfo <</Registry(Adobe)/Ordering(UCS)/Supplement 0>> def",
            "/CMapName /Adobe-Identity-UCS def /CMapType 2 def",
            "1 begincodespacerange <0000><FFFF> endcodespacerange",
            *(line for group in groups for line in (f"{len(group)} beginbfchar", *group, "endbfchar")),
            "endcmap CMapName currentdict /CMap defineresource pop end end",
        ])
        name = "/BaseFont/OCRSearch"
        descriptor = doc.get_new_xref()
        doc.update_object(
            descriptor,
            "<</Type/FontDescriptor/FontName/OCRSearch/Flags 4/FontBBox[0 -200 1000 800]/ItalicAngle 0"
            f"/Ascent 800/Descent -200/CapHeight 800/StemV 80/FontFile2 {stream(_BLANK_FONT)} 0 R>>",
        )
        glyphs = stream(b"\0\1" * (len(self.codes) + 1))
        descendant = doc.get_new_xref()
        doc.update_object(
            descendant,
            f"<</Type/Font/Subtype/CIDFontType2{name}"
            "/CIDSystemInfo<</Registry(Adobe)/Ordering(Identity)/Supplement 0>>"
            f"/FontDescriptor {descriptor} 0 R/DW 1000/W[1[{' '.join(map(str, self.widths))}]]"
            f"/CIDToGIDMap {glyphs} 0 R>>",
        )
        doc.update_object(
            self.xref,
            f"<</Type/Font/Subtype/Type0{name}/Encoding/Identity-H"
            f"/DescendantFonts[{descendant} 0 R]/ToUnicode {stream(cmap.encode('ascii'))} 0 R>>",
        )


def _printed_lines(ink) -> list[tuple[int, int, int, int]]:
    """Find printed lines in a region whose text runs left to right."""
    height, width = ink.shape
    filled = ink.sum(axis=1) > max(1, width * 0.004)
    edges = np.flatnonzero(np.diff(np.concatenate(([False], filled, [False])).astype(np.int8)))
    runs = [[int(top), int(bottom)] for top, bottom in edges.reshape(-1, 2)]
    if not runs:
        return []
    typical = float(np.median([bottom - top for top, bottom in runs if bottom - top > 2] or [1]))
    merged = [runs[0]]
    for top, bottom in runs[1:]:
        # Accents, dots and underlines belong to the line next to them.
        small = min(bottom - top, merged[-1][1] - merged[-1][0]) < typical * 0.45
        if small and top - merged[-1][1] < typical * 0.35:
            merged[-1][1] = bottom
        else:
            merged.append([top, bottom])
    lines = []
    for top, bottom in merged:
        if bottom - top < max(3, typical * 0.35):
            continue
        columns = np.flatnonzero(ink[top:bottom].any(axis=0))
        lines.append((int(columns[0]), top, int(columns[-1]) + 1, bottom))
    return lines


def _expected_lines(advance: float, width: float, height: float) -> float:
    """Lines of evenly spaced text that fill a region of this shape."""
    return max(1.0, math.sqrt(advance * height * 1.3 / max(width, 1e-6)) / 1.3)


def _reflow(lines: list[str], widths: list[float], font: _SearchFont) -> list[str]:
    """Break recognized text where the printed lines break, judged by their widths."""
    text = "\n".join(lines)
    advances = np.cumsum([0.0, *(0.0 if char == "\n" else font.width(char) for char in text)])
    total, budget = advances[-1], sum(widths)
    parts, start, used = [], 0, 0.0
    for index, width in enumerate(widths[:-1]):
        used += width
        target = total * used / budget
        slack = total / len(widths) * 0.5
        low = max(start + 1, int(np.searchsorted(advances, target - slack)))
        high = min(len(text) - (len(widths) - index - 1), int(np.searchsorted(advances, target + slack)))
        best, cost = None, math.inf
        for at in range(low, high + 1):
            before, after = text[at - 1], text[at] if at < len(text) else "\n"
            if "\n" in (before, after):
                penalty = 0.0
            elif before.isspace() or after.isspace():
                penalty = slack * 0.2
            elif ord(before) > 0x2E7F or ord(after) > 0x2E7F or before == "-":
                penalty = slack * 0.25
            else:
                penalty = slack
            if (value := abs(advances[at] - target) + penalty) < cost:
                best, cost = at, value
        best = best if best is not None else max(start, min(low, len(text)))
        parts.append(text[start:best])
        start = best
    parts.append(text[start:])
    return [" ".join(part.split()) for part in parts]


def _is_vertical(text: str, width: float, height: float) -> bool:
    if len(text) < 2 or height < width * 2:
        return False
    return sum(ord(char) > 0x2E7F for char in text) >= len(text) * 0.6


def _frame(box, angle: int):
    """Corners of a box in reading order: top left, top right, bottom right, bottom left."""
    left, top, right, bottom = box
    corners = [(left, top), (right, top), (right, bottom), (left, bottom)]
    turn = angle // 90 % 4
    return corners[turn:] + corners[:turn]


class _PageInk:
    """Render a page only when a region needs its printed lines measured."""

    def __init__(self, page):
        self.page = page
        self._ink = None

    def region(self, box, angle: int):
        if self._ink is None:
            scale = min(2.0, 2400 / max(self.page.rect.width, self.page.rect.height))
            pixmap = self.page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csGRAY, alpha=False)
            gray = np.frombuffer(pixmap.samples, np.uint8).reshape(pixmap.height, pixmap.stride)
            self._ink = gray[:, : pixmap.width].astype(np.int16)
        height, width = self._ink.shape
        left, top = max(0, int(box[0] * width)), max(0, int(box[1] * height))
        crop = self._ink[top : math.ceil(box[3] * height), left : math.ceil(box[2] * width)]
        if min(crop.shape) < 3:
            return None
        paper = np.median(crop)
        contrast = np.abs(crop - paper)
        if contrast.max() < 40:
            return None
        # np.rot90 turns counter-clockwise, undoing the clockwise text direction.
        return np.rot90(contrast > contrast.max() * 0.4, angle // 90)


def _layout_region(lines: list[SearchLine], page_size, ink: _PageInk, font: _SearchFont) -> list[SearchLine]:
    """Place one recognized region on the printed lines it covers."""
    boxes = [line.box for line in lines]
    box = tuple(pick(values) for pick, values in zip((min, min, max, max), zip(*boxes, strict=True), strict=True))
    texts = [line.text for line in lines]
    angle = lines[0].angle
    width, height = (box[2] - box[0]) * page_size[0], (box[3] - box[1]) * page_size[1]
    if angle in (90, 270):
        width, height = height, width
    elif angle == 0 and _is_vertical("".join(texts), width, height):
        angle, width, height = 90, height, width
    expected = max(len(texts), _expected_lines(sum(map(font.advance, texts)), width, height))
    if expected < 1.6:
        return [SearchLine(texts[0], box, angle=angle)]
    pixels = ink.region(box, angle)
    found = _printed_lines(pixels) if pixels is not None else []
    if len(found) > len(texts) and len(found) <= expected * 3 + 1:
        rows, columns = pixels.shape
        parts = _reflow(texts, [right - left for left, _, right, _ in found], font)
        boxes = [
            _place(box, (left / columns, top / rows, right / columns, bottom / rows), angle)
            for left, top, right, bottom in found
        ]
    elif len(found) == len(texts):
        rows, columns = pixels.shape
        parts = texts
        boxes = [
            _place(box, (left / columns, top / rows, right / columns, bottom / rows), angle)
            for left, top, right, bottom in found
        ]
    else:
        count = len(texts) if len(texts) > 1 else max(1, round(expected))
        parts = texts if count == len(texts) else _reflow(texts, [1.0] * count, font)
        boxes = list(_slices(box, count, angle))
    return [SearchLine(text, part, angle=angle) for text, part in zip(parts, boxes, strict=True) if text]


def _place(box, part, angle: int):
    """Map fractions of the upright region back into the region on the page."""
    left, top, right, bottom = unrotated_box(part, angle)
    width, height = box[2] - box[0], box[3] - box[1]
    return (
        box[0] + left * width, box[1] + top * height,
        box[0] + right * width, box[1] + bottom * height,
    )


def text_key(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).split())


def _without_native_text(page, lines: list[SearchLine]) -> list[SearchLine]:
    """Drop recognized text that the PDF already contains as real text."""
    words = [(fitz.Rect(word[:4]) * page.rotation_matrix, text_key(word[4])) for word in page.get_text("words")]
    if not words:
        return lines
    page_width, page_height = page.rect.width, page.rect.height
    remaining = "".join(text for _, text in words)
    missing = []
    for group in _regions(lines):
        key = text_key("".join(line.text for line in group))
        box = group[0].region or group[0].box
        if box:
            margin = (box[3] - box[1]) * page_height * 0.1
            area = fitz.Rect(
                box[0] * page_width - margin, box[1] * page_height - margin,
                box[2] * page_width + margin, box[3] * page_height + margin,
            )
            native = Counter()
            for rect, text in words:
                if area.contains((rect.tl + rect.br) / 2):
                    native.update(text)
            # Compare characters, not lines: recognition joins wrapped lines
            # and table cells that the PDF stores separately.
            if key and sum((Counter(key) & native).values()) >= len(key) * 0.8:
                continue
            missing.extend(group)
            continue
        for line in group:
            key = text_key(line.text)
            at = remaining.find(key)
            if key and at >= 0:
                remaining = remaining[:at] + "\0" + remaining[at + len(key) :]
            else:
                missing.append(line)
    return missing


def _regions(lines: list[SearchLine]) -> list[list[SearchLine]]:
    groups: list[list[SearchLine]] = []
    for line in lines:
        if line.region and groups and groups[-1][0].region == line.region:
            groups[-1].append(line)
        else:
            groups.append([line])
    return groups


def _number(value: float) -> str:
    return f"{value:.4f}".rstrip("0").rstrip(".") or "0"


def _text_operators(page, lines: list[SearchLine], font: _SearchFont) -> list[str]:
    width, height = page.rect.width, page.rect.height
    ink = _PageInk(page)
    wrap = max(80, int(width / 4))
    placed, loose = [], []
    for group in _regions(lines):
        texts = []
        for line in group:
            text = "".join(char for char in line.text.expandtabs(4) if char >= " " and char != "\x7f").strip()
            if not text:
                continue
            if line.box:
                texts.append(SearchLine(text, line.box, line.quad, line.angle, line.region))
            else:
                loose.extend(text[i : i + wrap] for i in range(0, len(text), wrap))
        if texts and texts[0].region:
            placed.extend(_layout_region(texts, (width, height), ink, font))
        else:
            placed.extend(texts)
    step = min(12, height * 0.96 / max(len(loose), 1))
    rows = []
    for line in placed:
        angle = line.angle
        if not line.quad and not angle and not line.region and _is_vertical(
            line.text, (line.box[2] - line.box[0]) * width, (line.box[3] - line.box[1]) * height
        ):
            angle = 90
        corners = line.quad or _frame(line.box, angle)
        rows.append((line.text, [(x * width, y * height) for x, y in corners], True))
    for index, text in enumerate(loose):
        top = height * 0.02 + index * step
        frame = _frame((width * 0.02, top, width * 0.98, top + step * 0.9), 0)
        rows.append((text, frame, False))
    operators = []
    for text, (top_left, top_right, _, bottom_left), stretch in rows:
        codes, advance = font.encode(text)
        length, size = math.dist(top_left, top_right), math.dist(top_left, bottom_left)
        if advance <= 0 or length <= 0 or size <= 0:
            continue
        scale = length / (advance * size)
        scale = scale if stretch else min(scale, 1)
        along = [(b - a) / length for a, b in zip(top_left, top_right, strict=True)]
        down = [(b - a) / size for a, b in zip(top_left, bottom_left, strict=True)]
        x, y = (a + d * size * _ASCENT for a, d in zip(top_left, down, strict=True))
        # The page frame has y pointing down, so glyphs are drawn "upwards".
        matrix = (along[0] * scale, along[1] * scale, -down[0], -down[1], x, y)
        operators.append(
            f"/OCRSearch {_number(size)} Tf {' '.join(map(_number, matrix))} Tm <{codes}> Tj"
        )
    return operators


@on_pdf_worker
def _open_source(source):
    if isinstance(source, bytes):
        return fitz.open(stream=source, filetype="pdf")
    return fitz.open(source, filetype="pdf")


def _page_matrix(page):
    """Map the page as displayed, y pointing down, to its own PDF coordinates."""
    media, crop = page.mediabox, page.cropbox
    # PyMuPDF measures the crop box from the top of the media box. Viewers show
    # only the part of it that lies on the page.
    left, right = max(crop.x0, media.x0), min(crop.x1, media.x1)
    top, bottom = media.y1 - max(crop.y0, 0), media.y1 - min(crop.y1, media.height)
    if left >= right or bottom >= top:
        left, bottom, right, top = media
    shown = page.rect.height if page.rotation in (90, 270) else page.rect.width
    unit = (right - left) / shown  # Pages may declare a larger user unit.
    return {
        0: (unit, 0, 0, -unit, left, top),
        90: (0, unit, unit, 0, left, bottom),
        180: (-unit, 0, 0, unit, right, bottom),
        270: (0, -unit, -unit, 0, right, top),
    }[page.rotation % 360]


@on_pdf_worker
def _write_page(doc, number: int, lines: list[SearchLine], font: _SearchFont):
    page = doc[number]
    lines = _without_native_text(page, lines)
    operators = _text_operators(page, lines, font) if lines else []
    if not operators:
        return
    if not page.is_wrapped:
        page.wrap_contents()
    font.attach(page)
    content = f"q {' '.join(map(_number, _page_matrix(page)))} cm BT 3 Tr\n" + "\n".join(operators) + "\nET Q"
    xref = doc.get_new_xref()
    doc.update_object(xref, "<<>>")
    doc.update_stream(xref, content.encode("ascii"))
    contents = [*page.get_contents(), xref]
    doc.xref_set_key(page.xref, "Contents", f"[{' '.join(f'{item} 0 R' for item in contents)}]")


@on_pdf_worker
def _finish(doc, font: _SearchFont, metadata: dict) -> bytes:
    if font.xref:
        font.finish(doc)
    known = {key: value for key, value in (doc.metadata or {}).items() if key not in ("format", "encryption")}
    doc.set_metadata({**known, **metadata})
    return doc.tobytes(garbage=1, deflate=False, encryption=fitz.PDF_ENCRYPT_NONE)


def open_searchable_source(source):
    """Open a PDF for export. The caller must pass it to add_text_layer or close it."""
    doc = _open_source(source)
    if doc.needs_pass or not len(doc):
        close_source(doc)
        raise ValueError("encrypted" if doc.needs_pass else "empty")
    return doc


@on_pdf_worker
def close_source(doc):
    doc.close()


def add_text_layer(doc, pages: list[list[SearchLine]], metadata: dict) -> bytes:
    """Add invisible text and leave everything else in the document as it was.

    Pages are separate jobs, so a long export does not hold up other PDF work.
    """
    font = _SearchFont()
    for number, lines in enumerate(pages):
        if lines:
            _write_page(doc, number, lines, font)
    return _finish(doc, font, metadata)
