"""Recognized content must survive the export to Word, Excel and plain text."""

import base64
import csv
import io
import json
import re
import time
import zipfile
from pathlib import Path

import pytest
from docx import Document
from docx.oxml.ns import qn
from openpyxl import load_workbook
from PIL import Image

import exporters as ex


def docx(markdown, **task):
    return Document(io.BytesIO(ex.build_docx({"markdown": markdown, "name": "t.pdf", **task})))


def body(document):
    """Paragraph texts after the title and the model line."""
    return [paragraph.text for paragraph in document.paragraphs[2:]]


def sheet(markdown):
    return load_workbook(io.BytesIO(ex.build_xlsx({"markdown": markdown}))).active


def grid(document, index=0):
    return [[cell.text for cell in row.cells] for row in document.tables[index].rows]


def picture(width, height, kind="PNG", color="navy"):
    stream = io.BytesIO()
    Image.new("RGB", (width, height), color).save(stream, kind)
    return base64.b64encode(stream.getvalue()).decode()


def numbers(document):
    """The number or bullet that Word shows before each list item."""
    root = document.part.numbering_part.element
    counters, shown = {}, []
    for paragraph in document.paragraphs:
        properties = paragraph._p.pPr.numPr if paragraph._p.pPr is not None else None
        if properties is None:
            continue
        number, level = properties.numId.val, properties.ilvl.val
        definition = root.xpath(f'./w:num[@w:numId="{number}"]')[0]
        abstract = definition.xpath("./w:abstractNumId/@w:val")[0]
        text = root.xpath(f'./w:abstractNum[@w:abstractNumId="{abstract}"]/w:lvl[@w:ilvl="{level}"]/w:lvlText/@w:val')[0]
        start = definition.xpath(f'./w:lvlOverride[@w:ilvl="{level}"]/w:startOverride/@w:val')
        value = counters[number, level] = counters.get((number, level), int(start[0]) - 1 if start else 0) + 1
        shown.append((level, text.replace(f"%{level + 1}", str(value)), paragraph.text))
    return shown


@pytest.mark.parametrize(("source", "text"), [
    ("外形尺寸 100 * 200 * 300 mm", "外形尺寸 100 * 200 * 300 mm"),
    ("*p<0.05, **p<0.01, ***p<0.001", "*p<0.05, **p<0.01, ***p<0.001"),
    ("***x*** **a *b* c** __d__ _e_ ~~f~~", "x a b c d e f"),
    (r"\*not\* a_b_c C:\temp\new", r"*not* a_b_c C:\temp\new"),
    ("若 a<b 且 c>d", "若 a<b 且 c>d"),
    ("x<s and y>t", "x<s and y>t"),
    ("a<b>c", "a<b>c"),
    ("a &lt;b&gt; &amp; AT&T", "a <b> & AT&T"),
    ("面积 10<sup>6</sup> m<sup>2</sup>", "面积 10⁶ m²"),
    ("结论<sup>[12]</sup> CO<sub>2</sub> x<sup>a;b</sup>", "结论[12] CO₂ x^(a;b)"),
    ("<p>a</p><p>b</p><ul><li>x</li></ul>", "a\nb\n• x"),
    ("<!-- note -->text", "text"),
    ("如文献 [12](Smith, 2020) 所述", "如文献 [12](Smith, 2020) 所述"),
    ("[a]($x$) [no]( )", "[a](x) [no]( )"),
    ("[官网](https://example.com/x)", "官网"),
    ("`<div class=\"a\">` 和 `echo $A=$B`", '<div class="a"> 和 echo $A=$B'),
    ("<code>$A=$B &lt;</code>", "$A=$B <"),
    ("`` a`b `` and ` ` and \\`c`", "a`b and   and `c`"),
    ("**定理 1. 设 $x>0$ 则成立**", "定理 1. 设 x>0 则成立"),
    (r"Accuracy $\alpha$ (mean) of $x_1$ items", "Accuracy α (mean) of x₁ items"),
    ("![图 <b>1</b> $x$](a.png)", "图 <b>1</b> x"),
    ('<img alt="Stamp" src="a.png"><img alt="no source">', "Stamp"),
    ("$$a `b` c$$ `code`", "a `b` c code"),
    ("</b>stray</a>", "stray"),
])
def test_text_is_what_a_reader_sees(source, text):
    assert ex.plain_markdown_text(source) == text


