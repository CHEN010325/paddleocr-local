import base64
import io
import json
from pathlib import Path

import pytest
from lxml import etree
from PIL import Image
from docx import Document
from openpyxl import load_workbook
from pypdf import PdfReader, PdfWriter
from reportlab.pdfgen import canvas

import exporters
from exporters import (
    ExportError,
    _load_formula_rasterizer,
    _formula_image,
    _iter_formula_matches,
    _prepare_html_table_markers,
    _formula_omml,
    _normalize_latex_source,
    _parse_html_image_line,
    _page_number,
    _preferred_cjk_font,
    _result_lines,
    _split_formula_cells,
    _split_formula_rows,
    _TaskImages,
    _task_lines,
    build_docx,
    build_searchable_pdf,
    build_xlsx,
    extract_markdown_tables,
    plain_markdown_text,
    split_markdown_table_row,
)


def test_algorithm_html_table_source_stays_code_in_docx():
    source = '```html\n<table><caption>Literal caption</caption><tr><td>LITERAL_CELL</td></tr></table>\n```\n\nAFTER_CODE'
    doc = Document(io.BytesIO(build_docx({'name': 'Algorithm', 'markdown': source})))
    assert len(doc.tables) == 0
    text = '\n'.join(p.text for p in doc.paragraphs)
    assert '<table><caption>Literal caption</caption>' in text
    assert 'LITERAL_CELL' in text and 'AFTER_CODE' in text


@pytest.mark.parametrize('opening,body,closing', [
    ('```html', '<table><tr><td>UNCLOSED_CELL</td></tr></table>', ''),
    ('````html', '```\n<table><tr><td>NESTED_CELL</td></tr></table>', '````'),
    ('```python', 'BEFORE_SENTINEL\nAlgorithm 1: EXAMPLE\nprint("<table>")', '```'),
])
def test_docx_preserves_fenced_source_verbatim_even_if_unclosed(opening, body, closing):
    markdown = opening + '\n' + body + ('\n' + closing + '\n\nAFTER_CODE' if closing else '')
    doc = Document(io.BytesIO(build_docx({'markdown': markdown})))
    texts = [p.text for p in doc.paragraphs]
    assert body in texts
    assert len(doc.tables) == 0
    if closing:
        assert texts.index(body) < texts.index('AFTER_CODE')


@pytest.mark.parametrize('fence', ['```', '~~~~'])
def test_xlsx_ignores_fenced_html_and_markdown_tables(fence):
    markdown = (fence + 'html\n<table><tr><td>FAKE_HTML</td></tr></table>\n'
                '| FAKE_MD | Value |\n| --- | --- |\n| x | y |\n' + fence
                + '\n\n<table><tr><td>REAL_CELL</td></tr></table>')
    assert [table.rows for table in _prepare_html_table_markers(markdown)[1]] == [[['REAL_CELL']]]
    assert extract_markdown_tables(markdown) == []
    workbook = load_workbook(io.BytesIO(build_xlsx({'markdown': markdown})))
    assert len(workbook.worksheets) == 1
    assert workbook.active.cell(1, 1).value == 'REAL_CELL'


def test_markdown_table_extraction_obeys_outer_fence_length_and_unclosed_tail():
    markdown = '````md\n```\n| FAKE | Value |\n| --- | --- |\n| a | b |\n````\n\n'
    markdown += '| REAL | Value |\n| --- | --- |\n| a | b |\n\n~~~md\n| FAKE | Tail |\n| --- | --- |'
    assert extract_markdown_tables(markdown) == [[['REAL', 'Value'], ['a', 'b']]]


SAMPLE_MARKDOWN = """# 项目报告

这是包含 **重点**、`code` 和 [链接](https://example.com) 的正文。

- 第一项
- 第二项

| 名称 | 数值 | 备注 |
| --- | ---: | :--- |
| Alpha | 12 | 正常 |
| Formula | =2+2 | 防注入 |

> 本地离线处理。
"""


def page_text(task, page_count):
    return [[line.text for line in page] for page in _task_lines(task, page_count)]


def result_text(result):
    return [line.text for line in _result_lines(result)]


def sample_task(**updates):
    task = {
        "name": "示例报告.pdf",
        "modelName": "PP-OCRv6",
        "mimeType": "application/pdf",
        "markdown": SAMPLE_MARKDOWN,
        "images": {},
        "ocrResults": [
            {"sourcePage": 1, "ocrLines": [{"text": "Searchable first page"}, {"text": "中文第一页"}]},
            {"sourcePage": 2, "markdown": {"text": "Searchable second page"}},
        ],
    }
    task.update(updates)
    return task


def make_pdf(path: Path, pages: int = 2):
    pdf = canvas.Canvas(str(path), pagesize=(300, 420))
    for index in range(pages):
        pdf.drawString(30, 390, f"Original page {index + 1}")
        pdf.showPage()
    pdf.save()


def test_markdown_table_parser_handles_escaped_cells_and_fences():
    markdown = """| A | B |
| --- | --- |
| x\\|y | z |

```md
| fake | table |
| --- | --- |
```
"""
    assert split_markdown_table_row(r"| x\|y | z |") == ["x|y", "z"]
    assert extract_markdown_tables(markdown) == [[["A", "B"], ["x|y", "z"]]]


def test_markdown_table_parser_preserves_backslashes_and_pipe_escape_parity():
    assert split_markdown_table_row(r"| Path | C:\temp\file.txt |") == ["Path", r"C:\temp\file.txt"]
    assert split_markdown_table_row(r"| Formula | \alpha + \beta |") == ["Formula", r"\alpha + \beta"]
    assert split_markdown_table_row(r"| Escaped | x\|y |") == ["Escaped", "x|y"]
    assert split_markdown_table_row(r"| Even | left\\|right |") == ["Even", r"left\\", "right"]
    assert split_markdown_table_row(r"| Odd | left\\\|right | tail |") == [
        "Odd",
        r"left\\|right",
        "tail",
    ]
    assert split_markdown_table_row(r"| Tail | value\|") == ["Tail", "value|"]


