"""Offline task exporters for editable Office files and searchable PDFs."""

from __future__ import annotations

import base64
import bisect
import csv
from collections import Counter, defaultdict
from decimal import Decimal
from difflib import SequenceMatcher
import hashlib
import html
import io
import itertools
import os
import re
import tempfile
import threading
import unicodedata
import zipfile
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from typing import Iterable

from PIL import Image, ImageDraw, ImageOps
from docx import Document
from docx.enum.section import WD_ORIENT, WD_SECTION
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.opc.packuri import PackURI
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.oxml.shape import CT_Inline
from docx.parts.image import ImagePart
from docx.shared import Inches, Pt, RGBColor, Twips
from docx.text.paragraph import Paragraph
from docx.text.run import Run
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from fastapi import HTTPException
from ocr_pages import image_to_pdf, is_pdf
from ocr_text_layer import (
    SearchLine,
    add_text_layer,
    close_source,
    coordinate_size,
    open_searchable_source,
    relative_box,
    relative_quad,
    source_rotation,
    split_block,
    unrotated_box,
)

try:
    from latex2mathml.converter import convert as _latex_to_mathml
    from mathml2omml import convert as _mathml_to_omml
except ImportError:  # pragma: no cover - exercised only in minimal installs
    _latex_to_mathml = None
    _mathml_to_omml = None

try:
    from latex2mathml.symbols_parser import convert_symbol as _latex_symbol_code
except ImportError:  # pragma: no cover - exercised only in minimal installs
    _latex_symbol_code = None


class ExportError(ValueError):
    """Raised when a task cannot be exported in the requested format."""


MARKDOWN_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+['\"][^'\"]*['\"])?\)")
HTML_IMAGE_LINE_RE = re.compile(
    r"^\s*(?:<div\b[^>]*>\s*)?<img\b(?P<attrs>[^>]*)/?>\s*(?:</div>)?\s*$",
    re.IGNORECASE | re.DOTALL,
)
HTML_IMAGE_ATTR_RE = re.compile(
    r"(?P<name>[A-Za-z_:][-A-Za-z0-9_:.]*)\s*=\s*"
    r"(?:\"(?P<double>[^\"]*)\"|'(?P<single>[^']*)'|(?P<bare>[^\s>]+))",
    re.IGNORECASE,
)
# Attributes need a value, or a word that HTML defines, so that the comparison in
# "x<s and y>t" is not taken for a tag. Each repetition starts at white space and
# cannot cross a "<", which keeps an unclosed tag linear.
HTML_TAG_RE = re.compile(
    r"</?(?:a|abbr|address|article|aside|b|big|blockquote|br|caption|center|cite|code|col|colgroup|dd|del|details|"
    r"dfn|div|dl|dt|em|figcaption|figure|font|footer|h[1-6]|header|hr|i|ins|kbd|label|li|main|mark|nav|nobr|ol|p|pre|"
    r"q|s|samp|section|small|span|strike|strong|sub|summary|sup|table|tbody|td|tfoot|th|thead|tr|tt|u|ul|var|wbr)"
    r"(?:\s+(?:[a-z_:][\w:.-]*\s*=\s*(?:\"[^\"<>]*\"|'[^'<>]*'|[^\s\"'=<>`]+)|open|nowrap|noshade|reversed|hidden|compact)"
    r"(?=[\s/>]))*\s*/?>",
    flags=re.IGNORECASE,
)
HTML_CAPTION_RE = re.compile(r"<caption\b[^>]*>(.*?)</caption\s*>", re.IGNORECASE | re.DOTALL)
_HTML_CAPTION_HEAD_RE = re.compile(r"<caption\b", re.IGNORECASE)
_HTML_CAPTION_CLOSE_RE = re.compile(r"</caption\s*>", re.IGNORECASE)
XLSX_NUMBER_RE = re.compile(r"-?(?:0|[1-9]\d*|[1-9]\d{0,2}(?:,\d{3})+)(?:\.\d+)?%?")
# Codes such as 00123, phone numbers and card numbers are not quantities, and
# Excel would drop their leading zeros or round digits after the fifteenth.
XLSX_CODE_RE = re.compile(r"0\d+|\d{11,}")
LATEX_SYMBOLS = {
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ε",
    "theta": "θ", "lambda": "λ", "mu": "μ", "pi": "π", "sigma": "σ",
    "phi": "φ", "omega": "ω", "times": "×", "cdot": "·", "pm": "±",
    "leq": "≤", "geq": "≥", "neq": "≠", "approx": "≈", "infty": "∞",
    "rightarrow": "→", "leftarrow": "←", "sum": "∑", "prod": "∏",
}
LATEX_COMMAND_NAMES = frozenset(
    {
        *LATEX_SYMBOLS,
        "text",
        "textbf",
        "textit",
        "textrm",
        "mathrm",
        "mathbf",
        "mathit",
        "mathsf",
        "mathtt",
        "mathbb",
        "mathcal",
        "mathfrak",
        "operatorname",
        "operatorname*",
        "frac",
        "dfrac",
        "tfrac",
        "sqrt",
        "root",
        "left",
        "right",
        "begin",
        "end",
        "tag",
        "displaystyle",
        "textstyle",
        "scriptstyle",
        "ldots",
        "cdots",
        "dots",
        "prime",
        "hat",
        "bar",
        "overline",
        "underline",
        "vec",
        "dot",
        "ddot",
        "boldsymbol",
        "array",
        "arrayll",
    }
)
# Whitespace run that contains a line break.  The look-behind restricts the
# attempt to the start of a run so long blank runs stay linear.
_LATEX_LINE_BREAK_RUN_RE = re.compile(r"(?<!\s)\s*\n\s*")
FORMULA_RE = re.compile(
    r"\$\$(?P<display>.+?)\$\$|\$(?P<inline>[^$\n]+?)\$|"
    r"\\\((?P<paren>.+?)\\\)|\\\[(?P<bracket>.+?)\\\]",
    re.DOTALL,
)
# The names are matched without regard to case, which covers Bmatrix and Vmatrix.
_FORMULA_ENVIRONMENTS = (
    r"equation\*?|align\*?|aligned|gather\*?|gathered|multline\*?|eqnarray\*?|displaymath\*?|split|array|"
    r"[dr]?cases|smallmatrix|[pbv]?matrix"
)
# A number of OCR/Markdown adapters emit display equations as a bare TeX
# environment instead of wrapping them in ``$``/``\[`` delimiters.  Keep this
# pattern separate from ``FORMULA_RE`` so the latter remains backwards
# compatible for callers that inspect its named groups.  The leading
# ``\\+`` accepts both normal TeX (``\\begin``) and JSON-doubled commands
# (``\\\\begin``); the source is normalized before rendering.
FORMULA_ENV_RE = re.compile(
    r"\\+begin\s*\{(?P<environment_name>"
    rf"{_FORMULA_ENVIRONMENTS}"
    r")\}(?P<environment>.*?)\\+end\s*\{(?P=environment_name)\}",
    re.IGNORECASE | re.DOTALL,
)
# Older PaddleOCR-VL responses sometimes omit all math delimiters and use the
# compact ``\\arrayll ... \\array`` spelling.  It is intentionally line-scoped
# and requires the distinctive ``arrayll`` token; ordinary currency/prose is
# therefore not treated as a formula by this fallback detector.
#
# ``(?<!\\)`` makes the backslash run start the only place an attempt can
# begin.  Without it, ``[^\n\r]*?\\+`` retries ``\\+`` from every backslash
# of a long run and rescans the rest of it, which is quadratic.
FORMULA_SHORTHAND_RE = re.compile(
    r"(?P<shorthand>^[^\n\r]*?(?<!\\)\\+arrayll\b[^\n\r]*$)",
    re.IGNORECASE | re.MULTILINE,
)
# Pieces of ``FORMULA_ENV_RE`` used by the linear scanner in
# ``_iter_environment_matches``.  Both start at the beginning of a backslash
# run, which is where the leftmost ``\\+`` match begins as well.
_FORMULA_ENV_BEGIN_RE = re.compile(
    r"(?<!\\)\\+begin\s*\{(?P<environment_name>"
    rf"{_FORMULA_ENVIRONMENTS}"
    r")\}",
    re.IGNORECASE,
)
_FORMULA_ENV_END_RE = re.compile(
    r"(?<!\\)\\+end\s*\{(?P<environment_name>"
    rf"{_FORMULA_ENVIRONMENTS}"
    r")\}",
    re.IGNORECASE,
)
# Opening delimiters of ``FORMULA_RE``'s alternatives, in its order.
_FORMULA_OPENER_RE = re.compile(r"\$|\\[(\[]")
MATH_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
# The innermost arrays of a formula, with the column letters that only ``array`` has.
ARRAY_ENV_RE = re.compile(
    r"\\begin\s*\{(?P<env>array|[dr]?cases|aligned|gathered|split|smallmatrix|[pbvBV]?matrix)\}"
    r"(?:(?<=array\})\s*\{(?P<columns>[^{}]*)\})?(?P<body>(?:(?!\\begin\s*\{).)*?)"
    r"\\end\s*\{(?P=env)\}",
    re.DOTALL,
)

# Formula images are used as the visual representation in DOCX.  OMML is
# still retained as a last-resort fallback for installations that do not have
# the rasterizer, but a raster image is what makes the export render
# consistently in WPS, Word, and LibreOffice.
FORMULA_IMAGE_DPI = 220
FORMULA_IMAGE_MAX_WIDTH_IN = 6.25
_MATH_RENDER_LOCK = threading.RLock()
_MATH_RENDERER_READY = False
_MATH_TO_IMAGE = None
_MATH_FONT_PROPERTIES = None


_LATEX_BACKSLASH_RUN_RE = re.compile(r"(?P<run>\\+)(?=(?P<word>[A-Za-z]*)(?P<next>.?))", re.DOTALL)
_LATEX_ROW_SPACING_RE = re.compile(
    r"(?<!\\)\\\\+\s*\[\s*-?(?:\d+(?:\.\d+)?|\.\d+)\s*(?:pt|em|ex|mm|cm|in|mu|pc|bp)\s*\]"
)


def _repair_latex_backslashes(text: str) -> str:
    """Undo backslashes that a serializer doubled, but keep the ends of rows.

    ``\\\\`` before a word is ambiguous: it is a doubled command in
    ``\\\\frac``, and the end of a row in ``x_1\\\\x_2``. A formula is escaped as
    a whole, so if any command has a single backslash, a pair ends a row.
    """
    rows = re.search(r"\\(?:begin|arrayll)", text) is not None
    escaped = re.search(r"(?<!\\)\\[A-Za-z]", text) is None

    def repair(match: re.Match) -> str:
        length = len(match["run"])
        word, following = match["word"], match["next"]
        command = word in LATEX_COMMAND_NAMES or (len(word) > 1 and bool(_latex_symbol("\\" + word)))
        variable = len(word) == 1 and following in {"_", "^"}
        punctuation = not word and following in set("{}[]()|")
        if not (command or variable or punctuation or word):
            # A row separator that is followed by a space, a number or nothing.
            return match["run"] if length <= 2 or following == "&" else "\\\\"
        if rows and not escaped:
            if length == 1:
                return "" if variable else "\\"
            starts = command or (length % 2 == 1 and not variable)
            return "\\\\ " + ("\\" if starts else "")
        if rows and length >= 4 and not (command and length < 6):
            return "\\\\ " + ("\\" if command or (punctuation and length >= 6) else "")
        if variable:
            return ""
        return "\\" if command or punctuation else match["run"][:2]

    text = _LATEX_ROW_SPACING_RE.sub(lambda _: "\\\\ ", text)
    return _LATEX_BACKSLASH_RUN_RE.sub(repair, text)


def _normalize_latex_source(source: object) -> str:
    """Normalize LaTeX variants commonly emitted by OCR/VLM adapters.

    OCR output is not always a TeX source verbatim.  In particular, JSON and
    Markdown serializers often double command backslashes (``\\\\alpha``),
    while some models emit the old ``\\arrayll ... \\array`` shorthand instead
    of a standard ``array`` environment.
    """

    text = str(source or "").replace("\r\n", "\n").replace("\r", "\n")
    # A formula is a single math object in the DOCX.  Newlines inside it are
    # layout hints from OCR, not paragraph breaks.
    text = _LATEX_LINE_BREAK_RUN_RE.sub(" ", text).strip()
    text = _repair_latex_backslashes(text)
    # Labels and numbering switches have no visible form.
    text = re.sub(r"\\(?:nonumber|notag)(?![A-Za-z])|\\label\s*\{[^{}]*\}", "", text)
    # Markdown/OCR escaping can also leave a slash in front of a math
    # operator.  Keep the operator while preserving genuine row separators.
    text = re.sub(r"(?<!\\)\\([_^])", r"\1", text)

    # PaddleOCR-VL may insert spaces between letters inside an upright
    # operator, e.g. ``\\mathrm{m o d e l}`` or
    # ``\\operatorname{N o r m}``.  Those spaces are OCR artifacts, not
    # intended typography; collapsing them keeps identifiers readable while
    # leaving ``\\text{if iteration = 0}`` prose untouched.
    spaced_identifier_commands = r"mathrm|operatorname\*?|mathbf|mathit|mathsf|mathtt|mathbb|mathcal|mathfrak"
    text = re.sub(
        rf"(\\(?:{spaced_identifier_commands})\s*\{{)([A-Za-z](?:\s+[A-Za-z])+)(\}})",
        lambda match: match.group(1) + re.sub(r"\s+", "", match.group(2)) + match.group(3),
        text,
    )

    # Normalize malformed array shorthand seen in older PaddleOCR-VL output.
    # ``\\arrayll`` is equivalent to ``\\begin{array}{ll}``; a trailing
    # ``\\array`` is its corresponding end marker.
    text = re.sub(r"\\arrayll\b", r"\\begin{array}{ll}", text)
    if "\\begin{array}{ll}" in text and "\\end{array}" not in text:
        text = re.sub(r"\\array\s*$", r"\\end{array}", text)

    # A few models emit the environment without the braces around its column
    # specification.  The converter accepts the canonical form consistently.
    text = re.sub(r"\\begin\{array\}\s*ll\b", r"\\begin{array}{ll}", text)
    return text


def _backslash_run_before(text: str, index: int) -> int:
    """Return the number of consecutive backslashes immediately before *index*."""

    count = 0
    cursor = index - 1
    while cursor >= 0 and text[cursor] == "\\":
        count += 1
        cursor -= 1
    return count


def _is_escaped_delimiter(text: str, index: int) -> bool:
    """Whether the delimiter beginning at *index* is escaped by an odd slash run."""

    return _backslash_run_before(text, index) % 2 == 1


def _formula_source_from_match(match: re.Match) -> str:
    """Extract a renderable formula source from a standard or environment match."""

    groups = match.groupdict()
    shorthand = groups.get("shorthand")
    if shorthand is not None:
        return _shorthand_formula_source(str(shorthand))
    environment_body = groups.get("environment")
    if environment_body is not None:
        environment_name = str(groups.get("environment_name") or "").lower().rstrip("*")
        body = str(environment_body)
        tag_suffix = ""
        tag_match = re.search(r"\\tag\s*\{([^{}]+)\}\s*$", body)
        if tag_match:
            tag_suffix = rf" \tag{{{tag_match.group(1).strip()}}}"
            body = body[: tag_match.start()].rstrip()
        # ``equation`` is already a single math object.  Multi-line TeX
        # environments need a lightweight array wrapper so the same renderer
        # can align rows and columns without leaking literal ``&``/``\\``.
        columns = {"align": "rl", "aligned": "rl", "split": "rl", "eqnarray": "rcl", "gather": "c", "gathered": "c",
                   "multline": "l", "displaymath": "l"}.get(environment_name)
        if columns:
            return rf"\begin{{array}}{{{columns}}}{body}\end{{array}}" + tag_suffix
        if environment_name == "array":
            columns = "" if re.match(r"\s*\{[^{}]*\}", body) else "{ll}"
            return rf"\begin{{array}}{columns}{body}\end{{array}}" + tag_suffix
        if environment_name.endswith(("cases", "matrix")):
            # "Vmatrix" and "vmatrix" have different brackets.
            name = str(groups["environment_name"])
            return rf"\begin{{{name}}}{body}\end{{{name}}}" + tag_suffix
        return body + tag_suffix
    for name in ("display", "inline", "paren", "bracket"):
        value = groups.get(name)
        if value is not None:
            return str(value)
    return ""


def _strip_suffix_tokens(value: str, tokens: tuple[str, ...]) -> str:
    """Strip a suffix described by *tokens*, matched right to left.

    Tokens are ``"ws"`` (any whitespace, possibly none), ``"bs+"`` (one or
    more backslashes), ``"<literal>"`` (case-insensitive) and
    ``"<literal>?"`` (optional).  Every token is greedy and the tokens
    alternate with whitespace runs, so the right-to-left scan finds the same
    leftmost start an end-anchored regex would, in time linear in the suffix.
    The value is returned unchanged when the suffix is not present.
    """

    end = len(value)
    for token in reversed(tokens):
        if token == "ws":
            while end and value[end - 1].isspace():
                end -= 1
        elif token == "bs+":
            before = end
            while end and value[end - 1] == "\\":
                end -= 1
            if end == before:
                return value
        else:
            optional = token.endswith("?")
            literal = token[:-1] if optional else token
            if end >= len(literal) and re.fullmatch(
                re.escape(literal), value[end - len(literal) : end], flags=re.IGNORECASE
            ):
                end -= len(literal)
            elif not optional:
                return value
    return value[:end]


def _shorthand_formula_source(value: str) -> str:
    """Convert an OCR ``arrayll`` line into a canonical display formula."""

    raw = _repair_latex_backslashes(str(value or "").strip())
    command = re.search(r"(?<!\\)\\+arrayll\b", raw, flags=re.IGNORECASE)
    if command is None:
        return ""
    prefix = raw[: command.start()].strip()
    # A line may be introduced as ``Equation:``/``Formula:``.  Keep only the
    # mathematical suffix before the shorthand marker; colons are not valid
    # TeX in this compact form and otherwise become visible in the image.
    if re.search(r"[:：]", prefix):
        prefix = re.split(r"[:：]", prefix)[-1].strip()
    # Do not consume arbitrary prose merely because it contains the legacy
    # token.  A valid prefix is a compact mathematical expression such as
    # ``(r,a)=`` or ``\\left\\{``; a sentence like ``No delimiter`` is not.
    if prefix and re.search(r"\b[A-Za-z]{3,}\b\s+\b[A-Za-z]{2,}\b", prefix):
        return ""
    if prefix and not re.search(r"[=^_{}()[\]+\-*/,.]|\\", prefix):
        return ""
    remainder = raw[command.end() :].strip()
    if "$" in prefix or "$" in remainder:
        # A properly delimited formula is handled by FORMULA_RE.  Refuse this
        # fallback candidate rather than consuming surrounding prose.
        return ""

    tag = ""
    label = re.search(r"(?:^|\s)\(\s*(\d+)\s*\)\s*[.,;:]?\s*$", remainder)
    if label:
        tag = label.group(1)
        remainder = remainder[: label.start()].rstrip()
    # OCR may leave punctuation after the array terminator or omit the
    # terminator entirely.  In both cases the canonical wrapper below closes
    # the environment deterministically.
    # Same as ``re.sub(r"\s*\\+\s*right\s*\.?\s*$", "", ...)`` and the two
    # siblings below, but matched from the right: as regexes these strip
    # patterns are retried from every whitespace/backslash position and are
    # quadratic on long runs.
    remainder = _strip_suffix_tokens(remainder, ("ws", "bs+", "ws", "right", "ws", ".?", "ws"))
    remainder = _strip_suffix_tokens(remainder, ("ws", "bs+", "ws", "array", "ws"))
    remainder = _strip_suffix_tokens(remainder, ("ws", "bs+", "ws", "end", "ws", "{array}", "ws"))
    remainder = remainder.rstrip(" \t.,;:")
    source = f"{prefix} \\begin{{array}}{{ll}} {remainder} \\end{{array}}"
    if tag:
        source += rf" \tag{{{tag}}}"
    return _normalize_latex_source(source)