def test_text_can_keep_what_only_a_link_or_a_file_name_tells():
    source = "[官网](https://example.com/x) <https://a.b> [**mail** me](mailto:a@b.cn) [https://e.com](https://e.com/) ![](p/q.png)"
    assert ex.plain_markdown_text(source, keep_targets=True) == (
        "官网 (https://example.com/x) <https://a.b> mail me (mailto:a@b.cn) https://e.com q.png"
    )


@pytest.mark.parametrize(("latex", "text"), [
    (r"\left(\frac{a}{b}\right) \le 5", "(a/b) ≤ 5"),
    (r"25 ^ {\circ} \mathrm{C}", "25° C"),
    (r"\sum\limits_{i=1}^{n} x _ {i} ^ {2}", "∑ᵢ₌₁ⁿ xᵢ²"),
    (r"10^{-3} \times \frac{x+1}{2}", "10⁻³ × (x+1)/2"),
    (r"\sqrt{2}+\sqrt[3]{x+y}", "√2+³√(x+y)"),
    (r"x\not\in A, \hat{y} \neq \overline{AB}", "x∉A, ŷ ≠ AB"),
    (r"\begin{pmatrix}1&2\\3&4\end{pmatrix}^{T}", "(1 2; 3 4)ᵀ"),
    (r"\begin{array}{ll}a&b\\ \end{array}", "a b"),
    (r"\binom{n}{k} \bmod 2 \pmod{3}", "C(n, k) mod 2 (mod 3)"),
    (r"\mathbb{R}^n \overset{a}{=} f'(x) \stackrel{!}{=} \underset{x}{y}", "ℝⁿ =ᵃ f′(x) =^! yₓ"),
    (r"\text{if } x\|y\|_{\infty} \color{red}z \tag{3}", "if x‖y‖_∞ z (3)"),
    (r"\left. x \right| \{a\} \sin x \$5", "x | {a} sin x $5"),
    ("x}{y", "xy"),
])
def test_formulas_become_readable_text(latex, text):
    assert ex._formula_fallback_text(latex) == text


def test_formula_text_survives_noise_and_a_missing_symbol_table(monkeypatch):
    assert ex._formula_fallback_text("{" * 5000 + "x" + r"\alpha^2") == "xalpha2"
    monkeypatch.setattr(ex, "_latex_symbol_code", None)
    assert ex._formula_fallback_text(r"\alpha \prime \foo") == "α ′ foo"


@pytest.mark.parametrize(("latex", "rows"), [
    (r"\begin{pmatrix}x_1\\x_2\\\alpha\\[4pt](b+c)\end{pmatrix}", ["x_1", "x_2", r"\alpha", "(b+c)"]),
    (r"\begin{cases}y_1=a\\y_2=b\end{cases}", ["y_1=a", "y_2=b"]),
    (r"\begin{array}{l}a&=1\\\frac{a}{b}&=2\\\{c\}\end{array}", ["a&=1", r"\frac{a}{b}&=2", r"\{c\}"]),
    # The whole formula was escaped once more.
    (r"\\begin{array}{l}\\alpha\\\\b_1\\\\\\beta\\end{array}", [r"\alpha", "b_1", r"\beta"]),
])
def test_latex_rows_are_kept_and_doubled_commands_repaired(latex, rows):
    source = ex._normalize_latex_source(latex)
    assert ex._split_formula_rows(ex.ARRAY_ENV_RE.search(source)["body"]) == rows
    assert ex._normalize_latex_source(source) == source