def test_plain_markdown_text_preserves_literal_symbols_and_unwraps_real_markup():
    literal = r"foo_bar_baz foo__bar__baz x < y > z C:\temp\file.txt \alpha + \beta"
    assert plain_markdown_text(literal) == literal
    assert plain_markdown_text(r"x\|y") == "x|y"
    assert plain_markdown_text(r"left\\|right") == r"left\\|right"
    assert plain_markdown_text("**bold** __strong__ *italic* _emphasis_ `code`") == (
        "bold strong italic emphasis code"
    )
    assert plain_markdown_text("<strong>bold</strong> <em>italic</em><br>next") == "bold italic\nnext"


def test_plain_markdown_text_preserves_currency_and_escaped_dollars():
    # A pair of currency amounts must not be consumed as one giant formula.
    assert plain_markdown_text("Cost is $5 and tax is $10.") == "Cost is $5 and tax is $10."
    assert plain_markdown_text("Price $5.00 (USD), then text.") == "Price $5.00 (USD), then text."
    assert plain_markdown_text("$ (r) $") == "(r)"
    # Markdown-escaped dollars are literal text, even when another valid
    # formula follows later in the same paragraph.
    assert plain_markdown_text(r"Literal \$x\$ and \$5; formula $y^2$") == (
        "Literal $x$ and $5; formula y²"
    )
    assert plain_markdown_text(r"Literal \$x then $y$") == "Literal $x then y"


@pytest.fixture
def image_formulas(monkeypatch):
    # The Web image defaults to editable OMML. These cases test raster mode.
    monkeypatch.setenv("PANDOCR_DOCX_FORMULA_MODE", "image")


def test_bare_equation_and_align_environments_are_exported_as_math(image_formulas):
    markdown = r"""Bare equation: \begin{equation}x^2 + y^2\tag{1}\end{equation}

\begin{align}a&=b\\c&=d\tag{2}\end{align}

\begin{array}{ll}u&=v\\w&=z\end{array}
"""
    document = Document(io.BytesIO(build_docx(sample_task(markdown=markdown))))
    math_to_image, _ = _load_formula_rasterizer()
    if math_to_image is not None:
        assert len(document.inline_shapes) >= 3
    # Environment wrappers are not leaked as literal OCR text into the DOCX.
    paragraph_text = "\n".join(paragraph.text for paragraph in document.paragraphs)
    assert "\\begin" not in paragraph_text
    assert "\\end" not in paragraph_text
    assert "(1)" in paragraph_text
    assert "(2)" in paragraph_text


def test_legacy_arrayll_shorthand_is_detected_without_math_delimiters(image_formulas):
    markdown = r"""Equation: (r,a)=\\arrayll R(q,r,a) \\& iteration=0 \\\\ R(q,d_k^1,r,a) \\& otherwise \\array (5)
"""
    document = Document(io.BytesIO(build_docx(sample_task(markdown=markdown))))
    math_to_image, _ = _load_formula_rasterizer()
    if math_to_image is not None:
        assert len(document.inline_shapes) == 1
    with io.BytesIO(build_docx(sample_task(markdown=markdown))) as stream:
        import zipfile

        with zipfile.ZipFile(stream) as archive:
            xml = archive.read("word/document.xml").decode("utf-8")
    assert "arrayll" not in xml
    assert "R(q,r,a)" not in "\n".join(paragraph.text for paragraph in document.paragraphs)
    assert "(5)" in "\n".join(paragraph.text for paragraph in document.paragraphs)


def test_legacy_arrayll_double_escaping_keeps_rows_and_subscripts_aligned(image_formulas):
    # Some JSON/Markdown layers double every backslash and escape alignment
    # ampersands.  The renderer must restore the two-column array instead of
    # drawing a literal ``\\``/``&`` string or losing the subscript.
    markdown = r"""(r,a)=\\arrayll LLM.generate(q)\\&if iteration=0\\\\ LLM.generate(q,\\d_k^1)\\&otherwise\\array (5)"""
    match = next(__import__("exporters")._iter_formula_matches(markdown))
    source = __import__("exporters")._formula_source_from_match(match)
    normalized = __import__("exporters")._normalize_latex_source(source)
    body = __import__("exporters").ARRAY_ENV_RE.search(normalized).group("body")
    rows = _split_formula_rows(body)
    assert [_split_formula_cells(row) for row in rows] == [
        ["LLM.generate(q)", "if iteration=0"],
        ["LLM.generate(q,d_k^1)", "otherwise"],
    ]
    payload = build_docx(sample_task(markdown=markdown))
    document = Document(io.BytesIO(payload))
    math_to_image, _ = _load_formula_rasterizer()
    if math_to_image is not None:
        assert len(document.inline_shapes) == 1


def test_html_table_br_is_preserved_in_docx_and_xlsx():
    markdown = (
        "<table><tr><th>Method</th><th>Details</th></tr>"
        "<tr><td>A</td><td>line one<br>line two</td></tr></table>"
    )
    spec = _prepare_html_table_markers(markdown)[1][0]
    assert spec.rows[1][1] == "line one\nline two"
    document = Document(io.BytesIO(build_docx(sample_task(markdown=markdown))))
    assert document.tables[0].cell(1, 1).text == "line one\nline two"
    workbook = load_workbook(io.BytesIO(build_xlsx(sample_task(markdown=markdown))))
    assert workbook["Table 1"]["B2"].value == "line one\nline two"


def test_markdown_helpers_handle_boundary_inputs(monkeypatch):
    monkeypatch.setenv("PANDOCR_DOCX_CJK_FONT", "Project Test Font")
    assert _preferred_cjk_font() == "Project Test Font"
    assert split_markdown_table_row("a|b\\") == ["a", "b\\"]
    assert split_markdown_table_row("| a | b") == ["a", "b"]
    assert extract_markdown_tables("single cell\n---\n") == []
    assert extract_markdown_tables("| a | b |\n| --- | --- |\ninvalid\n") == [[["a", "b"]]]