def _formula_match_is_display(match: re.Match) -> bool:
    groups = match.groupdict()
    return bool(
        groups.get("shorthand") is not None
        or groups.get("environment") is not None
        or groups.get("display") is not None
        or groups.get("bracket") is not None
    )


def _looks_like_formula(source: str) -> bool:
    return bool(_normalize_latex_source(str(source or "").strip()).strip())


_HTML_TAG_IN_MATH_RE = re.compile(
    r"</[a-z][a-z0-9]*\s*>|<(?:t[dhr]|table|thead|tbody|tfoot|colgroup|col|caption|br|hr|p|div|span|img|a|ul|ol|li"
    r"|h[1-6]|su[pb]|strong|em|code)\b[^<>]*>",
    re.IGNORECASE,
)
_PROSE_IN_MATH_RE = re.compile(
    r"[\u3400-\u9fff]|(?:^|\s)(?!(?:sin|cos|tan|cot|sec|csc|log|exp|lim|max|min|sup|inf|det|mod|gcd|dim"
    r"|arcsin|arccos|arctan)\b)[A-Za-z]{3,}"
)
_MATH_OPERATOR_RE = re.compile(r"[_^=+\-*/<>()\[\]{}|≤≥≠≈×÷±∑∏∫√∈→←]")


def _is_inline_math(text: str, start: int, end: int) -> bool:
    """Tell a formula from two prices, given the positions of two dollar signs.

    Keep in step with ``isInlineMath`` in ``static/app.js`` so that an export
    matches the preview. ``tests/fixtures/inline_math.json`` checks both.
    """
    content = text[start + 1 : end]
    if not content.strip() or _HTML_TAG_IN_MATH_RE.search(content):
        return False
    before = text[max(0, start - 8) : start]
    amount = re.match(r"\s*[-+]?\.?[0-9]", content) is not None
    # Signs in different cells of a Markdown table row.
    if amount and re.search(r"\s\|(?:\s|$)", content):
        return False
    if re.search(r"\|\s*$", before) and re.search(r"^\s*\|\s|\s\|\s*$", content):
        return False
    if re.search(r"\\[A-Za-z]", content):
        return True
    # Inline code, a list of prices, "US$ ... HK$" and "5$ ...".
    if re.search(r"[`\uffff]|^\s*[,;:，。、；：)）]", content):
        return False
    if re.search(r"(?:^|[^A-Za-z])(?:US|HK|NT|AU|CA|SG|NZ|MX)$", before):
        return False
    if re.search(r"[A-Za-z0-9]$", before) and content[0].isspace():
        return False
    lopsided = content[0].isspace() != content[-1].isspace()
    prose = _PROSE_IN_MATH_RE.search(content) is not None
    if (amount and (lopsided or prose)) or (lopsided and prose):
        return False
    if prose and not _MATH_OPERATOR_RE.search(content) and re.search(r"[\u3400-\u9fff]|\S\s+\S", content):
        return False
    # "$5-$10": a digit after the second sign starts the next price.
    after = text[end + 1 : end + 4]
    return bool(re.search(r"[\^_]", content)) or not re.match(r"\s*[0-9]" if amount else r"[0-9]", after)


def _iter_environment_matches(value: str):
    """Yield ``FORMULA_ENV_RE.finditer(value)`` matches in linear time.

    ``FORMULA_ENV_RE`` has a lazy ``.*?`` body, so every unclosed
    ``\\begin{...}`` makes the regex engine scan to the end of the text, and
    ``finditer`` does that again for the next one (quadratic).  The match for
    a ``\\begin{name}`` always ends at the first ``\\end{name}`` (same name,
    case-insensitive) after it, so look that up from a precomputed index and
    run the full regex only on the bounded span.
    """

    ends: dict[str, list[int]] = {}
    for end in _FORMULA_ENV_END_RE.finditer(value):
        ends.setdefault(end.group("environment_name").lower(), []).append(end.start())
    if not ends:
        return
    position = 0
    for begin in _FORMULA_ENV_BEGIN_RE.finditer(value):
        if begin.start() < position:
            continue
        positions = ends.get(begin.group("environment_name").lower())
        if not positions:
            continue
        found = bisect.bisect_left(positions, begin.end())
        if found == len(positions):
            continue
        closing = _FORMULA_ENV_END_RE.match(value, positions[found])
        match = FORMULA_ENV_RE.match(value, begin.start(), closing.end()) if closing else None
        if match is None or match.end() != closing.end():  # pragma: no cover - invariant
            raise AssertionError("environment scanner diverged from FORMULA_ENV_RE")
        position = match.end()
        yield match


def _iter_formula_matches(text: object):
    """Yield valid, non-overlapping formula matches in source order.

    ``re.finditer`` alone cannot distinguish an escaped ``$`` from a math
    delimiter and may consume a later valid pair while rejecting an earlier
    escaped pair.  This small scanner retries from the next character when a
    candidate is rejected, preserving both literal dollars and following
    formulas.
    """

    value = str(text or "")
    candidates: list[re.Match] = []
    escaped_cache: dict[int, bool] = {}

    def escaped(index: int) -> bool:
        cached = escaped_cache.get(index)
        if cached is None:
            cached = escaped_cache[index] = _is_escaped_delimiter(value, index)
        return cached

    # Equivalent to repeatedly calling ``FORMULA_RE.search(value, position)``
    # and retrying from ``match.start() + 1`` after a rejected candidate, but
    # without rescanning.  The regex engine would try every opener and run
    # each lazy body to the end of the text when no closer exists, and a
    # rejected candidate makes the next opener rescan the same span; both are
    # quadratic for input such as ``"\\(" * n``.  Instead, the end of a
    # candidate is found by binary search over precomputed closer positions.
    display_closers = [match.start() for match in re.finditer(r"(?=\$\$)", value)]
    inline_stops = [match.start() for match in re.finditer(r"[$\n]", value)]
    paren_closers = [match.start() for match in re.finditer(r"\\\)", value)]
    bracket_closers = [match.start() for match in re.finditer(r"\\\]", value)]

    def first_at_or_after(positions: list[int], index: int) -> int:
        found = bisect.bisect_left(positions, index)
        return positions[found] if found < len(positions) else -1

    position = 0
    for opener in _FORMULA_OPENER_RE.finditer(value):
        start = opener.start()
        if start < position:
            continue
        # Mirror FORMULA_RE: ``\$\$.+?\$\$`` | ``\$[^$\n]+?\$`` |
        # ``\\\(.+?\\\)`` | ``\\\[.+?\\\]`` (DOTALL), tried in that order.
        kind = ""
        end = -1
        if value.startswith("$$", start):
            closer = first_at_or_after(display_closers, start + 3)
            if closer >= 0:
                kind, end = "display", closer + 2
        if not kind and value[start] == "$":
            stop = first_at_or_after(inline_stops, start + 1)
            if stop >= start + 2 and value[stop] == "$":
                kind, end = "inline", stop + 1
        elif value.startswith("\\(", start):
            closer = first_at_or_after(paren_closers, start + 3)
            if closer >= 0:
                kind, end = "paren", closer + 2
        elif value.startswith("\\[", start):
            closer = first_at_or_after(bracket_closers, start + 3)
            if closer >= 0:
                kind, end = "bracket", closer + 2
        if not kind:
            continue

        delimiter_length = 1 if kind == "inline" else 2
        closing_start = end - delimiter_length
        valid = not escaped(start) and not escaped(closing_start)
        if valid and kind in {"display", "inline"}:
            source = value[start + delimiter_length : closing_start]
            valid = (kind == "display" or _is_inline_math(value, start, closing_start)) and _looks_like_formula(source)
        if valid:
            match = FORMULA_RE.match(value, start, end)
            if match is None or match.end() != end:  # pragma: no cover - invariant
                raise AssertionError("formula scanner diverged from FORMULA_RE")
            candidates.append(match)
            position = end
        else:
            position = start + 1

    for match in _iter_environment_matches(value):
        if _is_escaped_delimiter(value, match.start()):
            continue
        source = _formula_source_from_match(match)
        if _looks_like_formula(source):
            candidates.append(match)

    for match in FORMULA_SHORTHAND_RE.finditer(value):
        raw = str(match.group("shorthand") or "")
        # Require either an explicit terminator, an alignment marker, or a row
        # separator.  This keeps a stray prose/code token named ``arrayll``
        # from turning an entire line into an image.
        if not re.search(
            r"(?<!\\)\\+\s*(?:array|right)\b|&|\\{2,}|[_^=+\-*/<>]", raw, flags=re.IGNORECASE
        ):
            continue
        source = _formula_source_from_match(match)
        if source and _looks_like_formula(source):
            candidates.append(match)

    last_end = -1
    for match in sorted(candidates, key=lambda item: (item.start(), -item.end())):
        if match.start() < last_end:
            continue
        last_end = match.end()
        yield match