def ink(image, box):
    return image.crop(box).getchannel("A").getbbox() is not None


def test_matrices_have_brackets_and_aligned_columns():
    def draw(latex):
        return Image.open(io.BytesIO(ex._formula_image(latex)))

    plain = draw(r"\begin{matrix}1&200\\300&4\end{matrix}")
    for name in ("pmatrix", "bmatrix", "Bmatrix", "vmatrix", "Vmatrix"):
        framed = draw(rf"\begin{{{name}}}1&200\\300&4\end{{{name}}}")
        assert framed.width > plain.width + 10
        middle = framed.height // 2
        assert ink(framed, (0, middle - 3, 14, middle + 3)) and ink(framed, (framed.width - 14, middle - 3, framed.width, middle + 3))
    # Columns: the gap between them is empty over the full height.
    alpha = plain.getchannel("A")
    empty = [x for x in range(plain.width) if alpha.crop((x, 0, x + 1, plain.height)).getbbox() is None]
    assert len([x for x in empty if x + 1 in empty]) > 15
    raised = draw(r"\begin{bmatrix}a\\b\end{bmatrix}^{-1}_{2}")
    assert ink(raised, (raised.width - 20, raised.height - 25, raised.width, raised.height))
    assert draw(r"x\left[\begin{array}{c}a\\b\end{array}\right)y+\begin{rcases}a\\b\end{rcases}")
    assert ex._formula_image(r"\begin{cases}\begin{pmatrix}a\end{pmatrix}\\b\end{cases}") is None


@pytest.mark.parametrize("latex", [
    r"\sum\limits_{i=1}^{n} x _ {i} ^ {2}", r"a\le b\ge c\ne d", r"x\not\in A\not=B", r"\lvert x\rvert+\lVert y\rVert",
    r"\Big(\stackrel{a}{=}\Big)\bmod 3 \pmod{4}", r"\textbf{x}\bm{y}\textcolor{red}{z}", r"\left(\frac{a}{b}", "\\text{a\u00a0b}",
])
def test_common_commands_are_drawn(latex):
    assert ex._formula_image(latex)


@pytest.mark.parametrize("latex", [
    r"\boxed{E=mc^2}", r"\vec{a}+\bar{x}", r"\overrightarrow{AB}\overline{CD}\underline{x}", r"\underbrace{x}_{n}",
    r"\begin{pmatrix}1&2\\3&4\end{pmatrix}^{T}", r"\widetilde{xy}\nonumber\label{eq:1}",
])
def test_editable_equations_cover_accents_and_matrix_scripts(latex):
    element = ex._formula_omml(latex)
    letters = set(re.findall(r"[a-zA-Z0-9]", re.sub(r"\\[a-z]+(?:\{(?:pmatrix|eq:1)\})?", "", latex)))
    assert element is not None and letters <= set("".join(element.itertext()))


def test_a_formula_that_nothing_can_convert_keeps_its_source(monkeypatch):
    for mode in ("image", "native"):
        monkeypatch.setenv("PANDOCR_DOCX_FORMULA_MODE", mode)
        document = docx(r"see $\foo{x}^2\tag{1}$ and $\boxed{y}$")
        assert body(document)[0].startswith(r"see \foo{x}^2 (1) and ")
        assert not document.inline_shapes and document._element.xpath("count(.//m:borderBox)") == 1