def test_docx_export_is_editable_and_uses_expected_structure():
    payload = build_docx(sample_task())
    document = Document(io.BytesIO(payload))
    text = "\n".join(paragraph.text for paragraph in document.paragraphs)
    assert "示例报告" in text
    assert "项目报告" in text
    assert "第一项" in text
    assert len(document.tables) == 1
    assert document.tables[0].cell(1, 0).text == "Alpha"
    assert document.sections[0].top_margin.inches == pytest.approx(1.0, abs=0.01)
    assert document.styles["Normal"].paragraph_format.line_spacing == pytest.approx(1.25)


def test_docx_export_handles_images_code_numbered_lists_and_fallbacks():
    image = io.BytesIO()
    Image.new("RGB", (120, 60), "navy").save(image, format="PNG")
    encoded = base64.b64encode(image.getvalue()).decode()
    markdown = """## Rich content

1. Numbered *item*

![Embedded preview](asset.png)

![Unavailable preview](missing.png)

---

```python
print('offline')
```
"""
    task = sample_task(markdown=markdown, images={"asset.png": f"data:image/png;base64,{encoded}"})
    payload = build_docx(task)
    document = Document(io.BytesIO(payload))
    text = "\n".join(paragraph.text for paragraph in document.paragraphs)
    assert "Numbered item" in text
    assert "Embedded preview" in text
    assert "Unavailable preview" in text
    assert "print('offline')" in text
    assert len(document.inline_shapes) == 1
    assert any(paragraph.style.name == "List Number" for paragraph in document.paragraphs)


def test_docx_export_resolves_paddleocr_vl_html_images_and_tag_star_formulas(image_formulas):
    image = io.BytesIO()
    Image.new("RGB", (160, 90), "navy").save(image, format="JPEG")
    encoded = base64.b64encode(image.getvalue()).decode()
    markdown = (
        '<div style="text-align: center;"><img src="imgs/chart.jpg" alt="Chart" width="36%" /></div>\n\n'
        '$$\\mathrm{m o d e l}=\\operatorname{N o r m}(x)\\tag*{(1)}$$'
    )
    task = sample_task(
        markdown=markdown,
        images={"ocr_images/batch_chart.jpg": encoded},
        ocrResults=[
            {
                "markdown": {
                    "images": {"imgs/chart.jpg": "ocr_images/batch_chart.jpg"}
                }
            }
        ],
    )
    assert _parse_html_image_line(markdown.splitlines()[0]) == ("Chart", "imgs/chart.jpg", "36%")
    assert __import__("exporters")._formula_parts(r"\mathrm{m o d e l}\tag*{(1)}") == (
        r"\mathrm{model}",
        "1",
    )
    document = Document(io.BytesIO(build_docx(task)))
    math_to_image, _ = _load_formula_rasterizer()
    if math_to_image is not None:
        assert len(document.inline_shapes) == 2
    chart = document.inline_shapes[0]
    assert chart.width.inches == pytest.approx(2.25, abs=0.01)
    # A label that only names the kind of block is not a caption.
    assert "Chart" not in "\n".join(paragraph.text for paragraph in document.paragraphs)
    assert chart._inline.docPr.get("descr") == "Chart"


def test_docx_export_handles_unclosed_fence_and_requires_markdown():
    payload = build_docx(sample_task(markdown="Before\n\n```\nunclosed code"))
    document = Document(io.BytesIO(payload))
    assert "unclosed code" in "\n".join(paragraph.text for paragraph in document.paragraphs)
    with pytest.raises(ExportError, match="no Markdown result"):
        build_docx(sample_task(markdown=""))


def test_docx_and_xlsx_exports_preserve_literal_special_text():
    markdown = r"""# Literal text

foo_bar_baz foo__bar__baz

x < y > z

C:\temp\file.txt and \alpha + \beta

**bold** _italic_ <strong>HTML bold</strong>

| Kind | Value |
| --- | --- |
| Path | C:\temp\file.txt |
| Formula | \alpha + \beta |
| Symbols | foo_bar_baz and x < y > z |
| Escaped pipe | x\|y |
"""

    document = Document(io.BytesIO(build_docx(sample_task(markdown=markdown))))
    paragraph_text = "\n".join(paragraph.text for paragraph in document.paragraphs)
    assert "foo_bar_baz foo__bar__baz" in paragraph_text
    assert "x < y > z" in paragraph_text
    assert r"C:\temp\file.txt and \alpha + \beta" in paragraph_text
    assert "bold italic HTML bold" in paragraph_text
    assert document.tables[0].cell(1, 1).text == r"C:\temp\file.txt"
    assert document.tables[0].cell(2, 1).text == r"\alpha + \beta"
    assert document.tables[0].cell(3, 1).text == "foo_bar_baz and x < y > z"
    assert document.tables[0].cell(4, 1).text == "x|y"

    workbook = load_workbook(io.BytesIO(build_xlsx(sample_task(markdown=markdown))))
    sheet = workbook["Table 1"]
    assert sheet["B2"].value == r"C:\temp\file.txt"
    assert sheet["B3"].value == r"\alpha + \beta"
    assert sheet["B4"].value == "foo_bar_baz and x < y > z"
    assert sheet["B5"].value == "x|y"


def test_image_payload_validation_rejects_unknown_invalid_and_oversized_data(monkeypatch):
    task = {"images": {"invalid": "not-base64", "too-big": "payload"}}
    assert _TaskImages(task).data("missing") is None
    assert _TaskImages(task).data("invalid") is None
    monkeypatch.setattr("exporters.base64.b64decode", lambda *_args, **_kwargs: b"x" * (25 * 1024 * 1024 + 1))
    assert _TaskImages(task).data("too-big") is None