_CJK_FONT_FILES = (
    (Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"), "Noto Sans CJK SC"),
    (Path("/System/Library/Fonts/Hiragino Sans GB.ttc"), "Hiragino Sans GB"),
    (Path("/Library/Fonts/Arial Unicode.ttf"), "Arial Unicode MS"),
    (Path("/System/Library/Fonts/Supplemental/Arial Unicode.ttf"), "Arial Unicode MS"),
    (Path("C:/Windows/Fonts/msyh.ttc"), "Microsoft YaHei"),
)


def _preferred_cjk_font() -> str:
    configured = os.getenv("PANDOCR_DOCX_CJK_FONT", "").strip()
    if configured:
        return configured
    return next((font_name for path, font_name in _CJK_FONT_FILES if path.exists()), "Arial Unicode MS")


CJK_FONT = _preferred_cjk_font()


def _cjk_font_face() -> tuple[str, int] | None:
    """Return the file and face index of an installed font with Chinese glyphs."""
    from PIL import ImageFont

    for path, family in _CJK_FONT_FILES:
        # A collection holds one face per region, and only the named one draws
        # the simplified forms.
        for index in range(16):
            try:
                face = ImageFont.truetype(str(path), 16, index=index)
            except OSError:
                break
            if face.getname()[0] == family:
                return str(path), index
    return None


# Characters that XML 1.0 cannot hold. Office refuses a file that contains one.
_XML_INVALID_RE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
# JSON with unescaped LaTeX turns "\\frac" into a form feed and "rac".
_SWALLOWED_BACKSLASH_RE = re.compile(
    "\x07(?=lpha|pprox|ngle|rc|st)|\x08(?=eta|egin|ar|inom|oldsymbol|ig|ullet|ot|mod|f)|\x0b(?=ec|ar|dots|ee|ert)|"
    "\x0c(?=rac|orall|lat)|\t(?=imes|heta|frac|ext\\{|ilde)|\r(?=ight|ho(?![a-z]))|\n(?=abla(?![a-z]))"
)
_CONTROL_LETTERS = {"\x07": "a", "\x08": "b", "\x0b": "v", "\x0c": "f", "\t": "t", "\r": "r", "\n": "n"}


def _xml_safe(text: str) -> str:
    return _XML_INVALID_RE.sub("", text)


def normalize_markdown(value: object) -> str:
    text = _SWALLOWED_BACKSLASH_RE.sub(lambda match: "\\" + _CONTROL_LETTERS[match.group()], str(value or ""))
    return _xml_safe(text.replace("\r\n", "\n").replace("\r", "\n")).strip()


def _pipe_is_escaped(text: str, index: int) -> bool:
    backslashes = 0
    cursor = index - 1
    while cursor >= 0 and text[cursor] == "\\":
        backslashes += 1
        cursor -= 1
    return backslashes % 2 == 1


def split_markdown_table_row(line: str) -> list[str]:
    text = str(line or "").strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|") and not _pipe_is_escaped(text, len(text) - 1):
        text = text[:-1]
    cells: list[str] = []
    cell: list[str] = []
    for character in text:
        if character == "|":
            trailing_backslashes = 0
            for current in reversed(cell):
                if current != "\\":
                    break
                trailing_backslashes += 1
            if trailing_backslashes % 2 == 1:
                cell.pop()
                cell.append("|")
            else:
                cells.append("".join(cell).strip())
                cell = []
        else:
            cell.append(character)
    cells.append("".join(cell).strip())
    return cells


def is_markdown_table_separator(line: str) -> bool:
    # A line of dashes alone separates pages, also below text with a "|" in it.
    if "|" not in line or "-" not in line:
        return False
    cells = split_markdown_table_row(line)
    return bool(cells) and all(re.fullmatch(r":?-{3,}:?", re.sub(r"\s+", "", cell)) for cell in cells)


def _read_markdown_table(lines: list[str], index: int) -> tuple[list[list[str]], int]:
    """Return the rows of the table whose heading is at *index*, and the line after it."""
    rows = [split_markdown_table_row(lines[index])]
    index += 2
    while index < len(lines) and "|" in lines[index] and not _code_fence(lines[index]):
        row = split_markdown_table_row(lines[index])
        if len(row) < 2:
            break
        rows.append(row)
        index += 1
    # A value beyond the last heading is still a recognized value.
    width = max(len(rows[0]), *(max((i for i, cell in enumerate(row, 1) if cell), default=0) for row in rows))
    return [(row + [""] * width)[:width] for row in rows], index


def extract_markdown_tables(markdown: str) -> list[list[list[str]]]:
    lines = _without_fenced_code(normalize_markdown(markdown)).split("\n")
    tables: list[list[list[str]]] = []
    index = 0
    while index < len(lines) - 1:
        if "|" in lines[index] and is_markdown_table_separator(lines[index + 1]):
            rows, following = _read_markdown_table(lines, index)
            if len(split_markdown_table_row(lines[index])) >= 2:
                tables.append(rows)
                index = following
                continue
        index += 1
    return tables


def _iter_html_elements(
    text: str, pattern: re.Pattern, head: re.Pattern, close: re.Pattern
):
    """Yield ``pattern.finditer(text)`` for ``<tag\\b[^>]*>.*?</tag...>`` in linear time.

    With a lazy ``.*?`` body the regex engine scans to the end of the text
    for every unclosed opening tag, and the ``[^>]*`` head does the same when
    no ``>`` follows; ``finditer`` repeats that for each one (quadratic).
    Such a match always ends at the first closing tag after the first ``>``
    following the opening tag, so both are found by binary search over
    precomputed positions and the regex runs only on the bounded span.
    """

    greater = [index for index, character in enumerate(text) if character == ">"]
    closings = [match.start() for match in close.finditer(text)]
    position = 0
    for opening in head.finditer(text):
        start = opening.start()
        if start < position:
            continue
        found = bisect.bisect_left(greater, opening.end())
        if found == len(greater):
            break
        found = bisect.bisect_left(closings, greater[found] + 1)
        if found == len(closings):
            break
        closing = close.match(text, closings[found])
        match = pattern.match(text, start, closing.end()) if closing else None
        if match is None or match.end() != closing.end():  # pragma: no cover - invariant
            raise AssertionError("HTML element scanner diverged from its regex")
        position = match.end()
        yield match


def _code_fence(line: str):
    # "```text```" is inline code, so a backquote may not follow the opening run.
    return re.match(r"^ {0,3}(`{3,}(?!.*`)|~{3,})(.*)$", line.rstrip('\r\n'))


def _closes_code_fence(fence, opened: tuple[str, int]) -> bool:
    token, tail = fence.groups()
    return token[0] == opened[0] and len(token) >= opened[1] and not tail.strip()


def _fenced_code_ranges(markdown: str) -> list[tuple[int, int]]:
    """Offsets of code fences, including unfinished code at the end of OCR."""
    ranges = []
    opened = None
    offset = 0
    for line in markdown.splitlines(keepends=True):
        fence = _code_fence(line)
        if fence:
            token, tail = fence.groups()
            if opened is None:
                opened = (token[0], len(token), offset)
            elif _closes_code_fence(fence, opened[:2]):
                ranges.append((opened[2], offset + len(line)))
                opened = None
        offset += len(line)
    if opened is not None:
        ranges.append((opened[2], len(markdown)))
    return ranges


def _without_fenced_code(markdown: str) -> str:
    # Preserve line boundaries so separate real tables never become adjacent.
    chunks = []
    previous = 0
    for start, end in _fenced_code_ranges(markdown):
        chunks.extend((markdown[previous:start], re.sub(r"[^\n]", " ", markdown[start:end])))
        previous = end
    chunks.append(markdown[previous:])
    return "".join(chunks)


@dataclass(frozen=True)
class HtmlTableSpec:
    """A rectangular table whose cells hold inline Markdown and HTML."""

    rows: list[list[str]]
    merges: list[tuple[int, int, int, int]]
    header_rows: int = 1


@dataclass
class _HtmlCell:
    source: str
    rowspan: int = 1
    colspan: int = 1
    header: bool = False


MAX_TABLE_CELLS = 1_048_576
_TABLE_TAG_RE = re.compile(
    r"<(?P<close>/?)(?P<name>table|thead|tbody|tfoot|tr|td|th|caption|colgroup|col)\b(?P<attributes>[^<>]*)>",
    re.IGNORECASE,
)
_HTML_COMMENT_RE = re.compile(r"<!--(?:(?!<!--).)*?-->", re.DOTALL)
_HTML_SPACE_RE = re.compile(r"[ \t]*\n\s*")


def _layout_html_table(raw_rows: list[list[_HtmlCell]], head_rows: int = 0) -> HtmlTableSpec | None:
    """Place HTML cells on a rectangular grid the way a browser does.

    Recognized tables often have a span that is one too large. A row span ends
    with the table, a column span ends before a cell that is already there, and
    a lone title cell is not wider than the rows below it.
    """
    if not any(raw_rows):
        return None
    row_count = len(raw_rows)
    occupied: set[tuple[int, int]] = set()
    placed: list[tuple[int, int, int, int, _HtmlCell]] = []
    for row, cells in enumerate(raw_rows):
        column = 0
        for cell in cells:
            while (row, column) in occupied:
                column += 1
            rowspan = min(cell.rowspan or row_count, row_count - row)
            colspan = 1
            while colspan < cell.colspan and (row, column + colspan) not in occupied:
                colspan += 1
            rowspan = next(
                (offset for offset in range(1, rowspan)
                 if any((row + offset, column + shift) in occupied for shift in range(colspan))),
                rowspan,
            )
            if len(occupied) + rowspan * colspan > MAX_TABLE_CELLS or (column + colspan) * row_count > MAX_TABLE_CELLS:
                raise ExportError("Table is too large to lay out. Split the table and export again.")
            occupied.update(
                (target_row, target_column)
                for target_row in range(row, row + rowspan)
                for target_column in range(column, column + colspan)
            )
            placed.append((row, column, rowspan, colspan, cell))
            column += colspan
    lone = {row for row, cells in enumerate(raw_rows) if len(cells) == 1}
    width = max((column + colspan for row, column, _, colspan, _ in placed if row not in lone), default=0)
    width = max(width, max(column + 1 for _, column, _, _, _ in placed)) if width else max(
        column + colspan for _, column, _, colspan, _ in placed
    )
    rows = [[""] * width for _ in range(row_count)]
    merges = []
    for row, column, rowspan, colspan, cell in placed:
        rows[row][column] = cell.source
        colspan = min(colspan, width - column)
        if rowspan > 1 or colspan > 1:
            merges.append((row, column, row + rowspan - 1, column + colspan - 1))

    header_rows = head_rows or next(
        (index for index, cells in enumerate(raw_rows) if not cells or not all(cell.header for cell in cells)), row_count
    )
    first = [(rowspan, colspan) for row, _, rowspan, colspan, _ in placed if row == 0]
    if header_rows:
        header_rows = max(row + rowspan for row, _, rowspan, _, _ in placed if row < header_rows)
    elif any(colspan > 1 for _, colspan in first):
        # Two-level headings have groups beside cells that reach the second level.
        header_rows = max(rowspan for rowspan, _ in first)
        if header_rows * 2 > max(row_count, 4):
            header_rows = 1
    # A form whose every row looks like a heading has no heading to repeat.
    if not 1 <= header_rows <= 5 or header_rows >= row_count:
        header_rows = 1
    return HtmlTableSpec(rows=rows, merges=merges, header_rows=header_rows)


def _cell_source(raw: str) -> str:
    """Line breaks in HTML are spaces; ``<br>`` is the line break."""
    raw = raw.strip()
    text = _HTML_SPACE_RE.sub(
        lambda match: _line_joint(raw[match.start() - 1 : match.start()], raw[match.end() : match.end() + 1]), raw
    )
    return re.sub(r"[ \t]*<br\s*/?>[ \t]*", "\n", text, flags=re.IGNORECASE).strip()


def _span_attribute(attributes: str, name: str, limit: int) -> int:
    value = _html_attributes(attributes).get(name, "").strip()
    return min(int(value), limit) if re.fullmatch(r"\d{1,9}", value) else 1


def _parse_html_table(source: str) -> HtmlTableSpec | None:
    """Read one table, tolerating what recognition models get wrong.

    Only table tags are interpreted, so ``<td>n<k</td>`` keeps its text. A
    missing ``</td>`` or ``</tr>`` ends at the next cell or row as in HTML5, and
    a table inside a cell becomes lines of that cell.
    """
    rows: list[list[_HtmlCell]] = []
    row: list[_HtmlCell] | None = None
    cell: _HtmlCell | None = None
    pieces: list[str] = []
    depth = head_rows = reached = 0
    in_head = skipping = False
    source = _HTML_COMMENT_RE.sub("", source)

    def finish_cell() -> None:
        nonlocal cell
        if cell is not None:
            cell.source = _cell_source("".join(pieces))
            row.append(cell)
            cell = None
        pieces.clear()

    def finish_row() -> None:
        nonlocal row, head_rows, reached
        finish_cell()
        if row is not None:
            # An empty row counts only when cells above reach into it.
            if row or reached > len(rows):
                reached = max(reached, len(rows) + max((item.rowspan or 65_534 for item in row), default=0))
                rows.append(row)
                head_rows += in_head
            row = None

    position = 0
    for tag in _TABLE_TAG_RE.finditer(source):
        if cell is not None and not skipping:
            pieces.append(source[position : tag.start()])
        position = tag.end()
        name = tag["name"].lower()
        closing = bool(tag["close"])
        if name == "table":
            depth += -1 if closing else 1
            if cell is not None and depth:
                pieces.append("<br>")
            elif not depth:
                finish_row()
            continue
        if depth > 1:
            if not closing:
                pieces.append("<br>" if name == "tr" else " " if name in {"td", "th"} else "")
            continue
        if name == "caption":
            skipping = not closing
        elif name == "tr":
            finish_row()
            row = None if closing else []
        elif name in {"thead", "tbody", "tfoot"}:
            finish_row()
            in_head = name == "thead" and not closing
        elif name in {"td", "th"}:
            finish_cell()
            if not closing:
                row = [] if row is None else row
                cell = _HtmlCell(
                    "", _span_attribute(tag["attributes"], "rowspan", 65_534),
                    max(1, _span_attribute(tag["attributes"], "colspan", 1000)), name == "th",
                )
    if cell is not None:
        pieces.append(source[position:])
    finish_row()
    return _layout_html_table(rows, head_rows)


def _html_table_ranges(text: str) -> list[tuple[int, int]]:
    """Return the outermost tables in linear time, including one that was cut off."""
    open_tags: list[int] = []
    ranges: list[tuple[int, int]] = []
    for tag in re.finditer(r"<(/?)table\b[^<>]*>", text, re.IGNORECASE):
        if not tag.group(1):
            open_tags.append(tag.start())
        elif open_tags:
            start = open_tags.pop()
            while ranges and ranges[-1][0] > start:
                ranges.pop()
            ranges.append((start, tag.end()))
    # A model that reaches its length limit leaves the last table open. Keep
    # its rows, but not the pages that follow it.
    boundaries = [start for start, _ in ranges]
    truncated = []
    limit = len(text)
    for start in reversed(open_tags):
        index = bisect.bisect_right(boundaries, start) - 1
        if index >= 0 and start < ranges[index][1]:
            continue
        stop = min(limit, ranges[index + 1][0] if index + 1 < len(ranges) else limit)
        paragraph = text.find("\n\n", start, stop)
        stop = paragraph if paragraph >= 0 else stop
        cells = [tag.end() for tag in re.finditer(r"</t[dhr]\s*>", text[start:stop], re.IGNORECASE)]
        if cells:
            truncated.append((start, start + cells[-1]))
        limit = start
    return sorted(ranges + truncated)


def _table_as_text(source: str) -> str:
    """Keep the words of a table that no Office grid can hold."""
    rows = re.split(r"<tr\b[^<>]*>", _HTML_COMMENT_RE.sub("", source), flags=re.IGNORECASE)
    lines = [plain_markdown_text(re.sub(r"</t[dh]\s*>", " | ", row, flags=re.IGNORECASE)) for row in rows]
    return "\n\n".join(line.replace("\n", " ").removesuffix("|").strip() for line in lines if line)


def _prepare_html_table_markers(markdown: str) -> tuple[str, list[HtmlTableSpec]]:
    tables: list[HtmlTableSpec] = []
    markdown = normalize_markdown(markdown)
    code_ranges = _fenced_code_ranges(markdown)
    code_starts = [start for start, _end in code_ranges]

    def in_code(index: int) -> bool:
        # Ranges are sorted and disjoint; only the last one starting at or
        # before ``index`` can contain it.
        found = bisect.bisect_right(code_starts, index) - 1
        return found >= 0 and index < code_ranges[found][1]

    pieces: list[str] = []
    last = 0
    for start, end in _html_table_ranges(markdown):
        if in_code(start):
            continue
        source = markdown[start:end]
        try:
            table = _parse_html_table(source)
        except ExportError:
            table = None
        if table is not None and len(table.rows[0]) <= MAX_DOCX_COLUMNS:
            tables.append(table)
            content = f"__PANDOCR_HTML_TABLE_{len(tables) - 1}__"
        elif re.search(r"<t[dh]\b", source, re.IGNORECASE):
            content = f"[This table does not fit a Word table and is shown as text.]\n\n{_table_as_text(source)}"
        else:
            continue
        # A table's HTML caption is part of the recognized content, although it
        # is not a cell. Keep it as a paragraph before replacing the grid.
        captions = [
            _cell_source(caption.group(1))
            for caption in _iter_html_elements(
                source, HTML_CAPTION_RE, _HTML_CAPTION_HEAD_RE, _HTML_CAPTION_CLOSE_RE
            )
        ] if table is not None else []
        pieces.append(markdown[last:start])
        pieces.append("\n\n" + "\n\n".join([*filter(None, captions), content]) + "\n\n")
        last = end
    pieces.append(markdown[last:])
    return "".join(pieces), tables


# Stands for one finished item while the text around it is still being read. It
# is not a character, so normalized text can never contain it.
_ATOM = "\uffff"
_HTML_CODE_RE = re.compile(r"<code(?:\s[^<>]*)?>([^<\n]*)</code\s*>", re.IGNORECASE)
_LINK_TARGET = r"[^()\s]+(?:\([^()\s]*\)[^()\s]*)*(?:\s+(?:\"[^\"\n]*\"|'[^'\n]*'))?"
# A marker only counts when it touches the text it encloses, as in CommonMark:
# "100 * 200 * 300" and "*p<0.05, **p<0.01" contain no emphasis.
_INLINE_RE = re.compile(
    rf"!\[(?P<alt>[^\[\]\n]*)\]\((?P<image>{_LINK_TARGET})\)"
    rf"|\[(?P<label>[^\[\]\n]+)\]\((?P<link>{_LINK_TARGET})\)"
    r"|(?<!\\)\*\*\*(?=[^\s*])(?P<both>[^*\n]+)(?<=\S)\*\*\*(?!\*)"
    r"|(?<!\\)\*\*(?=\S)(?P<bold>(?:[^*\n]|\*(?!\*))+?)(?<=\S)\*\*(?!\*)"
    r"|(?<![\w\\_])__(?=[^\s_])(?P<bold2>(?:[^_\n]|_(?!_))+?)(?<=\S)__(?![\w_])"
    r"|(?<![\w*\\])\*(?=[^\s*])(?P<italic>[^*\n]+)(?<=\S)\*(?![\w*])"
    r"|(?<![\w\\])_(?=[^\s_])(?P<italic2>[^_\n]+)(?<=\S)_(?!\w)"
    r"|(?<!\\)~~(?=\S)(?P<strike>[^~\n]+)(?<=\S)~~"
    r"|(?P<comment><!--(?:(?!<!--)[^\n])*?-->)"
    r"|<img\b(?P<img>[^<>]*)>"
    rf"|(?P<tag>{HTML_TAG_RE.pattern})",
    re.IGNORECASE,
)
_EMPHASIS_STYLES = {
    "both": ("bold", "italic"), "bold": ("bold",), "bold2": ("bold",),
    "italic": ("italic",), "italic2": ("italic",), "strike": ("strike",),
}
_TAG_STYLES = {
    "b": "bold", "strong": "bold", "i": "italic", "em": "italic", "cite": "italic", "var": "italic",
    "u": "underline", "ins": "underline", "s": "strike", "del": "strike", "strike": "strike",
    "sup": "super", "sub": "sub", "code": "code", "kbd": "code", "samp": "code", "tt": "code",
}
_BLOCK_TAGS = frozenset(
    "address article aside blockquote caption center dd details div dl dt figcaption figure footer "
    "h1 h2 h3 h4 h5 h6 header hr li main nav ol p pre section summary table tbody tfoot thead tr ul".split()
)
_WEB_LINK_RE = re.compile(r"(?:https?|ftp)://\S+|mailto:\S+", re.IGNORECASE)
_LINK_RE = re.compile(r"[a-z][a-z0-9+.-]*:\S+|[#/]\S*|\.{1,2}/\S*|\S+/\S*|(?:[\w-]+\.)+[a-z]{2,}(?:#\S*)?", re.IGNORECASE)
_ENTITY_RE = re.compile(r"&(?:#\d{1,7}|#x[0-9a-f]{1,6}|[a-z][a-z0-9]{1,31});", re.IGNORECASE)
_MARKDOWN_ESCAPE_RE = re.compile(r"(?<!\\)(\\+)(?=[|$*_`~#])")
_SUPERSCRIPTS = dict(zip(
    "0123456789+-−=()abcdefghijklmnoprstuvwxyzABDEGHIJKLMNOPRTUVWαβγδθφχ",
    "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁻⁼⁽⁾ᵃᵇᶜᵈᵉᶠᵍʰⁱʲᵏˡᵐⁿᵒᵖʳˢᵗᵘᵛʷˣʸᶻᴬᴮᴰᴱᴳᴴᴵᴶᴷᴸᴹᴺᴼᴾᴿᵀᵁⱽᵂᵅᵝᵞᵟᶿᵠᵡ", strict=True))
_SUBSCRIPTS = dict(zip(
    "0123456789+-−=()aehijklmnoprstuvxβγρφχ", "₀₁₂₃₄₅₆₇₈₉₊₋₋₌₍₎ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓᵦᵧᵨᵩᵪ", strict=True))


@dataclass(frozen=True)
class InlineSpan:
    """A piece of a line that is shown in one way."""

    kind: str  # "text", "code", "formula" or "image"
    text: str  # the characters, the LaTeX source or the image description
    styles: frozenset[str] = frozenset()
    target: str = ""  # link address or image name
    display: bool = False  # a formula written as a block
    width: str = ""  # image width hint


def _script_text(text: str, mark: str) -> str:
    """Write a superscript or subscript in plain text without changing a number's value."""
    text = text.strip()
    table = _SUPERSCRIPTS if mark == "^" else _SUBSCRIPTS
    if not text or text in {"°", "′", "″", "‴", "*", "†", "‡", "§", "™", "®"} or text[0] == "[":
        return text
    if all(character in table or character in ", " for character in text):
        return "".join(table.get(character, character) for character in text)
    return mark + (text if len(text) == 1 or re.fullmatch(r"\w+", text) else f"({text})")


def _unescape_text(text: str) -> str:
    """Resolve HTML entities and Markdown escapes.

    Other backslashes stay because OCR text contains Windows paths and LaTeX
    commands. Only an odd run of backslashes escapes the character after it.
    """
    text = _ENTITY_RE.sub(lambda match: html.unescape(match.group()), text)
    return _MARKDOWN_ESCAPE_RE.sub(
        lambda match: match.group()[1:] if len(match.group(1)) % 2 else match.group(), text
    )



def _mask_code(text: str) -> tuple[str, list[str]]:
    """Replace inline code by atoms, because nothing inside it is markup."""
    found = [(*match.span(), html.unescape(match.group(1))) for match in _HTML_CODE_RE.finditer(text)]
    offset = 0
    for line in text.split("\n") if "`" in text else ():
        runs = [match.span() for match in re.finditer(r"`+", line)]
        # The next run of the same length closes a run of backquotes.
        closers = [-1] * len(runs)
        latest: dict[int, int] = {}
        for index in range(len(runs) - 1, -1, -1):
            length = runs[index][1] - runs[index][0]
            closers[index] = latest.get(length, -1)
            latest[length] = index
        index = 0
        while index < len(runs):
            start, inside = runs[index]
            closer = closers[index]
            index += 1
            if closer >= 0 and line[start - 1 : start] != "\\":
                code = line[inside : runs[closer][0]]
                padded = len(code) > 2 and code[0] == code[-1] == " " and code.strip()
                found.append((offset + start, offset + runs[closer][1], code[1:-1] if padded else code))
                index = closer + 1
        offset += len(line) + 1
    pieces: list[str] = []
    codes: list[str] = []
    covered = 0
    for start, end, code in sorted(found):
        if start >= covered:
            pieces.extend((text[covered:start], _ATOM))
            codes.append(code)
            covered = end
    pieces.append(text[covered:])
    return "".join(pieces), codes


class _InlineReader:
    """Read the inline Markdown and HTML of one paragraph or table cell.

    Word, Excel and the text layer all use the result, so a formula, a code
    span or a comparison such as ``a<b`` means the same in every export.
    """

    def __init__(self, value: object) -> None:
        masked, codes = _mask_code(str(value or "").replace(_ATOM, ""))
        atoms: list[InlineSpan] = []
        pieces: list[str] = []
        position = used = 0
        for match in _iter_formula_matches(masked):
            before = masked[position : match.start()]
            for _ in range(before.count(_ATOM)):
                atoms.append(InlineSpan("code", codes[used]))
                used += 1
            source = _formula_source_from_match(match)
            for _ in range(source.count(_ATOM)):  # a backquote used as an accent
                source = source.replace(_ATOM, f"`{codes[used]}`", 1)
                used += 1
            atoms.append(InlineSpan("formula", source, display=_formula_match_is_display(match)))
            pieces.extend((before, _ATOM))
            position = match.end()
        atoms.extend(InlineSpan("code", code) for code in codes[used:])
        pieces.append(masked[position:])
        text = "".join(pieces)

        self.atoms = iter(atoms)
        self.spans: list[InlineSpan] = []
        self.open_tags: Counter[str] = Counter()
        self.links: list[str] = []
        self.break_needed = False
        self.closers = Counter(
            match.group(1).lower() for match in re.finditer(r"</([a-z][a-z0-9]*)\s*>", text, re.IGNORECASE)
        )
        self.walk(text, frozenset(), "")

    def emit(self, span: InlineSpan) -> None:
        if self.break_needed and (span.kind != "text" or span.text.strip()):
            self.break_needed = False
            last = self.spans[-1] if self.spans else None
            if last and not (last.kind == "text" and last.text.endswith("\n")):
                self.spans.append(InlineSpan("text", "\n"))
            if span.kind == "text":
                span = replace(span, text=span.text.lstrip())
        self.spans.append(span)

    def styled(self, styles: frozenset[str]) -> frozenset[str]:
        return styles | {_TAG_STYLES[name] for name, count in self.open_tags.items() if count > 0}

    def text(self, value: str, styles: frozenset[str], target: str) -> None:
        styles = self.styled(styles)
        target = target or (self.links[-1] if self.links else "")
        for index, piece in enumerate(value.split(_ATOM)):
            if index:
                atom = next(self.atoms)
                self.emit(replace(atom, styles=styles, target=target))
            if piece:
                self.emit(InlineSpan("text", _unescape_text(piece), styles, target))

    def plain(self, value: str) -> str:
        """Text of an attribute or image description, consuming the atoms in it."""
        pieces = value.split(_ATOM)
        return _unescape_text(pieces[0]) + "".join(
            _span_text(next(self.atoms)) + _unescape_text(piece) for piece in pieces[1:]
        )

    def walk(self, value: str, styles: frozenset[str], target: str) -> None:
        position = 0
        for match in _INLINE_RE.finditer(value):
            if match.start() > position:
                self.text(value[position : match.start()], styles, target)
            position = match.end()
            kind = match.lastgroup
            content = match.group(kind)
            if kind == "image" and _ATOM not in content:
                self.emit(InlineSpan("image", self.plain(match["alt"]), target=content.split()[0]))
            elif kind == "link" and _ATOM not in content and _LINK_RE.fullmatch(content.split()[0]):
                self.walk(match["label"], styles, content.split()[0])
            elif kind in _EMPHASIS_STYLES:
                self.walk(content, styles.union(_EMPHASIS_STYLES[kind]), target)
            elif kind == "img":
                attributes = _html_attributes(self.plain(content))
                if attributes.get("src", "").strip():
                    self.emit(InlineSpan("image", attributes.get("alt", "").strip(),
                                         target=attributes["src"].strip(), width=attributes.get("width", "")))
            elif kind == "comment":
                self.plain(content)
            elif kind == "tag":
                self.tag(content, styles, target)
            else:
                self.text(match.group(), styles, target)
        if position < len(value):
            self.text(value[position:], styles, target)

    def tag(self, source: str, styles: frozenset[str], target: str) -> None:
        closing = source[1] == "/"
        name = re.match(r"</?([a-z][a-z0-9]*)", source, re.IGNORECASE).group(1).lower()
        if name == "br":
            self.emit(InlineSpan("text", "\n"))
        elif name in {"td", "th"}:
            if not closing and self.spans and not self.spans[-1].text[-1:].isspace():
                self.emit(InlineSpan("text", " "))
        elif name in _BLOCK_TAGS:
            self.break_needed = True
            if name == "li" and not closing:
                self.emit(InlineSpan("text", "• ", self.styled(styles)))
        elif name in _TAG_STYLES or name == "a":
            if closing:
                self.closers[name] -= 1
                if name == "a":
                    del self.links[-1:]
                elif self.open_tags[name]:
                    self.open_tags[name] -= 1
            elif self.closers[name] > (len(self.links) if name == "a" else self.open_tags[name]):
                if name == "a":
                    self.links.append(_html_attributes(self.plain(source)).get("href", "").strip())
                else:
                    self.open_tags[name] += 1
            elif len(name) == 1:
                # "a<b>c" without a closing tag is a comparison.
                self.text(source, styles, target)


def _html_attributes(source: str) -> dict[str, str]:
    return {
        match["name"].lower(): html.unescape(match["double"] or match["single"] or match["bare"] or "")
        for match in HTML_IMAGE_ATTR_RE.finditer(source)
    }


def _inline_spans(value: object) -> list[InlineSpan]:
    return _InlineReader(value).spans


def _span_text(span: InlineSpan) -> str:
    if span.kind == "formula":
        return _formula_fallback_text(span.text)
    if "super" in span.styles or "sub" in span.styles:
        lead = span.text[: len(span.text) - len(span.text.lstrip())]
        return lead + _script_text(span.text, "^" if "super" in span.styles else "_")
    return span.text


def _spans_text(spans: list[InlineSpan], *, keep_targets: bool = False) -> str:
    pieces: list[str] = []
    for index, span in enumerate(spans):
        text = _span_text(span)
        if keep_targets and span.kind == "image":
            text = text or Path(span.target).name
        pieces.append(text)
        following = spans[index + 1] if index + 1 < len(spans) else None
        if (keep_targets and span.kind != "image" and _WEB_LINK_RE.fullmatch(span.target)
                and not (following and following.kind != "image" and following.target == span.target)
                and span.target.rstrip("/") not in text and span.target.partition(":")[2] != text):
            pieces.append(f" ({span.target})")
    return _xml_safe("".join(pieces)).strip()


def plain_markdown_text(value: object, *, keep_targets: bool = False) -> str:
    """Return what a reader sees, without Markdown and HTML decoration.

    ``keep_targets`` adds link addresses and the names of undescribed images,
    for a file that can show neither.
    """
    return _spans_text(_inline_spans(value), keep_targets=keep_targets)


def _formula_parts(source: str) -> tuple[str, str]:
    """Return LaTeX body and an optional equation number from a formula."""
    value = _normalize_latex_source(source)
    tag = ""
    tag_match = re.search(r"\\tag\*?\s*\{([^{}]+)\}\s*$", value)
    if tag_match:
        tag = tag_match.group(1).strip()
        if len(tag) >= 2 and tag.startswith("(") and tag.endswith(")"):
            tag = tag[1:-1].strip()
        value = value[: tag_match.start()].rstrip()
    value = re.sub(r"^\\(?:displaystyle|textstyle|scriptstyle)\s+", "", value)
    return value, tag


_LATEX_TOKEN_RE = re.compile(r"\\[A-Za-z]+\*?|\\.|\s+|[^\\\s]|\\", re.DOTALL)
_LATEX_SPACES = frozenset({"\\,", "\\;", "\\:", "\\ ", "\\>", "\\quad", "\\qquad", "\\enspace", "\\thinspace", "~"})
# Commands that only change size, position or spacing.
_LATEX_IGNORED = frozenset(
    "\\! \\limits \\nolimits \\displaystyle \\textstyle \\scriptstyle \\hline \\rm \\bf \\it \\big \\Big \\bigg "
    "\\Bigg \\bigl \\bigr \\bigm \\Bigl \\Bigr \\Bigm \\biggl \\biggr \\Biggl \\Biggr \\left \\right \\middle "
    "\\smash \\mathop \\mathrel \\mathbin \\mathord \\boxed \\cancel \\phantom \\nonumber \\notag \\tiny \\small "
    "\\normalsize \\large \\underbrace \\overbrace \\overrightarrow \\overleftarrow \\mathstrut \\strut".split()
)
_LATEX_ACCENTS = {
    "\\hat": "\u0302", "\\widehat": "\u0302", "\\bar": "\u0304", "\\overline": "\u0305", "\\vec": "\u20d7",
    "\\tilde": "\u0303", "\\widetilde": "\u0303", "\\dot": "\u0307", "\\ddot": "\u0308", "\\underline": "\u0332",
    "\\check": "\u030c", "\\breve": "\u0306", "\\acute": "\u0301", "\\grave": "\u0300",
}
_LATEX_TEXT = re.compile(r"\\(?:text(?:bf|it|rm|sf|tt|normal)?|mbox|hbox|operatorname\*?)")
_LATEX_FONT = re.compile(r"\\(?:math(?:rm|bf|it|sf|tt|cal|scr|frak|bb|normal)|boldsymbol|bm|pmb)")
_RELATIONS = "=<>≤≥≠≈≡∼∈∉⊂⊆⊃⊇→←↔⇒⇔×÷±·"
_LATEX_FUNCTIONS = frozenset(
    "arccos arcsin arctan arg cos cosh cot coth csc deg det dim exp gcd hom inf injlim ker lg lim liminf limsup ln "
    "log max min mod bmod pmod Pr projlim sec sin sinh sup tan tanh arrayll array".split()
)
_DOUBLE_STRUCK = dict(zip("CHNPQRZ", "ℂℍℕℙℚℝℤ", strict=True))


class _LatexText:
    """Write a formula as one readable line, such as ``x₁² ≤ (a+b)/2``."""

    def __init__(self, source: str) -> None:
        self.tokens = _LATEX_TOKEN_RE.findall(source)
        self.index = 0
        self.depth = 0
        # Whether a command had no known meaning, so that the text is a guess.
        self.unknown = False

    def peek(self) -> str:
        return self.tokens[self.index] if self.index < len(self.tokens) else ""

    def take(self) -> str:
        token = self.peek()
        self.index += 1
        return token

    def skip_space(self) -> None:
        while self.peek().isspace():
            self.index += 1

    def argument(self) -> str:
        """Read the group or the single symbol that a command applies to."""
        self.skip_space()
        token = self.take()
        if token == "{":
            return self.sequence("}").strip()
        return self.symbol(token).strip()

    def raw_argument(self) -> str:
        """Read a group verbatim, for text and for names that are not shown."""
        self.skip_space()
        if self.peek() != "{":
            return self.take()
        pieces = []
        level = 0
        while self.index < len(self.tokens):
            token = self.take()
            level += (token == "{") - (token == "}")
            if not level:
                break
            pieces.append(token)
        return "".join(pieces[1:])

    def sequence(self, stop: str = "") -> str:
        pieces: list[str] = []
        # Braces nested this deep are noise; reading them flat avoids recursion.
        nested = self.depth < 60
        self.depth += 1
        while self.index < len(self.tokens):
            token = self.take()
            if token == stop and stop:
                break
            if token in {"^", "_"}:
                while pieces and not pieces[-1].strip():
                    pieces.pop()
                script = self.argument() if nested else ""
                script = script.replace("∘", "°") if token == "^" else script
                pieces.append(_script_text(script, token))
                if self.following() in {"^", "_"}:
                    self.skip_space()
            elif token == "{" and nested:
                pieces.append(self.sequence("}"))
            elif token in {"{", "}"}:
                continue
            else:
                pieces.append(self.symbol(token))
        self.depth -= 1
        return "".join(pieces)

    def following(self) -> str:
        index = self.index
        while index < len(self.tokens) and self.tokens[index].isspace():
            index += 1
        return self.tokens[index] if index < len(self.tokens) else ""

    def symbol(self, token: str) -> str:
        if not token or token in _LATEX_IGNORED or token == "$":
            if token in {"\\left", "\\right", "\\middle"}:
                self.skip_space()
                if self.peek() == ".":
                    self.index += 1
            return ""
        if token.isspace() or token in _LATEX_SPACES or token == "&":
            return " "
        if token == "'":
            return "′"
        if token[0] != "\\":
            return token
        if token == "\\\\":
            return "; "
        if not token[1:2].isalpha():
            return {"\\|": "‖"}.get(token, token[1:])
        if self.depth >= 60:
            return token[1:]
        if token in {"\\frac", "\\dfrac", "\\tfrac", "\\cfrac"}:
            return "/".join(
                part if re.fullmatch(r"[\w.]*", part) else f"({part})" for part in (self.argument(), self.argument())
            )
        if token == "\\sqrt":
            degree = ""
            self.skip_space()
            if self.peek() == "[":
                self.index += 1
                degree = _script_text(self.sequence("]"), "^")
            radicand = self.argument()
            return f"{degree}√{radicand}" if re.fullmatch(r"\w", radicand) else f"{degree}√({radicand})"
        if token in {"\\binom", "\\dbinom", "\\tbinom"}:
            return f"C({self.argument()}, {self.argument()})"
        if token in {"\\overset", "\\stackrel", "\\underset"}:
            mark, base = self.argument(), self.argument()
            return base + _script_text(mark, "_" if token == "\\underset" else "^")
        if token in _LATEX_ACCENTS:
            base = self.argument()
            return unicodedata.normalize("NFC", base + _LATEX_ACCENTS[token]) if len(base) == 1 else base
        if token == "\\not":
            self.skip_space()
            return unicodedata.normalize("NFC", self.symbol(self.take()) + "\u0338")
        if token in {"\\begin", "\\end"}:
            name = self.raw_argument()
            if token == "\\begin" and name == "array" and self.following() == "{":
                self.raw_argument()
            brackets = _MATRIX_DELIMITERS.get(name, ("", ""))
            self.skip_space()
            return self.symbol(brackets[token == "\\end"].strip(".")) or " "
        if token == "\\bmod":
            return " mod "
        if token == "\\pmod":
            return f" (mod {self.argument()})"
        if token in {"\\color", "\\label", "\\tag", "\\hspace", "\\vspace", "\\textcolor"}:
            self.raw_argument()
            return ""
        if token == "\\mathbb":
            name = self.argument()
            return "".join(_DOUBLE_STRUCK.get(character, character) for character in name)
        if _LATEX_FONT.fullmatch(token):
            return self.argument()
        if _LATEX_TEXT.fullmatch(token):
            return self.raw_argument().replace("\\", "")
        name = token[1:].rstrip("*")
        symbol = _latex_symbol(token)
        self.unknown |= not symbol and name not in _LATEX_FUNCTIONS
        return symbol or name


def _latex_symbol(command: str) -> str:
    if command == "\\prime":
        return "′"
    if _latex_symbol_code is None:
        return LATEX_SYMBOLS.get(command[1:], "")
    code = _latex_symbol_code(command)
    return "".join(chr(int(part, 16)) for part in code.split("-")).strip() if code else ""


def _formula_text(body: str) -> tuple[str, bool]:
    """Return a formula as text, and whether every command in it was understood."""
    reader = _LatexText(body)
    text = re.sub(r"\s+([,;:.)\]}])", r"\1", reader.sequence())
    text = re.sub(r"(?:; *)+(?=$|[)\]}|])", "", re.sub(r"\s+", " ", text).strip())
    # TeX ignores the space that ends a command name, as in "x\\ge 0".
    text = re.sub(rf"(?<=[^\s{_RELATIONS}])([{_RELATIONS}]) ", r"\1", re.sub(r"([(\[{]) ", r"\1", text))
    return text, not reader.unknown


def _formula_fallback_text(source: str) -> str:
    """Return a formula as text, for Excel, the text layer and very old Office versions."""
    body, tag = _formula_parts(source)
    text, _ = _formula_text(body)
    return f"{text} ({tag})" if tag else text


# Chinese, Japanese, Korean and full-width characters.
_WIDE_CHARACTER_RE = re.compile(
    "[\u2e80-\ud7ff\uf900-\ufaff\ufe30-\ufe4f\uff00-\uffef\U00020000-\U0003ffff]"
)


def _formula_font_class(base, get_font, font_path):
    """Extend Matplotlib's math font, which has no Chinese glyphs, with a system font."""
    face = _cjk_font_face()

    class FormulaFonts(base):
        def __init__(self, *args):
            super().__init__(*args)
            self._wide_font = get_font(font_path(*face)) if face else None

        def _get_glyph(self, fontname, font_class, sym):
            font = self._wide_font
            if font and _WIDE_CHARACTER_RE.fullmatch(sym) and font.get_char_index(ord(sym)):
                return font, ord(sym), False
            glyph = super()._get_glyph(fontname, font_class, sym)
            # Matplotlib draws a currency sign for a character it does not have.
            if glyph[1] == 0xA4 and len(sym) == 1 and sym != "\xa4":
                raise _FormulaImageError(f"no glyph for {sym}")
            return glyph

        def get_kern(self, *args):
            # The pair table of one font does not apply to a glyph of another.
            if _WIDE_CHARACTER_RE.fullmatch(args[2]) or _WIDE_CHARACTER_RE.fullmatch(args[6]):
                return 0.0
            return super().get_kern(*args)

    return FormulaFonts


def _load_formula_rasterizer():
    """Load Matplotlib's isolated mathtext renderer on first use.

    Exporting a document should not make the web process depend on a GUI
    backend.  ``Agg`` is explicitly selected and Matplotlib's cache is pointed
    at the container's writable temporary directory because the production
    image is read-only apart from ``/tmp``.
    """

    global _MATH_RENDERER_READY, _MATH_TO_IMAGE, _MATH_FONT_PROPERTIES
    if _MATH_RENDERER_READY:
        return _MATH_TO_IMAGE, _MATH_FONT_PROPERTIES
    with _MATH_RENDER_LOCK:
        if _MATH_RENDERER_READY:
            return _MATH_TO_IMAGE, _MATH_FONT_PROPERTIES
        try:
            cache_dir = Path(tempfile.gettempdir()) / "pandocr-matplotlib"
            cache_dir.mkdir(parents=True, exist_ok=True)
            os.environ.setdefault("MPLCONFIGDIR", str(cache_dir))
            os.environ.setdefault("MPLBACKEND", "Agg")
            import matplotlib

            matplotlib.use("Agg", force=True)
            from matplotlib.font_manager import FontPath, FontProperties, get_font
            from matplotlib.mathtext import MathTextParser, math_to_image

            fonts = MathTextParser._font_type_mapping
            fonts["custom"] = _formula_font_class(fonts["dejavusans"], get_font, FontPath)
            _MATH_TO_IMAGE = math_to_image
            _MATH_FONT_PROPERTIES = FontProperties
        except Exception:
            # The exporter remains usable in a deliberately minimal image;
            # callers then fall back to OMML/plain text below.
            _MATH_TO_IMAGE = None
            _MATH_FONT_PROPERTIES = None
        # Publish readiness only once both references are stable. A concurrent
        # export must wait here instead of caching a text fallback on first use.
        _MATH_RENDERER_READY = True
    return _MATH_TO_IMAGE, _MATH_FONT_PROPERTIES


class _FormulaImageError(RuntimeError):
    """A formula cannot be drawn faithfully, so an equation or text must replace it."""


# Commands that Matplotlib does not know, written with ones that it does. The
# meaning stays the same; anything else becomes an editable equation instead.
_MATHTEXT_REWRITES = tuple(
    (re.compile(pattern), replacement)
    for pattern, replacement in (
        (r"\\(?:displaystyle|textstyle|scriptstyle|limits|nolimits|[bB]igg?[lrm]?)(?![A-Za-z])\s*", ""),
        (r"\\(?:text)?color\s*\{[^{}]*\}", ""),
        (r"\\[dtc]frac(?![A-Za-z])", r"\\frac"),
        (r"\\operatorname\*?\s*", r"\\mathrm "),
        (r"\\dim(?![A-Za-z])", r"\\mathrm{dim}"),
        (r"\\text(bf|it|rm|tt|sf)(?![A-Za-z])", r"\\math\1"),
        (r"\\bm(?![A-Za-z])", r"\\boldsymbol"),
        (r"\\not\s*\\in(?![A-Za-z])", r"\\notin"),
        (r"\\not\s*=", r"\\neq "),
        (r"\\le(?![A-Za-z])", r"\\leq"),
        (r"\\ge(?![A-Za-z])", r"\\geq"),
        (r"\\ne(?![A-Za-z])", r"\\neq"),
        (r"\\[lr]vert(?![A-Za-z])", "|"),
        (r"\\[lr]Vert(?![A-Za-z])", r"\\|"),
        (r"\\stackrel(?![A-Za-z])", r"\\overset"),
        (r"\\coloneqq(?![A-Za-z])", ":="),
        (r"\\bmod(?![A-Za-z])", r"\\ \\mathrm{mod}\\ "),
        (r"\\pmod\s*\{([^{}]*)\}", r"\\ (\\mathrm{mod}\\ \1)"),
        (r"\\([&#])", r"\1"),
        # "x _ {i} ^ {2}" is one symbol with two scripts.
        (r"(?<!\\)\s+(?=[_^])", ""),
        (r"([_^])\s+", r"\1"),
    )
)
_LEFT_RE = re.compile(r"\\left(?![A-Za-z])\s*(\\[A-Za-z]+|\\.|.)", re.DOTALL)
_RIGHT_RE = re.compile(r"\\right(?![A-Za-z])\s*(\\[A-Za-z]+|\\.|.)", re.DOTALL)


def _mathtext_source(source: str) -> str:
    """Turn common OCR LaTeX variants into Matplotlib mathtext syntax."""

    value = _normalize_latex_source(source).strip()
    # ``math_to_image`` supplies the outer dollar delimiters.  Strip accidental
    # delimiters that can occur when an adapter nests Markdown in a cell.
    value = value.strip("$")
    for pattern, replacement in _MATHTEXT_REWRITES:
        value = pattern.sub(replacement, value)
    if len(_LEFT_RE.findall(value)) != len(_RIGHT_RE.findall(value)):
        # Half of a stretched pair, as OCR leaves it: keep the plain delimiter.
        value = re.sub(r"\\(?:left|right)(?![A-Za-z])\s*(\.?)", "", value)
    # A few OCR outputs contain a literal non-breaking space in ``\text``;
    # normalizing it avoids a parser error while retaining readable spacing.
    return value.replace("\u00a0", " ").strip()


def _split_formula_rows(value: str) -> list[str]:
    """Split an array body on TeX row separators without touching commands."""

    rows: list[str] = []
    current: list[str] = []
    index = 0
    while index < len(value):
        if value[index] == "\\":
            run_end = index
            while run_end < len(value) and value[run_end] == "\\":
                run_end += 1
            run_length = run_end - index
            # A slash run directly before ``&`` is an escaped alignment
            # marker emitted by some Markdown/OCR serializers, not a row
            # break.  Leave the marker for ``_split_formula_cells``.
            if run_length >= 1 and run_end < len(value) and value[run_end] == "&":
                current.append("&")
                index = run_end + 1
                continue
            if run_length >= 2:
                rows.append("".join(current).strip())
                current = []
                index = run_end
                while index < len(value) and value[index].isspace():
                    index += 1
                continue
        current.append(value[index])
        index += 1
    rows.append("".join(current).strip())
    return [row for row in rows if row]


def _split_formula_cells(value: str) -> list[str]:
    """Split an array row at unescaped alignment ampersands."""

    cells: list[str] = []
    current: list[str] = []
    index = 0
    while index < len(value):
        character = value[index]
        if character == "&":
            slash_count = 0
            cursor = index - 1
            while cursor >= 0 and value[cursor] == "\\":
                slash_count += 1
                cursor -= 1
            if slash_count % 2 == 0:
                cells.append("".join(current).strip())
                current = []
                index += 1
                continue
        current.append(character)
        index += 1
    cells.append("".join(current).strip())
    return cells


def _render_mathtext_piece(source: str, *, font_size: float = 12.0) -> Image.Image:
    """Render one non-array math fragment to a transparent PNG image.

    ``image.info["baseline"]`` is the distance from the top to the baseline.
    """

    value = _mathtext_source(source)
    # A space-only math box has zero glyph height. Keep an empty array cell
    # transparent and sized without asking mathtext to divide by that height.
    if not value or re.fullmatch(r"(?:\\(?:[,;:! ]|q?quad)|\s)+", value):
        em = max(1, round(font_size * FORMULA_IMAGE_DPI / 72))
        return Image.new("RGBA", (em if "quad" in value else max(1, em // 4), em), (255, 255, 255, 0))
    math_to_image, font_properties = _load_formula_rasterizer()
    if math_to_image is None or font_properties is None:
        raise _FormulaImageError("formula renderer is unavailable")
    try:
        stream = io.BytesIO()
        prop = font_properties(size=font_size, math_fontfamily="custom")
        with _MATH_RENDER_LOCK:
            depth = math_to_image(
                f"${value}$",
                stream,
                prop=prop,
                dpi=FORMULA_IMAGE_DPI,
                format="png",
                color="#0B2545",
            )
        stream.seek(0)
        image = Image.open(stream).convert("RGBA")
        # Detach from the BytesIO object before it goes out of scope.
        image.load()
    except Exception as error:
        raise _FormulaImageError(str(error)) from error
    image.info = {"baseline": image.height - round(depth * FORMULA_IMAGE_DPI / 72)}
    return image


_MATRIX_DELIMITERS = {
    "pmatrix": ("(", ")"), "bmatrix": ("[", "]"), "Bmatrix": (r"\{", r"\}"),
    "vmatrix": ("|", "|"), "Vmatrix": (r"\|", r"\|"), "cases": (r"\{", "."), "dcases": (r"\{", "."),
    "rcases": (".", r"\}"),
}
_STRAIGHT_DELIMITERS = {
    "|": 1, r"\vert": 1, r"\lvert": 1, r"\rvert": 1, r"\|": 2, r"\Vert": 2, r"\lVert": 2, r"\rVert": 2,
}


def _delimiter_image(delimiter: str, height: int, font_size: float) -> Image.Image | None:
    """Draw a bracket as tall as the rows that it encloses."""
    if delimiter in {"", "."}:
        return None
    em = font_size * FORMULA_IMAGE_DPI / 72
    stroke = max(2, round(em * 0.06))
    color = (11, 37, 69, 255)
    if bars := _STRAIGHT_DELIMITERS.get(delimiter):
        image = Image.new("RGBA", (stroke * (3 * bars - 2), height), (255, 255, 255, 0))
        for bar in range(bars):
            ImageDraw.Draw(image).rectangle((bar * stroke * 3, 0, bar * stroke * 3 + stroke - 1, height), fill=color)
        return image
    if delimiter in {"[", "]"}:
        width = max(stroke * 2, round(em * 0.28))
        image = Image.new("RGBA", (width, height), (255, 255, 255, 0))
        draw = ImageDraw.Draw(image)
        side = 0 if delimiter == "[" else width - stroke
        draw.rectangle((side, 0, side + stroke - 1, height), fill=color)
        draw.rectangle((0, 0, width, stroke - 1), fill=color)
        draw.rectangle((0, height - stroke, width, height), fill=color)
        return image
    glyph = _render_mathtext_piece(delimiter, font_size=max(22, font_size * 2.5))
    return glyph.resize((max(10, glyph.width), height), Image.Resampling.LANCZOS)


def _array_image(environment: str, columns: str, body: str, font_size: float) -> Image.Image | None:
    """Draw the rows of an array with every column aligned."""
    rows = [
        [_render_mathtext_piece(cell, font_size=font_size) for cell in _split_formula_cells(row)]
        for row in (row.replace(r"\hline", "").strip() for row in _split_formula_rows(body))
        if row
    ]
    if not rows:
        return None
    count = max(len(row) for row in rows)
    widths = [max((row[column].width for row in rows if column < len(row)), default=0) for column in range(count)]
    letters = re.sub(r"[^lcr]", "", columns)
    default = {"aligned": "rl", "align": "rl", "split": "rl"}.get(environment, "c" if "matrix" in environment else "l")
    gap = max(8, round(font_size * (0.5 if "align" in environment else 2)))
    lines = []
    for row in rows:
        baselines = [image.info.get("baseline", image.height) for image in row]
        ascent = max(baselines)
        height = ascent + max(image.height - baseline for image, baseline in zip(row, baselines, strict=True))
        line = Image.new("RGBA", (sum(widths) + gap * (count - 1), height), (255, 255, 255, 0))
        left = 0
        for column, (image, baseline) in enumerate(zip(row, baselines, strict=True)):
            alignment = letters[column] if column < len(letters) else default[column % len(default)]
            slack = widths[column] - image.width
            shift = {"l": 0, "c": slack // 2, "r": slack}[alignment]
            line.alpha_composite(image, (left + shift, ascent - baseline))
            left += widths[column] + gap
        lines.append(line)
    row_gap = max(6, round(font_size * 0.6))
    stack = Image.new("RGBA", (lines[0].width, sum(line.height + row_gap for line in lines) - row_gap), (255, 255, 255, 0))
    top = 0
    for line in lines:
        stack.alpha_composite(line, (0, top))
        top += line.height + row_gap
    return stack


def _compose_array_formula(source: str, *, font_size: float = 12.0) -> Image.Image | None:
    """Render a formula that contains matrices, cases or aligned rows.

    ``None`` means that there is no such part. Mathtext has no arrays, so each
    one is drawn separately and placed on the axis of the text around it.
    """

    value = _normalize_latex_source(source)
    matches = list(ARRAY_ENV_RE.finditer(value))
    if not matches:
        return None
    em = font_size * FORMULA_IMAGE_DPI / 72
    axis_height = round(em * 0.26)
    # Each part is an image and the height of its axis below its top edge.
    parts: list[tuple[Image.Image, int]] = []

    def add_text(text: str) -> None:
        if text.strip():
            image = _render_mathtext_piece(text, font_size=font_size)
            parts.append((image, image.info.get("baseline", image.height) - axis_height))

    position = 0
    for match in matches:
        between = value[position : match.start()]
        position = match.end()
        left, right = _MATRIX_DELIMITERS.get(match["env"], ("", ""))
        if stretched := re.search(rf"{_LEFT_RE.pattern}\s*$", between, re.DOTALL):
            between, left = between[: stretched.start()], stretched[1]
        if stretched := _RIGHT_RE.match(value[position:].lstrip()):
            position = len(value) - len(value[position:].lstrip()) + stretched.end()
            right = stretched[1]
        add_text(between)
        rows = _array_image(match["env"], match["columns"] or "", match["body"], font_size)
        if rows is None:
            continue
        height = rows.height + max(4, round(em * 0.2))
        for image in (_delimiter_image(left, height, font_size), rows, _delimiter_image(right, height, font_size)):
            if image is not None:
                parts.append((image, image.height // 2))
        # A script after the closing bracket belongs at its corner.
        while script := re.match(r"\s*([\^_])\s*(\{[^{}]*\}|\\[A-Za-z]+|[^\s\\])", value[position:]):
            image = _render_mathtext_piece(script[2], font_size=font_size * 0.7)
            corner = height // 2 + image.height // 3
            parts.append((image, corner if script[1] == "^" else image.height - corner))
            position += script.end()
    add_text(value[position:])
    if not parts:
        return None

    gap = max(6, round(em * 0.22))
    ascent = max(axis for _, axis in parts)
    descent = max(image.height - axis for image, axis in parts)
    output = Image.new(
        "RGBA", (sum(image.width + gap for image, _ in parts) - gap, ascent + descent), (255, 255, 255, 0)
    )
    left_edge = 0
    for image, axis in parts:
        output.alpha_composite(image, (left_edge, ascent - axis))
        left_edge += image.width + gap
    return output


@lru_cache(maxsize=512)
def _formula_image(
    source: str,
    display: bool = False,
    table_cell: bool = False,
) -> bytes | None:
    """Return a cached transparent PNG for a LaTeX formula.

    ``None`` means that it cannot be drawn faithfully; the caller then writes
    an editable equation or text, which loses nothing.
    """

    body, _ = _formula_parts(source)
    if not body.strip():
        return None
    try:
        image = _compose_array_formula(body, font_size=14.0 if display else 11.5)
        if image is None:
            image = _render_mathtext_piece(body, font_size=14.0 if display else 11.5)
    except _FormulaImageError:
        return None
    # ``math_to_image`` tightly crops the glyph bounding box.  Normal Word
    # paragraphs already provide enough line leading, while table cells use
    # single-line spacing and can otherwise put a subscript directly against
    # the lower border.  Add vertical breathing room only inside table cells;
    # keeping ordinary equations unchanged avoids moving equation numbers or
    # perturbing page breaks in long reports.
    if table_cell:
        image = ImageOps.expand(
            image,
            border=(0, 6, 0, 6),
            fill=(255, 255, 255, 0),
        )
    output = io.BytesIO()
    image.save(output, format="PNG", optimize=True)
    return output.getvalue()


_PICTURE_TYPES = {"PNG": ("image/png", "png"), "JPEG": ("image/jpeg", "jpg"), "GIF": ("image/gif", "gif"),
                  "BMP": ("image/bmp", "bmp"), "TIFF": ("image/tiff", "tiff")}
# Pixels per inch assumed for a cropped picture without a width hint. Pages are
# rendered at about this resolution, so a picture keeps roughly its printed size.
PICTURE_DPI = 144
MAX_PICTURE_WIDTH_IN = 6.25
MAX_PICTURE_HEIGHT_IN = 8.2
# Word refuses to open a table with more columns.
MAX_DOCX_COLUMNS = 63


class _DocxPictures:
    """Add pictures in constant time.

    python-docx rescans every picture and the whole document for each one it
    adds, which makes a document with many formulas or figures quadratic.
    """

    def __init__(self, part) -> None:
        self.part = part
        self.count = 0
        self.relationships: dict[bytes, str] = {}

    @classmethod
    def of(cls, part) -> "_DocxPictures":
        pictures = getattr(part, "_pandocr_pictures", None)
        if pictures is None:
            pictures = part._pandocr_pictures = cls(part)
        return pictures

    def add(self, run, data: bytes, width_in: float, height_in: float) -> None:
        key = hashlib.sha256(data).digest()
        relationship = self.relationships.get(key)
        if relationship is None:
            with Image.open(io.BytesIO(data)) as image:
                kind = _PICTURE_TYPES.get(image.format or "")
                if kind is None:
                    converted = io.BytesIO()
                    image.save(converted, "PNG")
                    data, kind = converted.getvalue(), _PICTURE_TYPES["PNG"]
            number = len(self.relationships) + 1
            part = ImagePart(PackURI(f"/word/media/image{number}.{kind[1]}"), kind[0], data)
            relationship = f"rIdPicture{number}"
            self.part.rels.add_relationship(RELATIONSHIP_TYPE.IMAGE, part, relationship)
            self.relationships[key] = relationship
        self.count += 1
        inline = CT_Inline.new_pic_inline(
            self.count, relationship, f"picture{self.count}", Inches(width_in), Inches(height_in)
        )
        run._r.add_drawing(inline)


def _set_picture_description(run, title: str, description: str) -> None:
    """Attach the original formula or caption as accessible metadata on a picture."""
    for element in run._r.iter(qn("wp:docPr")):
        if title:
            element.set("title", title)
        element.set("descr", _xml_safe(description))


def _append_formula_image(
    paragraph,
    source: str,
    *,
    display: bool = False,
    table_cell: bool = False,
) -> bool:
    payload = _formula_image(source, display=display, table_cell=table_cell)
    if not payload:
        return False
    try:
        with Image.open(io.BytesIO(payload)) as image:
            width_px, height_px = image.size
        width_in = min(FORMULA_IMAGE_MAX_WIDTH_IN, max(0.08, width_px / FORMULA_IMAGE_DPI))
        run = paragraph.add_run()
        _DocxPictures.of(paragraph.part).add(run, payload, width_in, width_in * height_px / width_px)
        _set_picture_description(run, "Formula", f"LaTeX formula: {_normalize_latex_source(source)}")
        return True
    except Exception:
        return False


_OMML_ACCENTS = {"^": "\u0302", "~": "\u0303", "˙": "\u0307", "¨": "\u0308", "→": "\u20d7", "ˇ": "\u030c", "˘": "\u0306"}
_OMML_LINES = {"¯", "‾", "―", "_"}


def _normalize_native_equations(root, body: str) -> None:
    """Keep editable equations intact when read by Word and LibreOffice Math."""
    for radical in root.iter(qn("m:rad")):
        if radical.find(qn("m:deg")) is None:
            # An omitted degree makes Writer consume the radicand as the index.
            properties = OxmlElement("m:radPr")
            hidden = OxmlElement("m:degHide")
            hidden.set(qn("m:val"), "1")
            properties.append(hidden)
            radical.insert(0, properties)
            radical.insert(1, OxmlElement("m:deg"))

    # The converter encodes accents and lines as separate limits, leaving a
    # line-sized gap between the base and the mark in Office applications.
    for element in list(root.iter(qn("m:limUpp"), qn("m:limLow"), qn("m:groupChr"))):
        below = element.tag == qn("m:limLow")
        if element.tag == qn("m:groupChr"):
            detail = element.find(qn("m:groupChrPr"))
            mark = detail.find(qn("m:chr")).get(qn("m:val"))
            below = detail.find(qn("m:pos")).get(qn("m:val")) == "bot"
        else:
            detail = element.find(qn("m:lim"))
            mark = "" if detail is None else "".join(detail.itertext())
        line = mark in _OMML_LINES
        accent = None if below else _OMML_ACCENTS.get(mark)
        if not line and not accent:
            continue
        element.remove(detail)
        element.tag = qn("m:bar" if line else "m:acc")
        properties = OxmlElement("m:barPr" if line else "m:accPr")
        value = OxmlElement("m:pos" if line else "m:chr")
        value.set(qn("m:val"), ("bot" if below else "top") if line else accent)
        properties.append(value)
        element.insert(0, properties)

    if not re.search(r"\\begin\{(?:array|align\*?)\}", body):
        return
    # mathml2omml represents aligned equations as a matrix. A cell starting
    # with '=' has no left operand in StarMath. Only join complete equation
    # rows, preserving optional automatic numbering and ordinary data matrices.
    for matrix in list(root.iter(qn("m:m"))):
        operators = []
        for row in matrix:
            if row.tag != qn("m:mr") or len(row) not in (2, 3):
                break
            if len(row) == 3 and not re.fullmatch(r"\(\d+\)", "".join(row[2].itertext())):
                break
            operator = next((t for t in row[1].iter(qn("m:t")) if t.text), None)
            if operator is None or operator.text not in {"=", "≤", "≥", "≠", "≈", "<", ">"}:
                break
            operators.append(operator)
        if not operators or len(operators) != len(matrix):
            continue
        matrix.tag = qn("m:eqArr")
        for row, operator in zip(list(matrix), operators, strict=True):
            run = operator.getparent()
            props = run.find(qn("m:rPr"))
            if props is None:
                props = OxmlElement("m:rPr")
                run.insert(0, props)
            props.append(OxmlElement("m:aln"))
            line = row[0]
            for cell in row[1:]:
                line.extend(list(cell))
            matrix.replace(row, line)


def _formula_omml(source: str, *, display: bool = False):
    """Build a real Word math object from a LaTeX formula, if supported."""
    if not (_latex_to_mathml and _mathml_to_omml):
        return None
    body, _ = _formula_parts(source)
    try:
        # The converter takes the brackets of a matrix with a script for
        # separate children, unless the matrix is grouped.
        body = ARRAY_ENV_RE.sub(
            lambda match: f"{{{match.group()}}}" if body[match.end() :].lstrip()[:1] in {"^", "_"} else match.group(), body
        )
        omml = _mathml_to_omml(_latex_to_mathml(body))
        if not omml or "<m:oMath" not in omml:
            return None
        # It also closes the properties of a stretched accent with the wrong tag.
        omml = re.sub(r'(<m:groupChrPr>(?:<m:[a-zA-Z]+ [^<>]*/>)*)</m:groupChr>', r"\1</m:groupChrPr>", omml)
        if "xmlns:m=" not in omml:
            omml = omml.replace("<m:oMath>", f'<m:oMath xmlns:m="{MATH_NS}">', 1)
        # Parse the fragment under a temporary root.  The converter emits an
        # ``m:oMath`` element with a namespace prefix but no declaration.
        # Parsing through a temporary root is more reliable than injecting an
        # xmlns attribute into the first tag (and also handles future converter
        # wrappers).
        if "xmlns:m=" not in omml:
            omml = f'<m:root xmlns:m="{MATH_NS}">{omml}</m:root>'
        root = parse_xml(omml)
        if root.tag == f"{{{MATH_NS}}}root":
            root = next((child for child in root if child.tag == f"{{{MATH_NS}}}oMath"), None)
            if root is None:
                return None
        # mathml2omml emits a document-level m:box wrapper. Word accepts it,
        # but LibreOffice/WPS may treat that wrapper as an empty object. Keep
        # the actual math children directly under m:oMath for interoperability.
        if len(root) == 1 and root[0].tag == f"{{{MATH_NS}}}box":
            box = root[0]
            if len(box) == 1 and box[0].tag == f"{{{MATH_NS}}}e":
                root[:] = list(box[0])
        _normalize_native_equations(root, body)
        # An unknown command would appear in the equation as its own name.
        if re.search(r"\\[A-Za-z]", "".join(root.itertext())):
            return None
        if display:
            wrapper = OxmlElement("m:oMathPara")
            wrapper.append(root)
            return wrapper
        return root
    except Exception:
        return None


def _append_formula(
    paragraph,
    source: str,
    *,
    display: bool = False,
    table_cell: bool = False,
    format_run=None,
) -> bool:
    """Write a formula as an equation or a picture, or as text if neither works."""

    def editable() -> bool:
        element = _formula_omml(source, display=display)
        if element is not None:
            paragraph._p.append(element)
        return element is not None

    def picture() -> bool:
        return _append_formula_image(paragraph, source, display=display, table_cell=table_cell)

    body, tag = _formula_parts(source)
    if not body:
        return False
    native = os.getenv("PANDOCR_DOCX_FORMULA_MODE", "image").strip().lower() in {"native", "omml", "editable"}
    written = (editable() or picture()) if native else (picture() or editable())
    text = ""
    if not written:
        # A reader can repair the LaTeX source, but not a half-converted line.
        readable, understood = _formula_text(body)
        text = readable if understood else body
    if tag:
        text += f" ({tag})"
    if text:
        run = paragraph.add_run(_xml_safe(text))
        _set_run_font(run)
        if format_run:
            format_run(run)
    return True


def _set_run_font(run, name: str = "Calibri") -> None:
    has_cjk = bool(re.search(r"[\u2e80-\u9fff\uf900-\ufaff]", run.text or ""))
    resolved_name = CJK_FONT if has_cjk else name
    run.font.name = resolved_name
    r_pr = run._element.get_or_add_rPr()
    r_fonts = r_pr.rFonts
    if r_fonts is None:
        r_fonts = OxmlElement("w:rFonts")
        r_pr.insert(0, r_fonts)
    r_fonts.set(qn("w:ascii"), resolved_name)
    r_fonts.set(qn("w:hAnsi"), resolved_name)
    r_fonts.set(qn("w:eastAsia"), CJK_FONT)
    if has_cjk:
        r_fonts.set(qn("w:hint"), "eastAsia")
        language = r_pr.find(qn("w:lang"))
        if language is None:
            language = OxmlElement("w:lang")
            r_pr.append(language)
        language.set(qn("w:val"), "zh-CN")
        language.set(qn("w:eastAsia"), "zh-CN")


def _hyperlink_run(paragraph, text: str, target: str):
    """Add a run inside a real Word hyperlink."""
    link = OxmlElement("w:hyperlink")
    link.set(qn("r:id"), paragraph.part.relate_to(target, RELATIONSHIP_TYPE.HYPERLINK, is_external=True))
    paragraph._p.append(link)
    run = Run(OxmlElement("w:r"), paragraph)
    link.append(run._r)
    run.text = text
    run.font.color.rgb = RGBColor(0x05, 0x63, 0xC1)
    run.underline = True
    return run


def _write_spans(
    paragraph,
    spans: list[InlineSpan],
    *,
    images: "_TaskImages | None" = None,
    display_math: bool = False,
    table_cell: bool = False,
    max_width_in: float = MAX_PICTURE_WIDTH_IN,
    format_run=None,
) -> None:
    """Write inline content; *format_run* sees every run, also inside links."""
    for span in spans:
        if span.kind == "formula":
            _append_formula(paragraph, span.text, display=display_math and span.display,
                            table_cell=table_cell, format_run=format_run)
            continue
        text = span.text
        if span.kind == "image":
            if images is not None and images.add(paragraph, span, max_width_in):
                continue
            text = text or Path(span.target).name
        text = _xml_safe(text)
        if not text:
            continue
        linked = span.kind != "image" and len(span.target) < 2000 and _WEB_LINK_RE.fullmatch(span.target)
        run = _hyperlink_run(paragraph, text, span.target) if linked else paragraph.add_run(text)
        styles = span.styles | ({"code"} if span.kind == "code" else set())
        _set_run_font(run, "Courier New" if "code" in styles else "Calibri")
        if "code" in styles:
            run.font.size = Pt(9.5)
        if "bold" in styles:
            run.bold = True
        if "italic" in styles:
            run.italic = True
        if "underline" in styles:
            run.underline = True
        if "strike" in styles:
            run.font.strike = True
        if "super" in styles:
            run.font.superscript = True
        elif "sub" in styles:
            run.font.subscript = True
        if format_run:
            format_run(run)


def _add_inline_markdown(paragraph, text: str, **options) -> None:
    """Add Markdown text with its emphasis, links, pictures and formulas."""
    _write_spans(paragraph, _trim_spans(_inline_spans(text)), **options)


def _trim_spans(spans: list[InlineSpan]) -> list[InlineSpan]:
    """Drop the white space at both ends of a paragraph."""
    spans = list(spans)
    for index, strip in ((0, str.lstrip), (-1, str.rstrip)):
        while spans and spans[index].kind == "text":
            text = strip(spans[index].text)
            if text:
                spans[index] = replace(spans[index], text=text)
                break
            del spans[index]
    return spans


def _is_standalone_display_formula(spans: list[InlineSpan]) -> bool:
    """Return whether a paragraph is one display formula and nothing else.

    Equation labels such as ``(5)`` are deliberately treated as mixed text;
    they are appended as a normal run after the OMML object.  This avoids
    placing a Word paragraph-level math object next to an ordinary suffix.
    """
    return len(spans) == 1 and spans[0].kind == "formula" and spans[0].display


def _display_width(text: str) -> int:
    return max((sum(2 if _WIDE_CHARACTER_RE.match(c) else 1 for c in line[:60]) for line in text.split("\n")), default=0)


def _table_column_widths(
    texts: list[list[str]], total_width: int, spanning: frozenset[tuple[int, int]] = frozenset()
) -> list[int]:
    """Share the width by content; a cell that covers several columns widens none."""
    column_count = len(texts[0])
    weights: list[float] = []
    for column in range(column_count):
        values = [row[column].strip() for index, row in enumerate(texts) if (index, column) not in spanning]
        filled = [value for value in values if value]
        numeric = len(filled) > 1 and all(_CENTERED_NUMBER_RE.fullmatch(value) for value in filled[1:])
        longest = max(map(_display_width, filled), default=0)
        weights.append(float(min(28, max(6 if numeric else 7, longest))))
    minimum = min(420, total_width // column_count)
    spare = total_width - minimum * column_count
    widths = [minimum + int(spare * weight / sum(weights)) for weight in weights]
    widths[-1] += total_width - sum(widths)
    return widths


_CENTERED_NUMBER_RE = re.compile(r"[-+]?\d+(?:[.,]\d+)?%?")


def _add_page_number(paragraph) -> None:
    paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    run = paragraph.add_run()
    field_begin = OxmlElement("w:fldChar")
    field_begin.set(qn("w:fldCharType"), "begin")
    instruction = OxmlElement("w:instrText")
    instruction.set(qn("xml:space"), "preserve")
    instruction.text = " PAGE "
    field_end = OxmlElement("w:fldChar")
    field_end.set(qn("w:fldCharType"), "end")
    run._r.extend([field_begin, instruction, field_end])


def _configure_document_styles(document: Document) -> None:
    section = document.sections[0]
    section.start_type = WD_SECTION.NEW_PAGE
    section.page_width = Inches(8.5)
    section.page_height = Inches(11)
    section.top_margin = Inches(1)
    section.right_margin = Inches(1)
    section.bottom_margin = Inches(1)
    section.left_margin = Inches(1)
    section.header_distance = Inches(0.492)
    section.footer_distance = Inches(0.492)

    normal = document.styles["Normal"]
    normal.font.name = "Calibri"
    normal.font.size = Pt(11)
    normal._element.rPr.rFonts.set(qn("w:eastAsia"), CJK_FONT)
    normal.paragraph_format.space_before = Pt(0)
    normal.paragraph_format.space_after = Pt(6)
    normal.paragraph_format.line_spacing = 1.25

    heading_tokens = {
        "Heading 1": (16, "2E74B5", 18, 10),
        "Heading 2": (13, "2E74B5", 14, 7),
        "Heading 3": (12, "1F4D78", 10, 5),
    }
    for style_name, (size, color, before, after) in heading_tokens.items():
        style = document.styles[style_name]
        style.font.name = "Calibri"
        style.font.size = Pt(size)
        style.font.bold = True
        style.font.color.rgb = RGBColor.from_string(color)
        style._element.rPr.rFonts.set(qn("w:eastAsia"), CJK_FONT)
        style.paragraph_format.space_before = Pt(before)
        style.paragraph_format.space_after = Pt(after)
        style.paragraph_format.keep_with_next = True

    for style_name in ("List Bullet", "List Number"):
        style = document.styles[style_name]
        style.font.name = "Calibri"
        style.font.size = Pt(11)
        style._element.rPr.rFonts.set(qn("w:eastAsia"), CJK_FONT)
        style.paragraph_format.left_indent = Inches(0.375)
        style.paragraph_format.first_line_indent = Inches(-0.188)
        style.paragraph_format.space_after = Pt(4)
        style.paragraph_format.line_spacing = 1.25

    _add_page_number(section.footer.paragraphs[0])


def _set_section_layout(section, *, landscape: bool) -> None:
    """Apply a deterministic page layout to a newly-created section."""

    if landscape:
        section.orientation = WD_ORIENT.LANDSCAPE
        section.page_width = Inches(11)
        section.page_height = Inches(8.5)
        section.left_margin = Inches(0.55)
        section.right_margin = Inches(0.55)
        section.top_margin = Inches(0.7)
        section.bottom_margin = Inches(0.7)
    else:
        section.orientation = WD_ORIENT.PORTRAIT
        section.page_width = Inches(8.5)
        section.page_height = Inches(11)
        section.left_margin = Inches(1)
        section.right_margin = Inches(1)
        section.top_margin = Inches(1)
        section.bottom_margin = Inches(1)
    section.header_distance = Inches(0.492)
    section.footer_distance = Inches(0.492)


MAX_PICTURE_BYTES = 25 * 1024 * 1024
# Labels that models write instead of a description.
_GENERIC_ALT_RE = re.compile(
    r"(?:header[ _]?|footer[ _]?)?(?:image|img|picture|figure|photo|chart|seal|stamp|logo|icon|graph|diagram|"
    r"图片|图像|图表|印章)(?:[ _-]?(?:box|block|body|region|\d+))?", re.IGNORECASE)


class _TaskImages:
    """Find the pictures of a task by the names that its Markdown uses."""

    def __init__(self, task: dict) -> None:
        images = task.get("images")
        self.images: dict = images if isinstance(images, dict) else {}
        self.aliases: dict[str, list[str]] = defaultdict(list)
        self.names: dict[str, list[str]] = defaultdict(list)
        self.decoded: dict[str, bytes | None] = {}
        # PaddleOCR-VL stores page images under ``ocr_images/<batch-id>_...`` but
        # emits ``imgs/<name>`` in the HTML.  The per-page markdown metadata keeps
        # the exact alias; consult it before falling back to a basename.
        pages = list(task.get("ocrResults") or [])
        batches = task.get("batchMarkdown")
        pages.extend(batches.values() if isinstance(batches, dict) else ())
        for page in pages:
            markdown = page.get("markdown", page) if isinstance(page, dict) else None
            aliases = markdown.get("images") if isinstance(markdown, dict) else None
            for source, stored in aliases.items() if isinstance(aliases, dict) else ():
                if isinstance(stored, str):
                    self.aliases[str(source).lstrip("./")].append(stored)
        for key in self.images:
            if isinstance(key, str):
                self.names[Path(key).name].append(key)

    def data(self, path: str) -> bytes | None:
        requested = str(path or "").strip()
        normalized = requested.lstrip("./")
        candidates = [requested, normalized]
        if normalized.startswith("imgs/"):
            candidates.append("ocr_images/" + normalized[5:])
        candidates.extend(self.aliases.get(normalized, ()))
        candidates.extend(self.names.get(Path(normalized).name, ()) if normalized else ())
        key = next((candidate for candidate in candidates if candidate in self.images), None)
        if key is None:
            return None
        if key not in self.decoded:
            self.decoded[key] = _decode_picture(self.images[key])
        return self.decoded[key]

    def add(self, paragraph, span: InlineSpan, max_width_in: float) -> bool:
        """Add a picture at its printed size, or smaller where that does not fit."""
        data = self.data(span.target)
        if data is None:
            return False
        try:
            with Image.open(io.BytesIO(data)) as image:
                width_px, height_px = image.size
            width_in = min(_image_width_hint(span.width) or width_px / PICTURE_DPI, max_width_in)
            width_in = max(0.1, min(width_in, MAX_PICTURE_HEIGHT_IN * width_px / height_px))
            run = paragraph.add_run()
            _DocxPictures.of(paragraph.part).add(run, data, width_in, max(0.02, width_in * height_px / width_px))
        except Exception:
            return False
        _set_picture_description(run, "", span.text or Path(span.target).name)
        return True


def _decode_picture(payload: object) -> bytes | None:
    if not isinstance(payload, str) or not payload:
        return None
    if payload.startswith("data:"):
        payload = payload.split(",", 1)[-1]
    try:
        data = base64.b64decode(payload, validate=True)
    except (ValueError, TypeError):
        return None
    if len(data) > MAX_PICTURE_BYTES:
        return None
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.verify()
    except Exception:
        return None
    return data


def _image_width_hint(width: str) -> float | None:
    """Convert an HTML width to inches on the printable page."""
    percent = re.fullmatch(r"(\d+(?:\.\d+)?)\s*%", width.strip())
    pixels = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(?:px)?", width.strip(), re.IGNORECASE)
    if percent:
        fraction = float(percent.group(1)) / 100.0
    elif pixels:
        # PaddleOCR-VL's source canvas is normally 1191 px wide.
        fraction = float(pixels.group(1)) / 1191.0
    else:
        return None
    return min(MAX_PICTURE_WIDTH_IN, MAX_PICTURE_WIDTH_IN * fraction) or None


def _parse_html_image_line(line: str) -> tuple[str, str, str] | None:
    """Extract ``alt``, ``src`` and the width hint from a line of OCR HTML."""

    match = HTML_IMAGE_LINE_RE.fullmatch(str(line or ""))
    attributes = _html_attributes(match.group("attrs") or "") if match else {}
    source = attributes.get("src", "").strip()
    if not source:
        return None
    return attributes.get("alt", "").strip(), source, attributes.get("width", "").strip()


def _add_markdown_image(
    document: Document,
    images: _TaskImages,
    alt: str,
    path: str,
    *,
    width: str = "",
) -> bool:
    """Add a centred picture with its description as a caption."""
    paragraph = document.add_paragraph()
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    description = plain_markdown_text(alt)
    if not images.add(paragraph, InlineSpan("image", description, target=path, width=width), MAX_PICTURE_WIDTH_IN):
        paragraph._element.getparent().remove(paragraph._element)
        return False
    if description and not _GENERIC_ALT_RE.fullmatch(description):
        paragraph.paragraph_format.keep_with_next = True
        caption = document.add_paragraph()
        caption.alignment = WD_ALIGN_PARAGRAPH.CENTER

        def small(run) -> None:
            run.italic = True
            run.font.size = Pt(9)
            run.font.color.rgb = RGBColor(0x66, 0x70, 0x85)

        _add_inline_markdown(caption, alt, format_run=small)
    return True


def _table_cell_element(width: int, colspan: int, vertical: str, shaded: bool):
    cell = OxmlElement("w:tc")
    properties = OxmlElement("w:tcPr")
    cell.append(properties)

    def add(name: str, **attributes: str) -> None:
        element = OxmlElement(name)
        for attribute, value in attributes.items():
            element.set(qn(f"w:{attribute}"), value)
        properties.append(element)

    # Word requires this order of the properties.
    add("w:tcW", w=str(width), type="dxa")
    if colspan > 1:
        add("w:gridSpan", val=str(colspan))
    if vertical:
        add("w:vMerge", val=vertical)
    if shaded:
        add("w:shd", val="clear", color="auto", fill="E8EEF5")
    add("w:vAlign", val="center")
    cell.append(OxmlElement("w:p"))
    return cell


def _add_docx_table(
    document: Document,
    rows: list[list[str]],
    *,
    merges: list[tuple[int, int, int, int]] | None = None,
    header_rows: int = 1,
    total_width: int = 9360,
    images: _TaskImages | None = None,
) -> None:
    """Write a table directly in its final shape.

    Merging finished cells through python-docx recalculates the whole grid for
    every merge, which takes minutes for a long table.
    """
    column_count = len(rows[0])
    # Preserve Windows paths and LaTeX commands beginning with \n.
    cells = [
        [_trim_spans(_inline_spans(re.sub(r"(?<!\\)\\n(?![a-zA-Z])", "\n", str(value)))) for value in row]
        for row in rows
    ]
    texts = [[_spans_text(spans) for spans in row] for row in cells]
    spans_at: dict[tuple[int, int], tuple[int, int]] = {}
    covered: dict[tuple[int, int], tuple[int, int]] = {}
    for start_row, start_column, end_row, end_column in merges or []:
        spans_at[start_row, start_column] = (end_row - start_row + 1, end_column - start_column + 1)
        for row in range(start_row, end_row + 1):
            for column in range(start_column, end_column + 1):
                covered[row, column] = (start_row, start_column)
    widths = _table_column_widths(
        texts, total_width, frozenset(start for start, (_, colspan) in spans_at.items() if colspan > 1)
    )

    table = document.add_table(rows=0, cols=column_count)
    table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.LEFT
    table.autofit = False
    properties = table._tbl.tblPr
    for name, attributes in (("w:tblW", {"type": "dxa", "w": str(total_width)}),
                             ("w:tblInd", {"type": "dxa", "w": "120"})):
        element = properties.find(qn(name))
        if element is None:
            element = OxmlElement(name)
            layout = properties.find(qn("w:tblLayout"))
            layout.addprevious(element) if layout is not None else properties.append(element)
        for attribute, value in attributes.items():
            element.set(qn(f"w:{attribute}"), value)
    for grid_column, width in zip(table._tbl.tblGrid, widths, strict=True):
        grid_column.set(qn("w:w"), str(width))

    # Parameter/key-value tables are conventionally centered in the value
    # column.  OCR often mixes numeric and textual values; aligning only the
    # numeric cells made one column look inconsistent in WPS/Word.
    value_column = (
        column_count == 2
        and texts[0][0].lower() in {"name", "parameter", "key"}
        and texts[0][1].lower() in {"value", "setting", "result"}
    )
    size = Pt(7.5 if column_count >= 8 else 8.5 if column_count >= 5 else 9)
    for row_index, row_cells in enumerate(cells):
        header = row_index < header_rows
        row_element = OxmlElement("w:tr")
        if header:
            row_properties = OxmlElement("w:trPr")
            marker = OxmlElement("w:tblHeader")
            marker.set(qn("w:val"), "true")
            row_properties.append(marker)
            row_element.append(row_properties)
        table._tbl.append(row_element)

        def format_run(run, header=header) -> None:
            if header:
                run.bold = True
            if run.font.size is None:
                run.font.size = size

        for column, spans in enumerate(row_cells):
            start = covered.get((row_index, column), (row_index, column))
            rowspan, colspan = spans_at.get(start, (1, 1))
            if start[1] != column:
                continue
            vertical = "" if rowspan == 1 else "restart" if start[0] == row_index else "continue"
            width = sum(widths[column : column + colspan])
            element = _table_cell_element(width, colspan, vertical, header)
            row_element.append(element)
            paragraph = Paragraph(element[-1], table)
            paragraph.paragraph_format.space_after = Pt(0)
            paragraph.paragraph_format.line_spacing = 1.0
            if start[0] != row_index:
                continue
            _write_spans(paragraph, spans, images=images, table_cell=True,
                         max_width_in=max(0.2, width / 1440 - 0.16), format_run=format_run)
            if (value_column and row_index > 0 and column == 1) or _CENTERED_NUMBER_RE.fullmatch(texts[row_index][column]):
                paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    document.add_paragraph().paragraph_format.space_after = Pt(0)


# A run of backslashes before begin/end, any other escaped character, or "$$".
_DISPLAY_MATH_TOKEN_RE = re.compile(r"(?<!\\)\\+(?=(?:begin|end)\s*\{)|\\.|\$\$")
_DISPLAY_MATH_CLOSERS = {"$$": "$$", "\\[": "\\]"}


def _display_math_tokens(line: str):
    """Yield, per delimiter outside inline code, the closer it needs and the closer it is."""
    line = re.sub(r"`[^`]*`", " ", line)
    for token in _DISPLAY_MATH_TOKEN_RE.finditer(line):
        begin = _FORMULA_ENV_BEGIN_RE.match(line, token.start())
        end = _FORMULA_ENV_END_RE.match(line, token.start())
        yield (
            begin.group("environment_name").lower() if begin else _DISPLAY_MATH_CLOSERS.get(token.group()),
            end.group("environment_name").lower() if end else token.group(),
        )


def _open_display_math(line: str, closer: str | None) -> str | None:
    """Return the delimiter that must still close a display formula after *line*."""
    for needed, closing in _display_math_tokens(line):
        if closer is None:
            closer = needed
        elif closer == closing:
            closer = None
    return closer


def _join_multiline_formulas(lines: list[str]) -> list[str]:
    """Put every display formula on one line, outside fenced code.

    The caller reads line by line, so a formula line such as ``- b`` or ``# b``
    would otherwise become a list item or heading and lose its operator.
    """
    last_closer: dict[str, int] = {}
    for index, line in enumerate(lines):
        for _, closing in _display_math_tokens(line):
            last_closer[closing] = index
    result: list[str] = []
    opened_fence = None
    index = 0
    while index < len(lines):
        line = lines[index]
        fence = _code_fence(line)
        if opened_fence:
            if fence and _closes_code_fence(fence, opened_fence):
                opened_fence = None
        elif fence:
            opened_fence = (fence.group(1)[0], len(fence.group(1)))
        closer = None if fence or opened_fence else _open_display_math(line, None)
        # "$$" also marks a price level, as in "- Cafe $$", so it must start the
        # first or the last line of the formula.
        leading = line.lstrip().startswith("$$")
        prose = closer == "$$" and _PROSE_IN_MATH_RE.search(line.rpartition("$$")[2]) is not None
        complete = blank = False
        end = index + 1
        while closer and last_closer.get(closer, -1) > index and end < len(lines):
            candidate = lines[end]
            if _code_fence(candidate) or "__PANDOCR_HTML_TABLE_" in candidate:
                break
            if closer == "$$" and "$$" in candidate and not (leading or candidate.lstrip().startswith("$$")):
                break
            remaining = _open_display_math(candidate, closer)
            # An unclosed delimiter must not swallow the paragraphs up to the
            # next formula, so only a formula without words may skip a line.
            blank = blank or not candidate.strip()
            prose = prose or _PROSE_IN_MATH_RE.search(candidate.partition("$$")[0]) is not None
            if blank and prose:
                break
            end += 1
            if remaining is None:
                complete = True
                break
            closer = remaining
        if complete:
            parts = [line.rstrip(), *(part.strip() for part in lines[index + 1 : end] if part.strip())]
            result.append(" ".join(parts))
        else:
            result.extend(lines[index:end])
        index = end
    return result


LIST_ITEM_RE = re.compile(r"^(\s*)([-*+•]|\d{1,9}[.)])\s+(.+)$")
_ALGORITHM_TITLE_RE = re.compile(r"\s*(?:\*\*)?Algorithm\s+\d+\b(?P<rest>.*)", re.IGNORECASE)
_ALGORITHM_BODY_RE = re.compile(
    r"\s*(?:\*\*)?(?:(?:Inputs?|Outputs?|Require|Ensure|Data|Results?|Parameters?|Initiali[sz](?:e|ation)|Procedure|"
    r"Function|for|while|if|repeat|return)\b|\d+\s*[:.])",
    re.IGNORECASE,
)


class _ListNumbering:
    """Give list items the numbers that were recognized, as real Word lists."""

    def __init__(self, document: Document) -> None:
        self.root = document.part.numbering_part.element
        self.levels: list[dict] = []
        self.abstract: dict[str, int] = {}
        used = [int(value) for value in self.root.xpath("./w:abstractNum/@w:abstractNumId")]
        self.next_abstract = max(used, default=0) + 1
        self.next_number = max((int(value) for value in self.root.xpath("./w:num/@w:numId")), default=0) + 1
        self.bullets = 0

    def _abstract_id(self, kind: str) -> int:
        """Define the nine levels of a list once per kind of marker."""
        if kind not in self.abstract:
            number = self.abstract[kind] = self.next_abstract
            self.next_abstract += 1
            levels = "".join(
                f'<w:lvl w:ilvl="{level}"><w:start w:val="1"/>'
                f'<w:numFmt w:val="{"bullet" if kind == "•" else "decimal"}"/>'
                f'<w:lvlText w:val="{"•◦▪"[level % 3] if kind == "•" else f"%{level + 1}{kind}"}"/><w:lvlJc w:val="left"/>'
                f'<w:pPr><w:ind w:left="{540 + 400 * level}" w:hanging="360"/></w:pPr></w:lvl>'
                for level in range(9)
            )
            element = parse_xml(
                f'<w:abstractNum {nsdecls("w")} w:abstractNumId="{number}">'
                f'<w:multiLevelType w:val="multilevel"/>{levels}</w:abstractNum>'
            )
            first = self.root.find(qn("w:num"))
            first.addprevious(element) if first is not None else self.root.append(element)
        return self.abstract[kind]

    def _new_list(self, kind: str, level: int = 0, start: int | None = None) -> int:
        number = self.next_number
        self.next_number += 1
        override = "" if start is None else (
            f'<w:lvlOverride w:ilvl="{level}"><w:startOverride w:val="{start}"/></w:lvlOverride>'
        )
        self.root.append(parse_xml(
            f'<w:num {nsdecls("w")} w:numId="{number}"><w:abstractNumId w:val="{self._abstract_id(kind)}"/>{override}</w:num>'
        ))
        return number

    def accepts(self, marker: str, content: str) -> bool:
        """Tell a list number from a year or the start of a date such as "2025. 12. 24"."""
        digits = marker[:-1]
        if not digits.isdigit():
            return True
        expected = {level["next"] for level in self.levels}
        return (digits == str(int(digits)) and int(digits) in expected) or (
            len(digits) <= 3 and (digits == "0" or digits[0] != "0")
            and not re.match(r"\d{1,2}[.．]\s*\d{4}\b", content)
        )

    def item(self, indent: int, marker: str) -> tuple[int, int]:
        """Return the list and the level of an item."""
        while len(self.levels) > 1 and indent < self.levels[-1]["indent"]:
            self.levels.pop()
        if not self.levels or (indent >= self.levels[-1]["content"] and len(self.levels) < 9):
            self.levels.append({"indent": indent, "kind": None, "next": None, "number": 0})
        level = len(self.levels) - 1
        state = self.levels[-1]
        state["indent"] = min(indent, state["indent"])
        state["content"] = indent + 2
        kind = marker[-1] if marker[:-1].isdigit() else "•"
        if kind == "•":
            self.bullets = self.bullets or self._new_list(kind)
            state.update(kind=kind, next=None, number=self.bullets)
        else:
            value = int(marker[:-1])
            if state["kind"] != kind or state["next"] != value:
                state["number"] = self._new_list(kind, level, value)
            state.update(kind=kind, next=value + 1)
        return state["number"], level


class _DocxWriter:
    """Turn the Markdown of a task into an editable Word document."""

    def __init__(self, task: dict) -> None:
        self.document = Document()
        self.images = _TaskImages(task)
        _configure_document_styles(self.document)
        self.lists = _ListNumbering(self.document)
        self.paragraph_lines: list[str] = []
        self.list_item: tuple[int, int, bool] | None = None
        # A wide HTML table is rendered in a landscape section.  Keep that
        # section active until the next actual non-wide content arrives instead
        # of immediately appending a portrait section after every table.  The
        # latter produced empty trailing pages for documents ending in a wide
        # table and unnecessary portrait transitions between adjacent wide
        # tables.
        self.landscape = False

    def title(self, task: dict) -> None:
        document = self.document
        title = _xml_safe(Path(str(task.get("name") or "OCR result")).stem)
        # Office rejects longer document properties.
        document.core_properties.title = title[:255]
        document.core_properties.subject = "PaddleOCR Local editable export"
        document.core_properties.author = "PaddleOCR Local"
        paragraph = document.add_paragraph()
        paragraph.paragraph_format.space_after = Pt(10)
        run = paragraph.add_run(title)
        _set_run_font(run)
        run.bold = True
        run.font.size = Pt(22)
        run.font.color.rgb = RGBColor(0x0B, 0x25, 0x45)
        model = _xml_safe(str(task.get("modelName") or task.get("modelId") or "PaddleOCR Local"))
        subtitle = document.add_paragraph(f"{model} · PaddleOCR Local")
        subtitle.paragraph_format.space_after = Pt(12)
        for run in subtitle.runs:
            run.font.size = Pt(9)
            run.font.color.rgb = RGBColor(0x66, 0x70, 0x85)

    def portrait(self) -> None:
        if self.landscape:
            _set_section_layout(self.document.add_section(WD_SECTION.NEW_PAGE), landscape=False)
            self.landscape = False

    def flush(self) -> None:
        """Finish the paragraph or list item that is being collected."""
        if not self.paragraph_lines:
            return
        spans = _trim_spans(_inline_spans(_join_soft_lines(self.paragraph_lines)))
        self.paragraph_lines.clear()
        item, self.list_item = self.list_item, None
        if not spans:
            return
        self.portrait()
        if item:
            number, level, ordered = item
            paragraph = self.document.add_paragraph(style="List Number" if ordered else "List Bullet")
            properties = paragraph._p.get_or_add_pPr().get_or_add_numPr()
            properties.get_or_add_ilvl().val = level
            properties.get_or_add_numId().val = number
            paragraph.paragraph_format.left_indent = Twips(540 + 400 * level)
            paragraph.paragraph_format.first_line_indent = Twips(-360)
        else:
            paragraph = self.document.add_paragraph()
        # A paragraph containing only a ``$$...$$``/``\[...\]`` block can use
        # the paragraph-level OMML container.  Mixed prose stays inline so the
        # surrounding text remains valid WordprocessingML.
        display_math = not item and _is_standalone_display_formula(spans)
        if display_math:
            paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _write_spans(paragraph, spans, images=self.images, display_math=display_math)

    def code(self, lines: list[str]) -> None:
        self.portrait()
        paragraph = self.document.add_paragraph()
        paragraph.paragraph_format.left_indent = Inches(0.18)
        paragraph.paragraph_format.right_indent = Inches(0.18)
        run = paragraph.add_run("\n".join(lines))
        _set_run_font(run, "Courier New")
        run.font.size = Pt(9)

    def heading(self, level: int, text: str) -> None:
        self.portrait()
        paragraph = self.document.add_paragraph(style=f"Heading {min(level, 3)}")
        _add_inline_markdown(paragraph, text, images=self.images)

    def quote(self, text: str) -> None:
        self.portrait()
        paragraph = self.document.add_paragraph()
        paragraph.paragraph_format.left_indent = Inches(0.25)
        paragraph.paragraph_format.right_indent = Inches(0.15)

        def format_run(run) -> None:
            run.font.color.rgb = RGBColor(0x52, 0x60, 0x76)
            run.italic = True

        _add_inline_markdown(paragraph, text, images=self.images, format_run=format_run)

    def image(self, alt: str, path: str, width: str = "") -> None:
        self.portrait()
        if not _add_markdown_image(self.document, self.images, alt, path, width=width):
            self.paragraph_lines.append(alt or Path(path).name)
            self.flush()

    def table(self, table: HtmlTableSpec) -> None:
        # Very wide scientific result tables need a landscape page; keeping the
        # rest of the report portrait preserves normal reading flow and
        # prevents method names from being split into one character per line.
        wide = len(table.rows[0]) >= 9
        if not wide:
            self.portrait()
        elif not self.landscape:
            _set_section_layout(self.document.add_section(WD_SECTION.NEW_PAGE), landscape=True)
            self.landscape = True
        _add_docx_table(self.document, table.rows, merges=table.merges, header_rows=table.header_rows,
                        total_width=14250 if wide else 9360, images=self.images)

    def algorithm(self, lines: list[str]) -> None:
        self.portrait()
        paragraph = self.document.add_paragraph()
        paragraph.paragraph_format.left_indent = Inches(0.18)
        paragraph.paragraph_format.right_indent = Inches(0.18)
        paragraph.paragraph_format.space_after = Pt(8)

        def format_run(run) -> None:
            _set_run_font(run, "Courier New")
            run.font.size = Pt(9)

        for index, line in enumerate(lines):
            if index:
                paragraph.add_run().add_break()
            # Algorithm blocks frequently contain inline/display LaTeX.
            _add_inline_markdown(paragraph, line, images=self.images, format_run=format_run)

    def literal_lines(self, text: str) -> None:
        """Write plain OCR lines one by one; they are not Markdown."""
        for line in text.split("\n"):
            paragraph = self.document.add_paragraph()
            paragraph.paragraph_format.space_after = Pt(0)
            if line.strip():
                _set_run_font(paragraph.add_run(line.strip()))

    def markdown(self, lines: list[str], tables: list[HtmlTableSpec]) -> None:
        index = 0
        while index < len(lines):
            line = lines[index]
            index += 1
            if not line.strip():
                self.flush()
                continue
            if fence := _code_fence(line):
                self.flush()
                opened = (fence.group(1)[0], len(fence.group(1)))
                start = index
                while index < len(lines) and not (
                    (closing := _code_fence(lines[index])) and _closes_code_fence(closing, opened)
                ):
                    index += 1
                info = fence.group(2).strip()
                # Without a closing fence, the rest of the line may be text.
                lost = [info] if index == len(lines) and re.search(r"[^\w+#.-]", info) else []
                self.code(lost + lines[start:index])
                index += 1
                continue
            if marker := re.fullmatch(r"__PANDOCR_HTML_TABLE_(\d+)__", line.strip()):
                self.flush()
                if int(marker.group(1)) < len(tables):
                    self.table(tables[int(marker.group(1))])
                continue
            if self._starts_algorithm(lines, index - 1):
                self.flush()
                end = self._algorithm_end(lines, index)
                self.algorithm([part.strip() for part in lines[index - 1 : end]])
                index = end
                continue
            if "|" in line and index < len(lines) and is_markdown_table_separator(lines[index]):
                self.flush()
                rows, index = _read_markdown_table(lines, index - 1)
                self.table(HtmlTableSpec(rows=rows, merges=[]))
                continue
            if picture := MARKDOWN_IMAGE_RE.fullmatch(line.strip()):
                self.flush()
                self.image(picture.group(1), picture.group(2))
                continue
            if html_image := _parse_html_image_line(line):
                self.flush()
                self.image(*html_image)
                continue
            if heading := re.match(r"^ {0,3}(#{1,6})\s+(.+)$", line):
                self.flush()
                self.heading(len(heading.group(1)), re.sub(r"\s+#+\s*$", "", heading.group(2)))
                continue
            if re.fullmatch(r"\s*([-*_])(?:[ \t]*\1){2,}\s*", line):
                self.flush()
                continue
            item = LIST_ITEM_RE.match(line)
            if item and self.lists.accepts(item.group(2), item.group(3)):
                self.flush()
                number, level = self.lists.item(len(item.group(1).expandtabs(4)), item.group(2))
                self.list_item = (number, level, item.group(2)[0].isdigit())
                content = item.group(3)
                if box := re.match(r"\[([ xX])\]\s+", content):
                    content = ("☐ " if box.group(1) == " " else "☑ ") + content[box.end():]
                self.paragraph_lines.append(content)
                continue
            if line.lstrip().startswith(">"):
                self.flush()
                self.quote(re.sub(r"^\s*(?:>\s?)+", "", line).strip())
                continue
            self.paragraph_lines.append(line)
        self.flush()

    @staticmethod
    def _starts_algorithm(lines: list[str], index: int) -> bool:
        """Tell the title of an algorithm from a sentence that mentions one."""
        title = _ALGORITHM_TITLE_RE.fullmatch(lines[index])
        if not title or (title["rest"].rstrip().endswith((".", "。", "?", "!")) and len(title["rest"]) > 40):
            return False
        following = next((line for line in lines[index + 1 : index + 4] if line.strip()), "")
        return _ALGORITHM_BODY_RE.match(following) is not None

    @staticmethod
    def _algorithm_end(lines: list[str], index: int) -> int:
        while index < len(lines) and not lines[index].strip():
            index += 1
        # HPD-Parsing emits the algorithm body as one long line and terminates
        # it with a blank line, unlike NaviDC's numbered line-by-line form.
        while index < len(lines) and lines[index].strip():
            line = lines[index]
            if (_code_fence(line) or "__PANDOCR_HTML_TABLE_" in line or re.match(r" {0,3}#{1,6}\s", line)
                    or MARKDOWN_IMAGE_RE.fullmatch(line.strip()) or _parse_html_image_line(line)
                    or ("|" in line and index + 1 < len(lines) and is_markdown_table_separator(lines[index + 1]))):
                break
            index += 1
        return index


def _line_joint(before: str, after: str) -> str:
    """Return what a line break between two characters stands for: nothing in Chinese, else a space."""
    return "" if _WIDE_CHARACTER_RE.match(before) and _WIDE_CHARACTER_RE.match(after) else " "


def _join_soft_lines(lines: list[str]) -> str:
    pieces = [lines[0].strip()]
    for previous, line in itertools.pairwise(lines):
        text = line.strip()
        escaped = previous.endswith("\\") and not previous.endswith("\\\\")
        if escaped:
            pieces[-1] = pieces[-1][:-1].rstrip()
        hard = escaped or previous.endswith("  ")
        pieces.extend(("\n" if hard else _line_joint(previous.rstrip()[-1:], text[:1]), text))
    return "".join(pieces)


def _is_plain_ocr(task: dict) -> bool:
    """PP-OCRv6 returns lines of text, not Markdown."""
    pages = [page for page in task.get("ocrResults") or [] if isinstance(page, dict)]
    return task.get("modelId") == "pp-ocrv6" or bool(pages) and all(page.get("parser") == "pp-ocrv6" for page in pages)


def build_docx(task: dict) -> bytes:
    source = normalize_markdown(task.get("markdown"))
    if not source:
        raise ExportError("Task has no Markdown result")
    writer = _DocxWriter(task)
    writer.title(task)
    if _is_plain_ocr(task):
        writer.literal_lines(source)
    else:
        markdown, tables = _prepare_html_table_markers(source)
        writer.markdown(_join_multiline_formulas(markdown.split("\n")), tables)
    output = io.BytesIO()
    writer.document.save(output)
    return output.getvalue()


def _excel_text(value: object) -> str:
    text = plain_markdown_text(value, keep_targets=True)
    if len(text) > 32_767:
        raise ExportError("An Excel cell exceeds 32,767 characters. Split the cell or export Markdown.")
    return text


def _excel_number(text: str) -> tuple[int | float, str] | None:
    """Return a number and the format that displays it exactly as recognized."""
    if not XLSX_NUMBER_RE.fullmatch(text) or sum(char.isdigit() for char in text) > 15:
        return None
    digits = text.rstrip("%").replace(",", "")
    value = Decimal(digits)
    if not value and text.startswith("-"):
        return None
    decimals = len(digits.partition(".")[2])
    number_format = ("#,##0" if "," in text else "0") + ("." + "0" * decimals if decimals else "")
    if text.endswith("%"):
        return float(value / 100), number_format + "%"
    return (float(value) if decimals else int(value)), number_format


def _write_excel_cell(cell, text: str, *, numeric: bool) -> None:
    number = _excel_number(text) if numeric else None
    if number:
        cell.value, cell.number_format = number
        return
    cell.value = text
    if text:
        # An explicit string type keeps "=..." from running without altering the
        # text; quotePrefix keeps it a string when the user edits the cell.
        cell.data_type = "s"
        cell.quotePrefix = text.startswith(("=", "+", "-", "@"))


def _spreadsheet_tables(markdown: str) -> Iterable[HtmlTableSpec]:
    """Emit both syntaxes in source order, ignoring examples in fenced code."""
    source = _without_fenced_code(normalize_markdown(markdown))
    cursor = 0
    for number, (start, end) in enumerate(_html_table_ranges(source), start=1):
        for rows in extract_markdown_tables(source[cursor:start]):
            yield HtmlTableSpec(rows=rows, merges=[])
        try:
            table = _parse_html_table(source[start:end])
        except ExportError as error:
            raise ExportError(f"HTML table {number}: {error}") from error
        if table is not None:
            yield table
        cursor = end
    for rows in extract_markdown_tables(source[cursor:]):
        yield HtmlTableSpec(rows=rows, merges=[])


def build_xlsx(task: dict) -> bytes:
    markdown = str(task.get("markdown") or "")
    tables = list(_spreadsheet_tables(markdown))
    if not tables:
        raise ExportError("Task has no Markdown tables")
    workbook = Workbook()
    workbook.remove(workbook.active)
    header_fill = PatternFill("solid", fgColor="E8EEF5")
    header_font = Font(bold=True, color="0B2545")
    for table_index, table in enumerate(tables, start=1):
        rows = table.rows
        if len(rows) > 1_048_576 or len(rows[0]) > 16_384:
            raise ExportError("Table exceeds the Excel worksheet dimensions. Split the table before exporting.")
        sheet = workbook.create_sheet(f"Table {table_index}")
        rows = [[_excel_text(value) for value in values] for values in rows]
        code_columns = {
            column_index
            for values in rows[table.header_rows:]
            for column_index, text in enumerate(values, start=1)
            if XLSX_CODE_RE.fullmatch(text)
        }
        for row_index, values in enumerate(rows, start=1):
            for column_index, text in enumerate(values, start=1):
                cell = sheet.cell(row_index, column_index)
                _write_excel_cell(cell, text, numeric=row_index > table.header_rows
                                  and column_index not in code_columns)
                cell.alignment = Alignment(vertical="top", wrap_text=True)
                if row_index <= table.header_rows:
                    cell.fill = header_fill
                    cell.font = header_font
        for start_row, start_col, end_row, end_col in table.merges:
            sheet.merge_cells(start_row=start_row + 1, start_column=start_col + 1,
                              end_row=end_row + 1, end_column=end_col + 1)
        sheet.freeze_panes = f"A{table.header_rows + 1}"
        if not table.merges and table.header_rows == 1:
            sheet.auto_filter.ref = sheet.dimensions
        for column_index in range(1, len(rows[0]) + 1):
            values = [row[column_index - 1] for row in rows]
            width = min(60, max(10, max((len(part) for value in values for part in value.split("\n")), default=10) + 2))
            sheet.column_dimensions[get_column_letter(column_index)].width = width
        sheet.sheet_view.showGridLines = False
    workbook.properties.title = Path(str(task.get("name") or "OCR tables")).stem
    workbook.properties.creator = "PaddleOCR Local"
    output = io.BytesIO()
    workbook.save(output)
    return output.getvalue()


def _csv_value(value: object) -> str:
    text = plain_markdown_text(value, keep_targets=True)
    # A spreadsheet runs a cell that starts with one of these. A negative number
    # and a dash for "none" are harmless and stay as recognized.
    if text.startswith(("=", "+", "-", "@")) and not re.fullmatch(r"-(?:-*|[\d,]+(?:\.\d+)?%?)", text):
        return f"'{text}"
    return text


def build_csv(task: dict) -> bytes:
    """Return one CSV file, or a ZIP archive with a file for each table."""
    files = []
    for table in _spreadsheet_tables(str(task.get("markdown") or "")):
        output = io.StringIO(newline="")
        writer = csv.writer(output, quoting=csv.QUOTE_ALL)
        writer.writerows([_csv_value(value) for value in row] for row in table.rows)
        # Excel reads UTF-8 only when the file starts with a byte order mark.
        files.append(output.getvalue().encode("utf-8-sig"))
    if not files:
        raise ExportError("Task has no Markdown tables")
    if len(files) == 1:
        return files[0]
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
        for number, content in enumerate(files, start=1):
            bundle.writestr(f"table-{number}.csv", content)
    return archive.getvalue()


def _source_as_pdf(source_path: Path, mime_type: str):
    """Return the PDF itself as a path, or a picture wrapped in a PDF."""
    with source_path.open("rb") as stream:
        header = stream.read(1024)
    if mime_type == "application/pdf" or is_pdf(header):
        return source_path
    try:
        return image_to_pdf(source_path.read_bytes())
    except HTTPException as error:
        raise ExportError("Source file is not a supported PDF or image") from error


def _page_number(result: dict, fallback: int) -> int:
    for key in ("sourcePage", "pageIndex", "page_index"):
        value = result.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            page = int(value)
            # Unlimited-OCR-2 numbers pages from one; every other service from zero.
            one_based = key == "sourcePage" or (key == "page_index" and result.get("parser") == "unlimited-ocr")
            return max(1, page if one_based else page + 1)
    return fallback


def _clean_lines(text: str) -> list[str]:
    """Convert formatted OCR blocks into search text with separate table rows."""
    lines = []
    opened = None
    table = False
    source = text.splitlines()
    for index, line in enumerate(source):
        fence = _code_fence(line)
        if opened:
            if fence and _closes_code_fence(fence, opened):
                opened = None
            elif line.strip():
                lines.append(line.strip())
            continue
        if fence:
            opened = (fence[1][0], len(fence[1]))
            table = False
            continue
        if "|" not in line:
            table = False
        elif not table and index + 1 < len(source):
            separator = source[index + 1]
            table = is_markdown_table_separator(separator)
        if table:
            if is_markdown_table_separator(line):
                continue
            line = " ".join(split_markdown_table_row(line))
        line = re.sub(r"^ {0,3}#{1,6}[ \t]+", "", line).strip()
        if MARKDOWN_IMAGE_RE.fullmatch(line):
            continue
        # A picture's description is not printed on the page.
        shown = _spans_text([span for span in _inline_spans(line) if span.kind != "image"])
        lines.extend(item.strip() for item in shown.splitlines() if item.strip())
    return lines


def _result_lines(result: dict) -> list[SearchLine]:
    size = coordinate_size(result)
    rotation = source_rotation(result)
    # Positions on a flattened page do not match the uploaded one.
    size = None if rotation is None else size
    angle = rotation or 0

    def located(*values):
        return unrotated_box(next((box for value in values if (box := relative_box(value, size))), None), angle)

    # Automatic document parsing also contains generated captions and KIE.
    # An explicitly empty source list forbids substituting generated content.
    source_only = isinstance(result.get("sourceTextBlocks"), list)
    lines = []
    if not source_only:
        for line in result.get("ocrLines") or []:
            if isinstance(line, dict):
                box = located(line.get("box"), line.get("poly"))
                # Raw or corrected PP-OCR transcriptions are literal text.
                texts = [s.strip() for s in str(line.get("text") or "").splitlines() if s.strip()]
                if len(texts) == 1:
                    # One detected line needs no search for printed lines.
                    quad = relative_quad(line.get("poly"), size, angle) if box else None
                    lines.append(SearchLine(texts[0], box, quad, angle))
                else:
                    lines.extend(split_block(texts, box, angle))

    pruned = result.get("prunedResult")
    detail = pruned if isinstance(pruned, dict) else {}
    blocks = result["sourceTextBlocks"] if source_only else (
        result.get("parsing_res_list") or result.get("parsingResList") or detail.get("parsing_res_list")
    )
    # Some adapters publish both line and block views. Suppress each redundant
    # representation once without removing genuinely repeated OCR rows.
    represented = Counter(line.text for line in lines)
    if isinstance(blocks, list):
        for block in blocks:
            if not isinstance(block, dict):
                continue
            value = block.get("block_content") or block.get("blockContent") or block.get("text") or ""
            box = located(block.get("block_bbox") or block.get("bbox") or block.get("blockBbox"))
            for line in split_block(_clean_lines(str(value)), box, angle):
                if represented[line.text]:
                    represented[line.text] -= 1
                else:
                    lines.append(line)
    if lines or source_only:
        return lines
    markdown = result.get("markdown")
    if isinstance(markdown, dict):
        markdown = markdown.get("text")
    return [SearchLine(text) for text in _clean_lines(str(markdown or result.get("text") or ""))]


def _markdown_page_text(task: dict, page_count: int) -> list[list[str]]:
    pages: list[list[str]] = [[] for _ in range(page_count)]
    markdown = normalize_markdown(task.get("markdown"))
    if not markdown or not page_count:
        return pages
    # A thematic break inside the last source page must not discard later text.
    for index, fragment in enumerate(re.split(r"\n\s*---\s*\n", markdown)):
        pages[min(index, page_count - 1)].extend(_clean_lines(fragment))
    return pages


def _match_key(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).split())


def _union_box(rows: list[SearchLine]):
    boxes = [row.box for row in rows if row.box]
    if not boxes:
        return None
    lefts, tops, rights, bottoms = zip(*boxes, strict=True)
    return min(lefts), min(tops), max(rights), max(bottoms)


def _displayed_page_lines(result: dict) -> list[tuple[str, list[SearchLine]]]:
    """Pair each line of a page's Markdown with the positioned OCR lines behind it."""
    positioned = _result_lines(result)
    markdown = result.get("markdown")
    if isinstance(markdown, dict):
        markdown = markdown.get("text")
    displayed = _clean_lines(normalize_markdown(markdown)) if markdown else []
    if not displayed:
        return [(line.text, [line]) for line in positioned]
    # A Markdown paragraph can join several OCR lines, so search whole-line runs.
    joined = ""
    boundaries = {0: 0}
    for index, line in enumerate(positioned, start=1):
        joined += _match_key(line.text)
        boundaries[len(joined)] = index
    pairs = []
    cursor = 0
    for text in displayed:
        key = _match_key(text)
        start = -1
        # Reading order can differ from block order, so retry from the top.
        for origin in (cursor, 0) if key else ():
            start = joined.find(key, origin)
            while start >= 0 and not (start in boundaries and start + len(key) in boundaries):
                start = joined.find(key, start + 1)
            if start >= 0:
                break
        if start < 0:
            pairs.append((text, [SearchLine(text)]))
            continue
        cursor = start + len(key)
        pairs.append((text, positioned[boundaries[start]:boundaries[cursor]]))
    return pairs


def _line_opcodes(before: list[str], after: list[str]) -> Iterable[tuple[str, int, int, int, int]]:
    """Diff two documents, splitting at lines that are unique in both.

    SequenceMatcher alone is quadratic when many short runs match, which a long
    document with frequent small differences produces.
    """
    before_counts, after_counts = Counter(before), Counter(after)
    position = {key: index for index, key in enumerate(before) if before_counts[key] == 1}
    # Longest increasing subsequence of the shared unique lines (patience diff).
    tails: list[int] = []
    chain: list[tuple[int, int, int]] = []
    tail_entries: list[int] = []
    for after_index, key in enumerate(after):
        if after_counts[key] != 1 or key not in position:
            continue
        before_index = position[key]
        slot = bisect.bisect_left(tails, before_index)
        chain.append((before_index, after_index, tail_entries[slot - 1] if slot else -1))
        if slot == len(tails):
            tails.append(before_index)
            tail_entries.append(len(chain) - 1)
        else:
            tails[slot] = before_index
            tail_entries[slot] = len(chain) - 1
    anchors = []
    entry = tail_entries[-1] if tail_entries else -1
    while entry >= 0:
        before_index, after_index, entry = chain[entry]
        anchors.append((before_index, after_index))
    i = j = 0
    for before_index, after_index in [*reversed(anchors), (len(before), len(after))]:
        if i < before_index or j < after_index:
            gap = SequenceMatcher(None, before[i:before_index], after[j:after_index])
            for tag, i1, i2, j1, j2 in gap.get_opcodes():
                yield tag, i + i1, i + i2, j + j1, j + j2
        if before_index < len(before) and after_index < len(after):
            yield "equal", before_index, before_index + 1, after_index, after_index + 1
        i, j = before_index + 1, after_index + 1


def _edited_task_lines(task: dict, page_count: int) -> list[list[SearchLine]] | None:
    """Return manually edited text to the pages and positions it was recognized at.

    The editor holds one text for the whole document. Unchanged lines keep their
    place, a changed line takes the place of the one it replaces, and an added
    line joins the page of the line before it.
    """
    original: list[tuple[int, str, list[SearchLine]]] = []
    for fallback, result in enumerate(task.get("ocrResults") or [], start=1):
        if not isinstance(result, dict):
            continue
        number = _page_number(result, fallback)
        if number > page_count:
            raise ExportError(f"OCR page {number} is outside the {page_count}-page source document")
        original.extend((number - 1, text, rows) for text, rows in _displayed_page_lines(result))
    if not original:
        return None
    edited = [
        line
        for fragment in re.split(r"\n\s*---\s*\n", normalize_markdown(task.get("markdown")))
        for line in _clean_lines(fragment)
    ]
    pages: list[list[SearchLine]] = [[] for _ in range(page_count)]
    opcodes = _line_opcodes([_match_key(text) for _, text, _ in original], [_match_key(text) for text in edited])
    for tag, i1, i2, j1, j2 in opcodes:
        if tag == "insert":
            pages[original[max(i1 - 1, 0)][0]].extend(SearchLine(text) for text in edited[j1:j2])
        elif tag != "delete":
            replacements = defaultdict(list)
            for j in range(j1, j2):
                replacements[i1 + (j - j1) * (i2 - i1) // (j2 - j1)].append(edited[j])
            for index, texts in replacements.items():
                page, text, rows = original[index]
                unchanged = len(texts) == 1 and texts[0].split() == text.split()
                pages[page].extend(rows if unchanged else split_block(texts, _union_box(rows), rows[0].angle if rows else 0))
    return pages


def _task_lines(task: dict, page_count: int) -> list[list[SearchLine]]:
    if task.get("manualEditedAt"):
        edited = _edited_task_lines(task, page_count)
        if edited is not None:
            return edited
    else:
        pages: list[list[SearchLine]] = [[] for _ in range(page_count)]
        has_source = False
        for fallback, result in enumerate(task.get("ocrResults") or [], start=1):
            if not isinstance(result, dict):
                continue
            number = _page_number(result, fallback)
            if number > page_count:
                raise ExportError(f"OCR page {number} is outside the {page_count}-page source document")
            has_source |= "sourceTextBlocks" in result
            pages[number - 1].extend(_result_lines(result))
        if has_source or any(pages):
            return pages
    return [[SearchLine(line) for line in page] for page in _markdown_page_text(task, page_count)]


def build_searchable_pdf(task: dict, source_path: Path) -> bytes:
    if any(isinstance(page, dict) and page.get('searchableText') is False for page in task.get('ocrResults') or []):
        raise ExportError('This task returns descriptions, layout, extraction or answers rather than source transcription; use JSON or document export')
    if not source_path.exists():
        raise ExportError("Task source file is missing")
    source = _source_as_pdf(source_path, str(task.get("mimeType") or ""))
    try:
        document = open_searchable_source(source)
    except (ValueError, RuntimeError) as error:
        raise ExportError("Source PDF is invalid or encrypted") from error
    try:
        pages = _task_lines(task, len(document))
        if not any(pages):
            raise ExportError("Task has no OCR text to add")
        return add_text_layer(
            document, pages, {"producer": "PaddleOCR Local", "subject": "Searchable offline OCR export"},
        )
    finally:
        close_source(document)