def test_lists_keep_their_numbers_and_levels():
    document = docx(
        "1. 甲\n2. 乙\n\n正文\n\n1. 丙\n\n5. 违约责任\n6. 其他\n\n正文\n\n7. 续\n\n"
        "- 父\n  - 子\n    1) 孙\n    2) 孙二\n- 父二\n\n2025. 12. 24\n\n24. 12. 2025\n\n01. 编号\n- [x] 完成\n- [ ] 待办"
    )
    assert numbers(document) == [
        (0, "1.", "甲"), (0, "2.", "乙"), (0, "1.", "丙"), (0, "5.", "违约责任"), (0, "6.", "其他"), (0, "7.", "续"),
        (0, "•", "父"), (1, "◦", "子"), (2, "1)", "孙"), (2, "2)", "孙二"), (0, "•", "父二"),
        (0, "•", "☑ 完成"), (0, "•", "☐ 待办"),
    ]
    assert [text for text in body(document) if text[:1].isdigit()] == ["2025. 12. 24", "24. 12. 2025", "01. 编号"]


def test_soft_line_breaks_join_and_hard_ones_stay():
    document = docx("中文第一行\n第二行 end\nnext\n\nhard  \nbreak\\\nagain\n\n- item\n  goes on")
    assert body(document) == ["中文第一行第二行 end next", "hard\nbreak\nagain", "item goes on"]


def test_plain_ocr_lines_stay_lines():
    text = "发票 No.1\n1. 甲 * 2\n- 12 -\n$5 | $6\n\n第二页"
    for task in ({"modelId": "pp-ocrv6"}, {"ocrResults": [{"parser": "pp-ocrv6"}]}):
        document = docx(text, **task)
        assert body(document) == text.split("\n")
        assert not numbers(document)
    assert body(docx("a\nb", ocrResults=[])) == ["a b"]


def test_inline_formats_and_links_are_real_word_formats():
    document = docx(
        "x<sup>2</sup> y<sub>i</sub> <del>old</del> <u>line</u> **粗 $x$ 体** `a*b*` [官网](https://example.com/x)<br>next"
    )
    paragraph = document.paragraphs[2]
    runs = {run.text: run for run in paragraph.runs}
    assert runs["2"].font.superscript and runs["i"].font.subscript and runs["old"].font.strike and runs["line"].underline
    assert runs["粗 "].bold and runs[" 体"].bold and runs["a*b*"].font.name == "Courier New"
    link, = paragraph.hyperlinks
    assert (link.text, link.address) == ("官网", "https://example.com/x")
    assert paragraph.text.endswith("官网\nnext")


def test_control_characters_neither_block_the_export_nor_eat_commands(monkeypatch):
    monkeypatch.setenv("PANDOCR_DOCX_FORMULA_MODE", "native")
    markdown = "a\x01b \ud800 $\x0crac{x}{2}\x08eta\times 3$\n\n| c\x02 | d |\n| --- | --- |\n| 1 | 2 |"
    document = docx(markdown, name="na\x03me.pdf", modelName="m\x04")
    assert document.paragraphs[0].text == "name" and body(document)[0].startswith("ab  ")
    assert document._element.xpath("count(.//m:f)") == 1 and "β×3" in "".join(document._element.itertext())
    assert sheet(markdown)["A1"].value == "c"
    assert len(docx("x", name="长" * 400).core_properties.title) == 255