def test_xlsx_export_preserves_tables_and_neutralizes_formulas():
    payload = build_xlsx(sample_task())
    workbook = load_workbook(io.BytesIO(payload), data_only=False)
    sheet = workbook["Table 1"]
    assert sheet["A1"].value == "名称"
    assert sheet["B2"].value == 12
    assert (sheet["B3"].value, sheet["B3"].data_type, sheet["B3"].quotePrefix) == ("=2+2", "s", 1)
    assert sheet.freeze_panes == "A2"
    assert sheet.auto_filter.ref == "A1:C3"


def test_xlsx_export_requires_at_least_one_table():
    with pytest.raises(ExportError, match="no Markdown tables"):
        build_xlsx(sample_task(markdown="Plain text"))


def test_xlsx_export_supports_multiple_tables_and_caps_column_width():
    markdown = f"| A | B |\n| --- | --- |\n| {'x' * 100} | @cmd |\n\n| C | D |\n| --- | --- |\n| +1 | -2 |"
    workbook = load_workbook(io.BytesIO(build_xlsx(sample_task(markdown=markdown))))
    assert workbook.sheetnames == ["Table 1", "Table 2"]
    assert workbook["Table 1"].column_dimensions["A"].width == 60
    assert workbook["Table 1"]["B2"].value == "@cmd"
    assert workbook["Table 2"]["A2"].value == "+1"
    assert workbook["Table 2"]["B2"].value == -2


def test_xlsx_numbers_are_summable_and_display_as_recognized():
    cells = {
        "-12.50": (-12.5, "0.00"), "1,234.50": (1234.5, "#,##0.00"), "-1,234": (-1234, "#,##0"),
        "15%": (0.15, "0%"), "3.25%": (0.0325, "0.00%"), "2026": (2026, "0"), "0": (0, "0"),
    }
    texts = ["-", "--", "-0", "+86 138", "010-1234", "1,23", "12.", "2026-12-24", "$5.00", "#N/A", "=1+1", ""]
    values = [*cells, *texts]
    markdown = "\n".join(["| " + " | ".join("c" * len(values)) + " |", "|" + " --- |" * len(values),
                          "| " + " | ".join(values) + " |"])
    sheet = load_workbook(io.BytesIO(build_xlsx(sample_task(markdown=markdown))))["Table 1"]
    row = sheet[2]
    assert [(cell.value, cell.number_format) for cell in row[:len(cells)]] == list(cells.values())
    assert [cell.value or "" for cell in row[len(cells):]] == texts
    assert not {"f", "e"} & {cell.data_type for cell in row}


def test_xlsx_keeps_codes_as_text_for_the_whole_column():
    markdown = ("| 2025 | 电话 | 卡号 | 数量 |\n| --- | --- | --- | --- |\n"
                "| 00123 | 13800138000 | 6222020200112233445 | 7 |\n| 456 | 114 | 1 | 8 |")
    sheet = load_workbook(io.BytesIO(build_xlsx(sample_task(markdown=markdown))))["Table 1"]
    assert list(sheet.values) == [
        ("2025", "电话", "卡号", "数量"),
        ("00123", "13800138000", "6222020200112233445", 7),
        ("456", "114", "1", 8),
    ]


def test_searchable_pdf_keeps_pages_and_adds_text_layer(tmp_path):
    source = tmp_path / "source.pdf"
    make_pdf(source)
    payload = build_searchable_pdf(sample_task(), source)
    reader = PdfReader(io.BytesIO(payload))
    assert len(reader.pages) == 2
    assert "Original page 1" in (reader.pages[0].extract_text() or "")
    assert "Searchable first page" in (reader.pages[0].extract_text() or "")
    assert "Searchable second page" in (reader.pages[1].extract_text() or "")
    assert reader.metadata.producer == "PaddleOCR Local"


def test_searchable_pdf_uses_manually_edited_paginated_markdown(tmp_path):
    source = tmp_path / "source.pdf"
    make_pdf(source)
    task = sample_task(
        manualEditedAt=1,
        markdown="Corrected first page\n\n---\n\nCorrected second page",
        ocrResults=[
            {"sourcePage": 1, "ocrLines": [{"text": "STALE OCR FIRST"}]},
            {"sourcePage": 2, "ocrLines": [{"text": "STALE OCR SECOND"}]},
        ],
    )

    assert page_text(task, 2) == [["Corrected first page"], ["Corrected second page"]]
    reader = PdfReader(io.BytesIO(build_searchable_pdf(task, source)))
    first_page = reader.pages[0].extract_text() or ""
    second_page = reader.pages[1].extract_text() or ""
    assert "Corrected first page" in first_page
    assert "Corrected second page" in second_page
    assert "STALE OCR FIRST" not in first_page
    assert "STALE OCR SECOND" not in second_page


def test_searchable_pdf_unescapes_literal_pipe_in_text_layer(tmp_path):
    source = tmp_path / "source.pdf"
    make_pdf(source, pages=1)
    task = sample_task(
        manualEditedAt=1,
        markdown=r"Literal x\|y and C:\temp\file.txt",
        ocrResults=[],
    )
    extracted = PdfReader(io.BytesIO(build_searchable_pdf(task, source))).pages[0].extract_text() or ""
    assert "Literal x|y" in extracted
    assert r"x\|y" not in extracted
    assert r"C:\temp\file.txt" in extracted


def test_searchable_pdf_accepts_an_image_source(tmp_path):
    source = tmp_path / "source.png"
    Image.new("RGB", (320, 180), "white").save(source)
    task = sample_task(mimeType="image/png", ocrResults=[{"sourcePage": 1, "text": "Image OCR text"}])
    reader = PdfReader(io.BytesIO(build_searchable_pdf(task, source)))
    assert len(reader.pages) == 1
    assert "Image OCR text" in (reader.pages[0].extract_text() or "")


