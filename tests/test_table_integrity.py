import io

import pytest
from docx import Document
from openpyxl import load_workbook

import exporters


def test_mixed_table_sources_keep_document_order_and_merged_headers():
    html = (
        '<table><tr><th rowspan="2">Model</th><th colspan="2">Accuracy</th></tr>'
        "<tr><th>English</th><th>Chinese</th></tr>"
        "<tr><td>Test</td><td>95</td><td>97</td></tr></table>"
    )
    md = "| Name | Score |\n| --- | --- |\n| X | 10 |\n"
    content = html + "\n\n" + md + "\n\n~~~html\n" + html + "\n~~~\n\n<table><tr><td>Last</td></tr></table>"
    book = load_workbook(io.BytesIO(exporters.build_xlsx({"markdown": content})))
    assert [sheet["A1"].value for sheet in book] == ["Model", "Name", "Last"]
    first, second, _ = book.worksheets
    assert {str(cell) for cell in first.merged_cells.ranges} == {"A1:A2", "B1:C1"}
    assert first.freeze_panes == "A3"
    assert first.auto_filter.ref is None
    assert first["C2"].font.bold and first["C3"].value == "97"
    assert second.freeze_panes == "A2" and second.auto_filter.ref == "A1:B2"


@pytest.mark.parametrize("mode", ["image", "native"])
def test_docx_table_never_interprets_backslash_n_in_path_or_math_as_a_line_break(mode, monkeypatch):
    monkeypatch.setenv("PANDOCR_DOCX_FORMULA_MODE", mode)
    md = r"| Path | Value |" + "\n| --- | --- |\n" + r"| C:\new\notes.txt | $\nabla x \neq \nu$ |"
    doc = Document(io.BytesIO(exporters.build_docx({"markdown": md})))
    first, second = doc.tables[0].rows[1].cells
    assert first.text == r"C:\new\notes.txt"
    if mode == "native":
        assert "oMath" in second._tc.xml
    else:
        assert r"\nabla x \neq \nu" in second._tc.xml
    assert "<w:br" not in second._tc.xml


def test_excel_long_values_never_get_silently_truncated():
    md = "| A | B |\n| --- | --- |\n| input | " + "x" * 32768 + " |"
    with pytest.raises(exporters.ExportError, match="32,767"):
        exporters.build_xlsx({"markdown": md})


def test_row_fully_covered_by_rowspan_keeps_following_rows_in_place():
    html = ('<table><tr></tr><tr><th rowspan="2">Title</th></tr>'
            '<tr></tr><tr></tr><tr><td>After</td></tr><tr></tr></table>')
    sheet = load_workbook(io.BytesIO(exporters.build_xlsx({"markdown": html}))).active
    assert sheet.max_row == 3 and sheet["A1"].value == "Title" and sheet["A3"].value == "After"
    assert [str(cell) for cell in sheet.merged_cells.ranges] == ["A1:A2"]
    table = Document(io.BytesIO(exporters.build_docx({"markdown": html}))).tables[0]
    assert len(table.rows) == 3 and table.cell(2, 0).text == "After"


def test_overlapping_or_unbounded_table_spans_fail_before_allocating_a_grid():
    with pytest.raises(exporters.ExportError, match="span"):
        exporters.extract_html_table_specs('<table><tr><td rowspan="4">value</td></tr></table>')
    with pytest.raises(exporters.ExportError, match="span"):
        exporters.extract_html_table_specs('<table><tr><td colspan="16385">value</td></tr></table>')
    overlap = '<table><tr><td>A</td><td rowspan="2">B</td></tr><tr><td colspan="2">C</td></tr></table>'
    with pytest.raises(exporters.ExportError, match="overlap"):
        exporters.extract_html_table_specs(overlap)