@pytest.mark.parametrize(("html", "rows", "merges"), [
    ('<td rowspan="4">a</td><td>b</td></tr><tr><td>c</td>', [["a", "b"], ["", "c"]], [(0, 0, 1, 0)]),
    ('<td rowspan="0">a</td><td>b</td></tr><tr><td>c</td>', [["a", "b"], ["", "c"]], [(0, 0, 1, 0)]),
    ('<td>A</td><td rowspan="2">B</td></tr><tr><td colspan="2">C</td>', [["A", "B"], ["C", ""]], [(0, 1, 1, 1)]),
    ('<td>A</td><td rowspan="3">B</td></tr><tr><td colspan="3">C</td><td>D</td></tr><tr><td>E</td><td>F</td>',
     [["A", "B", ""], ["C", "", "D"], ["E", "", "F"]], [(0, 1, 2, 1)]),
    ('<td colspan="16385">title</td></tr><tr><td>a</td><td>b</td>', [["title", ""], ["a", "b"]], [(0, 0, 0, 1)]),
    ("<td>n<k</td><td>20</td>", [["n<k", "20"]], []),
    ("<td>a<td>b<tr><td>c<td>d", [["a", "b"], ["c", "d"]], []),
    ("a <td>b\n  c</td><td>中\n文</td>", [["b c", "中文"]], []),
    ("<!-- <td>no</td> --><td>x</td>", [["x"]], []),
    ("<td>o1</td><td><table><tr><td>i1</td><td>i2</td></tr><tr><td>i3</td></tr></table></td><td>o3</td>",
     [["o1", "i1 i2\ni3", "o3"]], []),
])
def test_html_tables_are_read_as_a_browser_does(html, rows, merges):
    table, = ex._prepare_html_table_markers(f"<table><tr>{html}</tr></table>")[1]
    assert ([[re.sub(r"\n+", "\n", ex.plain_markdown_text(cell)) for cell in row] for row in table.rows], table.merges) == (rows, merges)
    document = docx(f"<table><tr>{html}</tr></table>\n\nafter")
    assert len(document.tables[0].rows) == len(rows) and body(document)[-1] == "after"


def test_a_cut_off_table_keeps_its_rows_and_the_following_pages():
    markdown = "<table><tr><td>a</td><td>b</td></tr><tr><td>c</td><td>half\n\n---\n\nNext page\n\n<table><tr><td>x</td></tr></table>"
    document = docx(markdown)
    assert grid(document) == [["a", "b"], ["c", ""]] or grid(document) == [["a", "b"], ["c", "c"]]
    assert "Next page" in body(document) and grid(document, 1) == [["x"]]
    assert ex._prepare_html_table_markers("<table>text only")[1] == []


@pytest.mark.parametrize(("html", "header"), [
    ("<tr><td colspan=2>姓名</td><td>x</td></tr>" * 6, 1),
    ("<tr><td colspan=2>G</td><td rowspan=2>H</td></tr><tr><td>a</td><td>b</td></tr>" + "<tr><td>1</td><td>2</td><td>3</td></tr>" * 3, 2),
    ("<tr><td>姓名</td><td>x</td><td rowspan=4>照片</td></tr>" + "<tr><td>a</td><td>b</td></tr>" * 7, 1),
    ("<thead><tr><th>a</th></tr><tr><th>b</th></tr></thead><tbody><tr><td>1</td></tr></tbody>", 2),
    ("<tr><th>a</th></tr>" * 4, 1),
])
def test_only_headings_repeat_and_freeze(html, header):
    table = f"<table>{html}</table>"
    assert ex._prepare_html_table_markers(table)[1][0].header_rows == header
    assert sheet(table).freeze_panes == f"A{header + 1}"
    rows = docx(table).tables[0]._tbl.tr_lst
    assert [row.trPr is not None for row in rows] == [index < header for index in range(len(rows))]


def test_table_cells_keep_pictures_formats_and_spaces(monkeypatch):
    monkeypatch.setenv("PANDOCR_DOCX_FORMULA_MODE", "native")
    markdown = (
        '<table><tr><th>印章</th><th>值</th></tr><tr><td><img src="imgs/s.png" alt="seal"></td>'
        "<td>Accuracy $\\alpha$ (mean) 10<sup>6</sup></td></tr><tr><td><img src='gone.png'></td><td>&amp;lt;</td></tr></table>"
    )
    document = docx(markdown, images={"imgs/s.png": picture(600, 300)})
    table = document.tables[0]
    extent, = table._tbl.xpath(".//wp:extent")
    assert 0 < int(extent.get("cx")) < 3 * 914400 and int(extent.get("cx")) == 2 * int(extent.get("cy"))
    assert table.cell(1, 1).text == "Accuracy  (mean) 106" and table.cell(1, 1).paragraphs[0].runs[-1].font.superscript
    assert [table.cell(2, 0).text, table.cell(2, 1).text] == ["gone.png", "&lt;"]
    exported = sheet(markdown)
    assert [exported["A2"].value, exported["B2"].value, exported["A3"].value, exported["B3"].value] == [
        "seal", "Accuracy α (mean) 10⁶", "gone.png", "&lt;"]