def test_searchable_pdf_validates_source_and_ocr_text(tmp_path):
    missing = tmp_path / "missing.pdf"
    with pytest.raises(ExportError, match="source file is missing"):
        build_searchable_pdf(sample_task(), missing)

    invalid = tmp_path / "invalid.pdf"
    invalid.write_bytes(b"not a PDF")
    with pytest.raises(ExportError, match="invalid or encrypted"):
        build_searchable_pdf(sample_task(), invalid)

    unsupported = tmp_path / "source.bin"
    unsupported.write_bytes(b"not an image")
    with pytest.raises(ExportError, match="not a supported PDF or image"):
        build_searchable_pdf(sample_task(mimeType="application/octet-stream"), unsupported)

    source = tmp_path / "empty.pdf"
    make_pdf(source, pages=1)
    with pytest.raises(ExportError, match="no OCR text"):
        build_searchable_pdf(sample_task(markdown="", ocrResults=[]), source)


def test_searchable_pdf_rejects_password_encrypted_source_with_export_error(tmp_path):
    source = tmp_path / "source.pdf"
    make_pdf(source, pages=1)
    reader = PdfReader(source)
    writer = PdfWriter()
    for page in reader.pages:
        writer.add_page(page)
    writer.encrypt("secret")
    encrypted = tmp_path / "encrypted.pdf"
    with encrypted.open("wb") as stream:
        writer.write(stream)

    with pytest.raises(ExportError, match="encrypted"):
        build_searchable_pdf(sample_task(), encrypted)


def test_page_text_helpers_map_formats_deduplicate_and_fallback_to_markdown():
    assert _page_number({"sourcePage": 0}, 3) == 1
    assert _page_number({"pageIndex": 1.9}, 3) == 2
    assert _page_number({"page_index": 4}, 3) == 5
    assert _page_number({"sourcePage": True}, 3) == 3
    assert result_text(
        {
            "ocrLines": [{"text": "same"}, "ignored"],
            "parsing_res_list": [{"block_content": "same\nnew"}, "ignored"],
            "text": "unused",
        }
    ) == ["same", "new"]
    assert result_text({"parsingResList": [{"blockContent": "block"}]}) == ["block"]
    assert result_text({"markdown": {"text": "md line"}}) == ["md line"]
    assert result_text({"text": "plain line"}) == ["plain line"]

    task = {"ocrResults": ["ignored"], "markdown": "first\n\n---\n\nsecond"}
    assert page_text(task, 2) == [["first"], ["second"]]
    assert page_text({"markdown": "single\npage"}, 2) == [["single", "page"], []]
    assert page_text({"markdown": ""}, 1) == [[]]


def test_unpositioned_long_text_is_wrapped_and_remains_extractable(tmp_path):
    source = tmp_path / "source.pdf"
    make_pdf(source, pages=1)
    long_text = "Searchable " + "x" * 1000 + "\x00 control"
    output = build_searchable_pdf({"ocrResults": [{"text": long_text}]}, source)
    extracted = PdfReader(io.BytesIO(output)).pages[0].extract_text() or ""
    assert "Searchable" in extracted
    assert "control" in extracted


def test_html_tables_remain_structured_in_docx_and_xlsx():
    markdown = "Before\n\n<table><tr><th>Methods</th><th>ACC</th></tr><tr><td>FLARE</td><td>0.82</td></tr></table>\n\nAfter"
    assert [table.rows for table in _prepare_html_table_markers(markdown)[1]] == [[['Methods', 'ACC'], ['FLARE', '0.82']]]
    task = sample_task(markdown=markdown)
    document = Document(io.BytesIO(build_docx(task)))
    assert len(document.tables) == 1
    assert [[cell.text for cell in row.cells] for row in document.tables[0].rows] == [
        ['Methods', 'ACC'], ['FLARE', '0.82']
    ]
    workbook = load_workbook(io.BytesIO(build_xlsx(task)))
    assert list(workbook['Table 1'].values) == [('Methods', 'ACC'), ('FLARE', 0.82)]


def test_html_table_spans_are_expanded_and_merged_in_docx():
    markdown = (
        '<table><tr><td rowspan="2">Method</td><td colspan="2">Score</td></tr>'
        '<tr><td>EM</td><td>ACC</td></tr><tr><td>Demo</td><td>1</td><td>2</td></tr></table>'
    )
    spec = _prepare_html_table_markers(markdown)[1][0]
    assert len(spec.rows) == 3
    assert len(spec.rows[0]) == 3
    assert spec.merges == [(0, 0, 1, 0), (0, 1, 0, 2)]
    document = Document(io.BytesIO(build_docx(sample_task(markdown=markdown))))
    table = document.tables[0]
    assert len(table.rows) == 3
    assert len(table.rows[0].cells) == 3
    assert table.cell(0, 0)._tc is table.cell(1, 0)._tc
    assert table.cell(0, 1)._tc is table.cell(0, 2)._tc


def test_docx_wide_table_sections_do_not_add_trailing_or_duplicate_transitions():
    def wide_table(value: str) -> str:
        header = "".join(f"<th>{value}{index}</th>" for index in range(10))
        row = "".join(f"<td>{index}</td>" for index in range(10))
        return f"<table><tr>{header}</tr><tr>{row}</tr></table>"

    wide = wide_table("wide")
    only_wide = Document(io.BytesIO(build_docx(sample_task(markdown=wide))))
    assert [str(section.orientation) for section in only_wide.sections] == [
        "PORTRAIT (0)",
        "LANDSCAPE (1)",
    ]

    adjacent_wide = Document(
        io.BytesIO(build_docx(sample_task(markdown=f"{wide}\n\n{wide}")))
    )
    assert [str(section.orientation) for section in adjacent_wide.sections] == [
        "PORTRAIT (0)",
        "LANDSCAPE (1)",
    ]


def test_latex_delimiters_are_removed_without_leaking_backslashes():
    text = plain_markdown_text(r"$(r,a)=\\arrayll R(q,r,a) \& iteration=0 \\ R(q,d_k^1,r,a)$")
    assert "$" not in text
    assert "\\" not in text
    assert "R(q,r,a)" in text


