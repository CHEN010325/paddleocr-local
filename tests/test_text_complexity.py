"""Regression tests for super-linear (ReDoS / quadratic) text processing.

OCR/VLM output is attacker-influenced: a crafted page can make the model emit
long runs of whitespace, backslashes or unclosed delimiters.  Each case below
used to take seconds to hours at these sizes (cubic or quadratic time) and
must now finish quickly.  The bound is generous so the tests stay stable on
slow CI machines; the old code exceeds it by orders of magnitude.
"""

import time

import pytest

import exporters
import hpd_parsing_adapter as adapter
import ovisocr3_pdf
import ovisocr3_reference
import ovisocr3_tasks
import unlimited_ocr_adapter

SIZE = 64 * 1024
TIME_LIMIT_SECONDS = 2.0


@pytest.fixture(scope="module", autouse=True)
def drawing_library_is_loaded():
    # Loading it takes seconds on a busy machine and says nothing about the text.
    exporters._formula_image("x^2")


def _elapsed(function, value):
    """Processor time, so that other tests running at the same time do not count."""
    started = time.process_time()
    function(value)
    return time.process_time() - started


EXPORTER_CASES = {
    # Cubic: three quantifiers competing for the whitespace of an unclosed tag.
    "html-tag-unclosed-whitespace": (
        lambda text: exporters.HTML_TAG_RE.sub("", text),
        "<div" + " " * SIZE + "x",
    ),
    "plain-html-tag-unclosed-whitespace": (exporters.plain_markdown_text, "<div" + " " * SIZE + "x"),
    # Fixed-point loops that removed one backslash per pass.
    "latex-backslashes-before-brace": (exporters._normalize_latex_source, "\\" * SIZE + "{"),
    "latex-backslashes-before-command": (exporters._normalize_latex_source, "\\" * SIZE + "alpha"),
    "latex-backslashes-before-variable": (exporters._normalize_latex_source, "\\" * SIZE + "a_"),
    "latex-backslashes-plain": (exporters._normalize_latex_source, "\\" * SIZE + "x"),
    "latex-whitespace-without-newline": (exporters._normalize_latex_source, " " * SIZE + "x"),
    # Retried-from-every-opener scans.
    "plain-backslashes": (exporters.plain_markdown_text, "\\" * SIZE),
    "plain-emphasis-openers": (exporters.plain_markdown_text, "**a " * (SIZE // 4) + "_b __c ~~d " * (SIZE // 10)),
    "plain-code-openers": (exporters.plain_markdown_text, "".join("`" * (n % 300 + 1) + "a" for n in range(400))),
    "plain-comment-openers": (exporters.plain_markdown_text, "<!--" * (SIZE // 4)),
    "plain-unclosed-tags": (exporters.plain_markdown_text, "<sup><b a=" * (SIZE // 10)),
    "plain-tag-attributes": (exporters.plain_markdown_text, "<div" + " a=b" * (SIZE // 4) + "<"),
    "plain-nested-links": (exporters.plain_markdown_text, "[a](x(" * (SIZE // 6)),
    "latex-text-braces": (exporters._formula_fallback_text, "{" * SIZE + "\\frac" * (SIZE // 5)),
    "latex-unclosed-arrays": (exporters._formula_image, "\\begin{array}" * (SIZE // 13)),
    "docx-soft-lines": (lambda text: exporters.build_docx({"markdown": text}), "line\n" * (SIZE // 5)),
    "plain-link-openers": (exporters.plain_markdown_text, "[" * SIZE),
    "plain-image-openers": (exporters.plain_markdown_text, "![" * (SIZE // 2)),
    "plain-link-without-paren": (exporters.plain_markdown_text, "[a](" * (SIZE // 4)),
    "plain-unclosed-paren-formulas": (exporters.plain_markdown_text, "\\(" * (SIZE // 2)),
    "plain-unclosed-bracket-formulas": (exporters.plain_markdown_text, "\\[" * (SIZE // 2)),
    "plain-escaped-paren-closer": (
        exporters.plain_markdown_text,
        "\\(" * (SIZE // 2) + "x\\\\)",
    ),
    "formula-unclosed-environments": (
        lambda text: list(exporters._iter_formula_matches(text)),
        "\\begin{equation}" * (SIZE // 16),
    ),
    "multiline-unclosed-formulas": (
        lambda text: exporters._join_multiline_formulas(text.split("\n")),
        "$$ a\nplain words here\n\n" * (SIZE // 24) + "$$",
    ),
    "multiline-unclosed-environments": (
        lambda text: exporters._join_multiline_formulas(text.split("\n")),
        "\\begin{array}\n\\begin{matrix}\n" * (SIZE // 28) + "\\end{equation}",
    ),
    "multiline-backslashes-and-backticks": (
        lambda text: exporters._join_multiline_formulas(text.split("\n")),
        "\\" * SIZE + "`" * (SIZE + 1),
    ),
    "formula-shorthand-backslashes": (
        lambda text: list(exporters._iter_formula_matches(text)),
        "x " + "\\" * SIZE + "arrayl",
    ),
    "formula-many-prices": (
        lambda text: list(exporters._iter_formula_matches(text)),
        "$5 and " * (SIZE // 7),
    ),
    "formula-unclosed-tags-between-dollars": (
        lambda text: list(exporters._iter_formula_matches(text)),
        "$" + "<a " * (SIZE // 6) + " |" * (SIZE // 4) + "$",
    ),
    "shorthand-terminator-whitespace": (
        exporters._shorthand_formula_source,
        "x = \\arrayll a " + " \\" * (SIZE // 2) + " rightx",
    ),
    "html-unclosed-tables": (exporters._prepare_html_table_markers, "<table>" * (SIZE // 7)),
    "xlsx-table-scan": (lambda text: list(exporters._spreadsheet_tables(text)), "<table>" * (SIZE // 7)),
    "html-table-heads-without-gt": (exporters._prepare_html_table_markers, "<table " * (SIZE // 7)),
    "html-table-markers": (
        lambda text: exporters._prepare_html_table_markers(text),
        "<table>" * (SIZE // 7),
    ),
    "html-unclosed-captions": (
        lambda text: exporters._prepare_html_table_markers(text),
        "<table><tr><td>a</td></tr>" + "<caption>" * (SIZE // 9) + "</table>",
    ),
}


@pytest.mark.parametrize("name", sorted(EXPORTER_CASES))
def test_exporter_text_processing_is_not_superlinear(name):
    function, value = EXPORTER_CASES[name]
    assert _elapsed(function, value) < TIME_LIMIT_SECONDS


HPD_CASES = {
    "quad-ellipsis-chain": "\\dots\\quad" * (SIZE // 10) + "\\dots",
    "whitespace-before-wrap": " " * SIZE + "x",
    "quads-before-ellipsis": "\\quad " * (SIZE // 6) + "x\\dots",
    "ellipsis-run": "\\dots " * (SIZE // 6),
}


@pytest.mark.parametrize("name", sorted(HPD_CASES))
def test_clean_formula_tail_is_not_superlinear(name):
    assert _elapsed(adapter.clean_formula_tail, HPD_CASES[name]) < TIME_LIMIT_SECONDS


def test_html_tag_regex_keeps_matching_the_same_tags():
    text = '<div class="a">x</div><br/><b >y</b><span\n>z</span><p/><divx>keep</divx><div'
    assert exporters.HTML_TAG_RE.sub("", text) == "xyz<divx>keep</divx><div"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("\\\\\\\\alpha + \\\\\\{x\\\\\\}", "\\alpha + \\{x\\}"),
        ("\\\\\\\\d_k + \\\\x^2", "d_k + x^2"),
        ("a \\\\ b", "a \\\\ b"),
        ("a\\\\b", "a\\\\b"),
    ],
)
def test_latex_backslash_runs_collapse_in_one_pass(source, expected):
    assert exporters._normalize_latex_source(source) == expected


def test_formula_scanner_matches_regex_semantics():
    text = "cost \\$5 and $x^2$ then \\(a\\) \\[b\\] $$c$$ \\\\(d\\) $ e f $ or 5$ and 6$"
    found = [match.group(0) for match in exporters._iter_formula_matches(text)]
    assert found == ["$x^2$", "\\(a\\)", "\\[b\\]", "$$c$$", "$ e f $"]


def test_links_and_images_are_flattened_as_before():
    text = "[a [b](/u) ![alt](img.png \"t\") [[x](#y) [no]( ) [z](w.md)"
    assert exporters.plain_markdown_text(text) == "[a b alt [x [no]( ) z"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("x = 1 \\quad \\dots", "x = 1"),
        ("\\left( x \\right) \\quad \\dots \\]", "\\left( x \\right) \\]"),
        ("a \\cdots \\cdots \\ldots", "a \\cdots"),
        ("y \\qquad\\quad  $$", "y  $$"),
        ("z \\dots", "z \\dots"),
        ("a \\dots\\dotsm", "a \\dots\\dotsm"),
    ],
)
def test_clean_formula_tail_results(source, expected):
    assert adapter.clean_formula_tail(source) == expected


THINK_PATTERN = r"(?:(?<!\n)\n+)?<think>\s*</think>\n*"

MODEL_OUTPUT_CASES = {
    "think-newline-run": (lambda text: __import__("re").sub(THINK_PATTERN, "\n\n", text), "\n" * SIZE + "x"),
    "caption-unclosed": (ovisocr3_tasks.caption_markdown, "<caption>" * (SIZE // 9)),
    "mermaid-unclosed": (ovisocr3_tasks.caption_markdown, "<mermaid>" * (SIZE // 9)),
    "reference-table-unclosed": (lambda text: ovisocr3_reference.TABLE.sub("", text), "<table>" * (SIZE // 7)),
    "reference-table-no-gt": (lambda text: list(ovisocr3_reference.TABLE.finditer(text)), "<table " * (SIZE // 7)),
    "pdf-image-openers": (lambda text: ovisocr3_pdf._IMAGE_LINK.sub("", text), "![" * (SIZE // 2)),
    "pdf-img-tags-no-gt": (lambda text: ovisocr3_pdf._IMAGE_LINK.sub("", text), "<img " * (SIZE // 5)),
    "pdf-img-unclosed-src": (
        lambda text: ovisocr3_pdf._IMAGE_LINK.sub("", text),
        "<img src='a>" * (SIZE // 12) + "'",
    ),
    "det-block-whitespace": (
        lambda text: list(unlimited_ocr_adapter.DET_BLOCK_RE.finditer(text)),
        "<|det|>a" + " " * SIZE,
    ),
    "det-block-unclosed-boxes": (
        lambda text: list(unlimited_ocr_adapter.DET_BLOCK_RE.finditer(text)),
        "<|det|>a[" * (SIZE // 9),
    ),
    "layout-header-whitespace": (unlimited_ocr_adapter.normalize_layout_syntax, "<BLOCK>a" + " " * SIZE),
    "layout-unclosed-headers": (unlimited_ocr_adapter.normalize_layout_syntax, "<BLOCK>a[" * (SIZE // 9) + "]"),
}


@pytest.mark.parametrize("name", sorted(MODEL_OUTPUT_CASES))
def test_model_output_processing_is_not_superlinear(name):
    function, value = MODEL_OUTPUT_CASES[name]
    assert _elapsed(function, value) < TIME_LIMIT_SECONDS


def test_think_pattern_in_sources_matches_this_test():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    for name in ("ovisocr2_adapter.py", "ovisocr3_inference.py"):
        source = (root / name).read_text(encoding="utf-8")
        assert "<think>" not in source.replace(THINK_PATTERN, "")


def test_think_pattern_strips_empty_think_blocks():
    import re

    text = "a\n\n<think>\n</think>\n\nb<think></think>\n<think> </think>c"
    assert re.sub(THINK_PATTERN, "\n\n", text) == "a\n\nb\n\n\n\nc"


def test_partial_block_header_is_removed_only_at_the_end():
    normalize = unlimited_ocr_adapter.normalize_layout_syntax
    assert normalize("Body <BLOCK>text [10, 20") == "Body "
    assert normalize("Body <BLOCK>text [10, 20\n") == "Body \n"
    assert normalize("<BLOCK>text [1, 2\nmore") == "text [1, 2\nmore"