def test_pictures_keep_their_size_and_fit_the_page():
    images = {"tall": picture(800, 2400), "icon": picture(40, 40, color="red"), "wide": picture(4000, 100, "JPEG"),
              "web": picture(144, 144, "WEBP")}
    document = docx("![Image](tall)\n\n![](icon) ![](icon)\n\n![图 1 说明](wide)\n\n见 <img src='web'/> 所示\n\n![]()", images=images)
    sizes = [(shape.width.inches, shape.height.inches) for shape in document.inline_shapes]
    assert sizes[0] == pytest.approx((8.2 / 3, 8.2), abs=0.01)
    assert sizes[1] == sizes[2] == pytest.approx((40 / 144, 40 / 144), abs=0.01)
    assert sizes[3][0] == 6.25 and sizes[4] == pytest.approx((1, 1), abs=0.01)
    assert body(document) == ["", " ", "", "图 1 说明", "见  所示", "![]()"]
    parts = {part.partname.ext: part.content_type for part in document.part.package.iter_parts() if "/media/" in part.partname}
    assert parts == {"png": "image/png", "jpg": "image/jpeg"}
    assert document._element.xpath(".//wp:docPr/@descr") == ["Image", "icon", "icon", "图 1 说明", "web"]
    assert len(set(document._element.xpath(".//wp:docPr/@id"))) == 5


def test_algorithm_sentences_do_not_swallow_what_follows():
    table = "<table><tr><td>cell</td></tr></table>"
    document = docx(f"Algorithm 1 gives the detailed steps of our method.\n\n{table}\n\nAlgorithm 2 Search\n\n1: a\n2: b\n## Next\n\n"
                    "Algorithm 3: Sort\nInput: x\n![](p)\n\nAlgorithm 4 is fast\n\n## 4. Experiments", images={"p": picture(9, 9)})
    texts = body(document)
    assert "__PANDOCR" not in document._element.xml and grid(document) == [["cell"]]
    assert "Algorithm 2 Search\n\n1: a\n2: b" in texts and "Algorithm 3: Sort\nInput: x" in texts
    assert [p.text for p in document.paragraphs if p.style.name == "Heading 2"] == ["Next", "4. Experiments"]
    assert len(document.inline_shapes) == 1


def test_inline_triple_backquotes_do_not_open_a_block():
    markdown = "```npm i``` 安装\n\n# 标题\n\n| a | b |\n| --- | --- |\n| 1 | 2 |"
    document = docx(markdown)
    assert body(document)[0] == "npm i 安装" and document.paragraphs[3].style.name == "Heading 1"
    assert sheet(markdown)["B2"].value == 2
    assert body(docx("```some lost words\ncode")) == ["some lost words\ncode"]
    assert body(docx("```python\ncode")) == ["code"]


def test_values_beyond_the_heading_are_kept():
    markdown = "| a | b |\n| --- | --- |\n| 1 | 2 | 3 | |\n| 4 |"
    assert ex.extract_markdown_tables(markdown) == [[["a", "b", ""], ["1", "2", "3"]]]


def test_tables_that_word_cannot_hold_become_text():
    wide = "<table><caption>Big</caption><tr>" + "".join(f"<td>c{n}</td>" for n in range(70)) + "</tr></table>"
    document = docx(f"{wide}\n\nafter")
    assert not document.tables and body(document)[0] == "Big" and "shown as text" in body(document)[1]
    assert "c0 | c1 | " in "\n".join(body(document)) and body(document)[-1] == "after"
    huge = "<table>" + '<tr><td rowspan="65534" colspan="1000">x</td></tr>' * 1100 + "</table>"
    assert "shown as text" in body(docx(huge))[0]
    with pytest.raises(ex.ExportError, match="HTML table 1: .*too large"):
        ex.build_xlsx({"markdown": huge})