def test_docx_formulas_are_rasterized_with_array_layout_when_renderer_is_available(image_formulas):
    math_to_image, _ = _load_formula_rasterizer()
    if math_to_image is None:
        pytest.skip("optional formula rasterizer is not installed in this test environment")
    markdown = r'''Inline $T_{l_k}^{\prime}=H_{l_k}\in R^{u\times d_{model}}$.

$$\mathrm{logit}_{l_k}=\mathrm{Prober}_{l_k}(T\prime_{l_k}) \tag{3}$$

$$ (r,\hat{a})=\left\{\begin{array}{ll}LLM.generate(q)&\text{if iteration}=0\\LLM.generate(q,\{d_k\}_{1}^{j})&\text{otherwise}\end{array}\right. \tag{5}$$

<table><tr><th>Formula</th><th>Value</th></tr><tr><td>$\theta$</td><td>$x^2+\frac{1}{N}$</td></tr></table>'''
    payload = build_docx(sample_task(markdown=markdown))
    document = Document(io.BytesIO(payload))
    # Three prose equations plus the two formula cells should be pictures;
    # no malformed literal array command or invisible OMML object is emitted.
    assert len(document.inline_shapes) >= 5
    assert document.tables[0].cell(1, 0).text == ""
    assert document.tables[0].cell(1, 1).text == ""
    with io.BytesIO(payload) as stream:
        import zipfile

        with zipfile.ZipFile(stream) as archive:
            xml = archive.read("word/document.xml").decode("utf-8")
    assert "arrayll" not in xml
    assert "oMath" not in xml
    assert "LaTeX formula:" in xml


@pytest.mark.parametrize("formula", [
    r"\sum_{i=1}^{n} w_i x_i",
    r"\frac{1}{\sqrt{2\pi}}\exp\left(-\frac{x^2}{2}\right)",
    r"\int_{0}^{\infty}e^{-t}\,dt=1",
    r"\hat{y}_{t+1} = \alpha x_t + (1-\alpha)y_t",
    r"P(A\mid B)=\frac{P(B\mid A)P(A)}{P(B)}",
    r"\nabla_{\theta}\mathcal{L}=\mathbf{0}",
])
def test_formula_rendering_on_portable_samples(formula):
    # The private task below is optional. These public examples run in CI.
    png = _formula_image(formula, display=True)
    assert png and png.startswith(b"\x89PNG\r\n\x1a\n")
    with Image.open(io.BytesIO(png)) as rendered:
        assert rendered.width > 8 and rendered.height > 8
        assert rendered.convert("RGBA").getchannel("A").getbbox() is not None


def test_formula_image_renderer_handles_all_real_task_formulas():
    math_to_image, _ = _load_formula_rasterizer()
    if math_to_image is None:
        pytest.skip("optional formula rasterizer is not installed in this test environment")
    import json

    task_path = Path("data/tasks/mtmcje66-jzihwb/result.json")
    if not task_path.exists():
        pytest.skip("local real-task fixture is not present")
    task = json.loads(task_path.read_text(encoding="utf-8"))
    formulas = []
    for match in __import__("exporters").FORMULA_RE.finditer(task.get("markdown", "")):
        source = next(group for group in match.groups() if group is not None)
        if source not in formulas:
            formulas.append(source)
    assert formulas
    for source in formulas:
        image = _formula_image(source, display=True)
        assert image and image.startswith(b"\x89PNG\r\n\x1a\n")


def test_formula_images_keep_transparent_inset_for_table_cell_borders():
    math_to_image, _ = _load_formula_rasterizer()
    if math_to_image is None:
        pytest.skip("optional formula rasterizer is not installed in this test environment")
    payload = _formula_image(
        r"\sum_{i=1}^{N} y_i",
        display=False,
        table_cell=True,
    )
    assert payload
    image = Image.open(io.BytesIO(payload)).convert("RGBA")
    bbox = image.getchannel("A").getbbox()
    assert bbox is not None
    assert bbox[1] > 0
    assert bbox[3] < image.height


def test_docx_formulas_are_native_omml_and_handle_ocr_escaping():
    # The source mirrors the malformed doubled-command/array spelling emitted
    # by older OCR responses and the valid LaTeX returned by current adapters.
    malformed = r"\\left\\{\\begin{array}{ll}a&\\text{if }x=0\\\\b&\\text{otherwise}\\end{array}\\right."
    assert "\\\\text" in malformed
    normalized = _normalize_latex_source(malformed)
    assert r"\begin{array}{ll}" in normalized
    assert r"\text{if }" in normalized
    element = _formula_omml(normalized)
    assert element is not None
    xml = etree.tostring(element, encoding="unicode")
    assert "oMath" in xml
    assert "m:" in xml
    assert "arrayll" not in xml
    assert "text" not in xml


def test_docx_display_formula_is_rasterized_and_algorithm_lines_are_math(image_formulas):
    markdown = r"""# Formula smoke

$$L = -\frac{1}{N} \sum_{i=1}^{N} [y_i \log(p_i)]$$

Algorithm 1 Probing
1: Compute $(r,\hat{a})=\left\{\begin{array}{ll}q&\text{if }x=0\\r&\text{otherwise}\end{array}\right.$
Output: $\hat{a}$
    """
    document = Document(io.BytesIO(build_docx(sample_task(markdown=markdown))))
    math_to_image, _ = _load_formula_rasterizer()
    xml = document._element.xml
    # With the production rasterizer, display and algorithm equations are
    # pictures so Office suites do not silently drop OMML on import.
    if math_to_image is not None:
        assert len(document.inline_shapes) >= 3
        assert "oMath" not in xml
    # The algorithm's formula must never be emitted as literal OCR commands.
    assert "arrayll" not in xml


def test_docx_native_formula_mode_writes_editable_omml(monkeypatch):
    monkeypatch.setenv("PANDOCR_DOCX_FORMULA_MODE", "native")
    document = Document(io.BytesIO(build_docx(sample_task(markdown="$$x^2 + y^2$$"))))
    xml = document._element.xml
    assert "oMath" in xml
    assert "LaTeX formula:" not in xml


def test_native_radicals_preserve_degree_and_fraction_denominator(monkeypatch):
    monkeypatch.setenv("PANDOCR_DOCX_FORMULA_MODE", "native")
    md = r"$$\frac{1}{\sqrt{2\pi}}\exp\left(-\frac{x^2}{2}\right)+\sqrt[3]{x}\tag{2}$$"
    doc = Document(io.BytesIO(build_docx(sample_task(markdown=md))))
    root = doc._element
    assert len(root.xpath(".//m:f")) == 2
    assert root.xpath(".//m:den//m:rad/m:radPr/m:degHide/@m:val") == ["1"]
    assert len(root.xpath(".//m:den//m:rad/m:deg")) == 1
    assert root.xpath(".//m:den//m:rad/m:e//m:t/text()") == ["2", "π"]
    assert root.xpath(".//m:rad/m:deg//m:t/text()") == ["3"]
    assert "(2)" in root.xml


@pytest.mark.parametrize("formula", [
    r"\begin{array}{ll}u&=v\\w&=z\end{array}",
    r"\begin{align}u&=v\\w&=z\end{align}",
])
def test_native_aligned_equalities_keep_both_sides_together(formula, monkeypatch):
    monkeypatch.setenv("PANDOCR_DOCX_FORMULA_MODE", "native")
    doc = Document(io.BytesIO(build_docx(sample_task(markdown="$$" + formula + "$$"))))
    rows = doc._element.xpath(".//m:eqArr/m:e")
    ns = {"m": "http://schemas.openxmlformats.org/officeDocument/2006/math"}
    expected = ["u=v(1)", "w=z(2)"] if "{align}" in formula else ["u=v", "w=z"]
    assert ["".join(row.itertext()).strip() for row in rows] == expected
    assert all(len(row.findall(".//m:aln", ns)) == 1 for row in rows)


def test_native_matrix_columns_and_piecewise_conditions_remain_separate(monkeypatch):
    monkeypatch.setenv("PANDOCR_DOCX_FORMULA_MODE", "native")
    md = r"$$\begin{matrix}a&b\\c&d\end{matrix}+\begin{array}{ll}x&x>0\\y&x=0\end{array}$$"
    doc = Document(io.BytesIO(build_docx(sample_task(markdown=md))))
    assert len(doc._element.xpath(".//m:m/m:mr/m:e")) == 8
    assert not doc._element.xpath(".//m:eqArr")


def test_native_accents_attach_to_the_base_without_changing_named_limits(monkeypatch):
    monkeypatch.setenv("PANDOCR_DOCX_FORMULA_MODE", "native")
    md = r"$$\hat{y}_{t+1} + \tilde{x} + \dot{r} + \ddot{a} + \overset{N}{s}$$"
    root = Document(io.BytesIO(build_docx(sample_task(markdown=md))))._element
    assert root.xpath(".//m:acc/m:accPr/m:chr/@m:val") == ["\u0302", "\u0303", "\u0307", "\u0308"]
    assert root.xpath(".//m:acc/m:e//m:t/text()") == ["y", "x", "r", "a"]
    assert root.xpath(".//m:limUpp/m:lim//m:t/text()") == ["N"]