def test_form_columns_ignore_titles_that_span_them():
    markdown = ('<table><tr><td colspan="2">' + "很长的标题" * 12 + "</td></tr><tr><td>a</td><td>一段比较长的说明文字内容</td></tr></table>")
    columns = [int(column.get(qn("w:w"))) for column in docx(markdown).tables[0]._tbl.tblGrid]
    assert sum(columns) == 9360 and columns[1] > 2 * columns[0]


@pytest.mark.parametrize("task", [
    {"markdown": "<table>" + "".join(
        f'<tr><td rowspan="2">{n}</td>' + "<td>v</td>" * 5 + "</tr><tr>" + "<td>w</td>" * 5 + "</tr>" for n in range(250)) + "</table>"},
    {"markdown": "\n\n".join(f"第 {n} 页\n\n![Image](p{n})\n\n$x_{{{n}}}$" for n in range(250)),
     "images": {f"p{n}": picture(30, 20 + n) for n in range(250)}},
])
def test_long_documents_export_in_linear_time(task, monkeypatch):
    monkeypatch.setenv("PANDOCR_DOCX_FORMULA_MODE", "native")
    started = time.perf_counter()
    Document(io.BytesIO(ex.build_docx(task)))
    assert time.perf_counter() - started < 12


INLINE_CASES = json.loads((Path(__file__).parent / "fixtures" / "inline_text.json").read_text(encoding="utf-8"))["cases"]


@pytest.mark.parametrize("case", INLINE_CASES, ids=lambda case: case["source"][:24])
def test_a_line_reads_the_same_as_in_the_preview(case):
    spans = ex._inline_spans(case["source"])
    assert " ".join("".join(span.text for span in spans).split()) == case["text"]
    for style in ("bold", "italic", "strike"):
        found = "".join(span.text for span in spans if style in span.styles)
        assert found == "".join(case.get(style, []))


def _csv_rows(content: bytes) -> list[list[str]]:
    assert content.startswith(b"\xef\xbb\xbf")
    return list(csv.reader(io.StringIO(content.decode("utf-8-sig"), newline="")))


def test_csv_reads_html_tables_and_defuses_formulas():
    markdown = (
        "<table><tr><th>项目</th><th>金额</th></tr><tr><td rowspan=2>合计</td><td>-12.5</td></tr><tr><td>=1+1</td></tr></table>"
    )
    assert _csv_rows(ex.build_csv({"markdown": markdown})) == [["项目", "金额"], ["合计", "-12.5"], ["", "'=1+1"]]
    values = ["-1,234", "-3%", "-", "--", "+1", "-2+3", "@x", "-1,cmd", 'says "hi"', r"a\|b", "**粗** <int>", "一<br>二"]
    table = "| v |  w |\n| --- | --- |\n" + "".join(f"| {value} | |\n" for value in values)
    assert [row[0] for row in _csv_rows(ex.build_csv({"markdown": table}))[1:]] == [
        "-1,234", "-3%", "-", "--", "'+1", "'-2+3", "'@x", "'-1,cmd", 'says "hi"', "a|b", "粗 <int>", "一\n二"]


def test_several_tables_become_one_archive_of_csv_files():
    table = "| A | B |\n| --- | --- |\n| 1 | 2 |\n"
    with zipfile.ZipFile(io.BytesIO(ex.build_csv({"markdown": f"{table}\n文字\n\n{table}"}))) as bundle:
        assert bundle.namelist() == ["table-1.csv", "table-2.csv"]
        assert _csv_rows(bundle.read("table-2.csv")) == [["A", "B"], ["1", "2"]]
    with pytest.raises(ex.ExportError):
        ex.build_csv({"markdown": "```\n" + table + "```"})