INLINE_MATH_SAMPLES = json.loads((Path(__file__).parent / "fixtures/inline_math.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize(("text", "formulas"), INLINE_MATH_SAMPLES, ids=[text for text, _ in INLINE_MATH_SAMPLES])
def test_exports_find_the_same_formulas_as_the_preview(text, formulas):
    assert [match.group(0) for match in _iter_formula_matches(text)] == formulas


def docx_blocks(markdown):
    """Return (style, text, formulas) for every paragraph after the title and model lines."""
    document = Document(io.BytesIO(build_docx(sample_task(markdown=markdown, images={}))))
    return [
        (paragraph.style.name, paragraph.text, [
            prop.get("descr").removeprefix("LaTeX formula: ") for prop in paragraph._p.xpath(".//wp:docPr")
        ])
        for paragraph in document.paragraphs[2:]
    ], document


@pytest.mark.parametrize(("markdown", "before", "formula", "after"), [
    ("$$\nf(x) = a\n- b\n+ c\n$$", "", "f(x) = a - b + c", ""),
    ("$$ a\n- b $$", "", "a - b", ""),
    ("$$\nx =\n1. 5 + y\n$$", "", "x = 1. 5 + y", ""),
    ("$$\na\n> b\n$$", "", "a > b", ""),
    ("$$\na = b\n\n- c\n$$", "", "a = b - c", ""),
    ("\\[\na = b\n- c\n\\]", "", "a = b - c", ""),
    ("\\begin{cases}\na\n- b\n\\end{cases}", "", "\\begin{cases} a - b \\end{cases}", ""),
    ("$$\n\\begin{array}{l} a \\\\[2pt]\n- b \\end{array}\n$$", "", "\\begin{array}{l} a \\\\  - b \\end{array}", ""),
    ("where $$\na\n- b\n$$ holds", "where ", "a - b", " holds"),
])
def test_docx_keeps_multiline_formulas_in_one_piece(markdown, before, formula, after, monkeypatch):
    monkeypatch.setenv("PANDOCR_DOCX_FORMULA_MODE", "image")
    blocks, _ = docx_blocks(f"Intro\n\n{markdown}\n\n- real item")
    assert blocks == [
        ("Normal", "Intro", []), ("Normal", before + after, [formula]), ("List Bullet", "real item", [])
    ]


def test_docx_multiline_formulas_in_lists_and_native_mode(monkeypatch):
    markdown = "- so $$\n  a\n  - b\n  $$\n- next"
    monkeypatch.setenv("PANDOCR_DOCX_FORMULA_MODE", "image")
    assert docx_blocks(markdown)[0] == [("List Bullet", "so ", ["a - b"]), ("List Bullet", "next", [])]
    monkeypatch.setenv("PANDOCR_DOCX_FORMULA_MODE", "native")
    blocks, document = docx_blocks(markdown)
    assert [style for style, _, _ in blocks] == ["List Bullet", "List Bullet"]
    assert document.element.xml.count("<m:oMath>") == 1


@pytest.mark.parametrize(("markdown", "expected"), [
    ("- Cafe: $$\n- Hotel: $$", [("List Bullet", "Cafe: $$"), ("List Bullet", "Hotel: $$")]),
    ("# Cafe $$\n# Hotel $$", [("Heading 1", "Cafe $$"), ("Heading 1", "Hotel $$")]),
    ("Cafe $$\n\nHotel $$", [("Normal", "Cafe $$"), ("Normal", "Hotel $$")]),
    ("Use `$$` first\n- and `$$` last", [("Normal", "Use $$ first"), ("List Bullet", "and $$ last")]),
    ("$$ a = b\n\n- item\n\nSome text", [("Normal", "$$ a = b"), ("List Bullet", "item"), ("Normal", "Some text")]),
    ("$$ a\n\nSome more text\n\n$$", [("Normal", "$$ a"), ("Normal", "Some more text"), ("Normal", "$$")]),
    ("```\n$$\na\n- b\n$$\n```", [("Normal", "$$\na\n- b\n$$")]),
    ("$$ a\n```\n- b $$\n```", [("Normal", "$$ a"), ("Normal", "- b $$")]),
])
def test_docx_does_not_join_ordinary_lines_with_dollar_signs(markdown, expected):
    assert docx_blocks(markdown)[0] == [(*block, []) for block in expected]


def test_docx_keeps_price_level_tables():
    _, document = docx_blocks("| Name | Level |\n| --- | --- |\n| Cafe | $$ |\n| Hotel | $$ |")
    assert [[cell.text for cell in row.cells] for row in document.tables[0].rows] == [
        ["Name", "Level"], ["Cafe", "$$"], ["Hotel", "$$"]
    ]


needs_cjk_font = pytest.mark.skipif(exporters._cjk_font_face() is None, reason="no Chinese font installed")


@needs_cjk_font
@pytest.mark.parametrize("template", [
    "{}=v", r"S_{{\text{{{}}}}}=ab", r"\frac{{{}}}{{t}}", r"\begin{{cases}} 1, & \text{{{}}} \\ 0, & x \end{{cases}}",
])
def test_formula_images_draw_chinese_characters(template, caplog):
    # Every missing character used to become the same placeholder symbol.
    images = {exporters._formula_image(template.format(word)) for word in ("路程", "时间", "，；", "¤¤")}
    assert None not in images and len(images) == 4
    assert "dummy symbol" not in caplog.text


@pytest.fixture
def without_cjk_font(monkeypatch):
    from matplotlib.mathtext import MathTextParser

    monkeypatch.setattr(exporters, "_CJK_FONT_FILES", ())
    monkeypatch.setattr(exporters, "_MATH_RENDERER_READY", False)
    monkeypatch.setitem(MathTextParser._font_type_mapping, "custom", None)
    exporters._formula_image.cache_clear()
    yield
    exporters._formula_image.cache_clear()


@pytest.mark.parametrize("formula", ["速度 = \\frac{s}{t}", "\\begin{cases} 1, & 速度 \\\\ 0, & x \\end{cases}"])
def test_docx_formula_stays_editable_when_no_font_can_draw_it(formula, without_cjk_font, monkeypatch):
    monkeypatch.setenv("PANDOCR_DOCX_FORMULA_MODE", "image")
    _, document = docx_blocks(f"where ${formula}$ and $x^2$")
    paragraph = document.paragraphs[2]._p
    assert "速度" in "".join(paragraph.xpath(".//m:t/text()"))
    assert len(paragraph.xpath(".//w:drawing")) == 1, "x^2 is still an image"


def test_docx_formula_becomes_text_when_it_can_be_neither_drawn_nor_converted(without_cjk_font, monkeypatch):
    monkeypatch.setenv("PANDOCR_DOCX_FORMULA_MODE", "image")
    monkeypatch.setattr(exporters, "_formula_omml", lambda *_args, **_kwargs: None)
    assert docx_blocks("where $\\unknowncommand{速度}=v$")[0] == [("Normal", "where \\unknowncommand{速度}=v", [])]


def test_cjk_font_face_is_selected_by_name_in_a_collection(tmp_path, monkeypatch):
    from fontTools.ttLib import TTCollection, TTFont
    from matplotlib import get_data_path

    collection = TTCollection()
    collection.fonts = [TTFont(Path(get_data_path(), "fonts/ttf", name)) for name in ("DejaVuSans.ttf", "STIXGeneral.ttf")]
    collection.save(tmp_path / "fonts.ttc")
    monkeypatch.setattr(exporters, "_CJK_FONT_FILES", (
        (tmp_path / "missing.ttc", "STIXGeneral"), (tmp_path / "fonts.ttc", "Other"), (tmp_path / "fonts.ttc", "STIXGeneral"),
    ))
    assert exporters._cjk_font_face() == (str(tmp_path / "fonts.ttc"), 1)


@pytest.mark.parametrize("mode", ["image", "native"])
def test_docx_keeps_prices_as_text_beside_real_formulas(mode, monkeypatch):
    monkeypatch.setenv("PANDOCR_DOCX_FORMULA_MODE", mode)
    prose = "Revenue rose from $12.5 million to a mid-year $15.2 million, or $5-$10 per unit."
    markdown = (
        f"{prose}\n\nwhere $x^2$ holds\n\n"
        "<table><tr><td>Sales</td><td>$1,234.00 - $5,678.00</td></tr></table>\n\n"
        "| Plan | Price |\n| --- | --- |\n| A | $5/month or $50/year |"
    )
    document = Document(io.BytesIO(build_docx(sample_task(markdown=markdown, images={}))))
    assert prose in [paragraph.text for paragraph in document.paragraphs]
    assert [table.rows[-1].cells[1].text for table in document.tables] == [
        "$1,234.00 - $5,678.00", "$5/month or $50/year"
    ]
    xml = document.element.xml
    assert (xml.count("<w:drawing>"), xml.count("<m:oMath>")) == ((1, 0) if mode == "image" else (0, 1))
