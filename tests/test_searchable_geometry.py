"""Measure both extracted text and visible pixels of the exported PDF."""

import base64
import io
import time

import fitz
import pytest
from PIL import Image
from pypdf import PdfReader

from exporters import build_searchable_pdf, ExportError, _task_lines


def source_pdf(tmp_path, rotation=0, pages=1):
    path = tmp_path / "source.pdf"
    with fitz.open() as doc:
        for _ in range(pages):
            page = doc.new_page(width=420, height=340)
            page.draw_rect(fitz.Rect(60, 70, 300, 270), color=(0, 0, 1), width=2)
            page.insert_text((66, 82), "Existing text", fontsize=11)
            page.set_cropbox(fitz.Rect(20, 30, 400, 310))
            page.set_rotation(rotation)
        doc.set_toc([[1, "Section 1", 1]])
        doc.save(path)
    return path


def png(width=600, height=400):
    buf = io.BytesIO()
    with Image.new("RGB", (width, height), "white") as image:
        image.save(buf, format="PNG")
    return buf.getvalue()


def boxes(page, text):
    return [rect * page.rotation_matrix for rect in page.search_for(text)]


def page_text(task, page_count):
    return [[line.text for line in page] for page in _task_lines(task, page_count)]


def assert_at(page, text, expected):
    (found,) = boxes(page, text)
    w, h = page.rect.width, page.rect.height
    assert [found.x0 / w, found.y0 / h, found.x1 / w, found.y1 / h] == pytest.approx(expected, abs=0.012)


@pytest.mark.parametrize("known_size", [True, False])
@pytest.mark.parametrize("angle", [0, 90, 180, 270])
def test_pp_lines_of_a_turned_page_are_found_where_they_are_printed(angle, known_size):
    from exporters import _result_lines
    from ocr_text_layer import unrotated_box

    # The model read a page of 400 x 600 after turning it.
    width, height = (600, 400) if angle in (90, 270) else (400, 600)
    buffer = io.BytesIO()
    Image.new("RGB", (400, 600), "white").save(buffer, "PNG")
    printed = (0.1, 0.1, 0.6, 0.15)
    x0, y0, x1, y1 = unrotated_box(printed, (360 - angle) % 360)
    result = {
        "parser": "pp-ocrv6",
        "ocrLines": [{"text": "一行", "box": [x0 * width, y0 * height, x1 * width, y1 * height]}],
        "prunedResult": {"doc_preprocessor_res": {"model_settings": {}, "angle": angle}},
        **({"width": width, "height": height} if known_size
           else {"pageImage": base64.b64encode(buffer.getvalue()).decode()}),
    }
    [line] = _result_lines(result)
    assert line.box == pytest.approx(printed)


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_pp_coordinates_respect_crop_rotation_repeated_lines_and_visible_pixels(tmp_path, rotation):
    path = source_pdf(tmp_path, rotation)
    data = "data:image/png;base64," + base64.b64encode(png()).decode("ascii")
    task = {
        "ocrResults": [
            {
                "sourcePage": 1,
                "pageImage": data,
                "parser": "pp-ocrv6",
                "ocrLines": [
                    {"text": "REPEAT", "box": [120, 80, 300, 112]},
                    {"text": "REPEAT", "box": [120, 200, 300, 232]},
                    {
                        "text": "校对结果",
                        "originalText": "old",
                        "poly": [[60, 260], [240, 260], [240, 292], [60, 292]],
                    },
                ],
            }
        ]
    }
    output = build_searchable_pdf(task, path)
    with fitz.open(path) as before, fitz.open(stream=output, filetype="pdf") as after:
        page = after[0]
        assert before[0].get_pixmap().samples == page.get_pixmap().samples
        assert page.rotation == rotation and page.cropbox == before[0].cropbox
        assert len(boxes(page, "REPEAT")) == 2
        assert sorted(b.y0 / page.rect.height for b in boxes(page, "REPEAT")) == pytest.approx(
            [0.2, 0.5], abs=0.01
        )
        assert_at(page, "校对结果", [0.1, 0.65, 0.4, 0.73])
        assert "old" not in page.get_text()
        assert after.get_toc() == before.get_toc()


@pytest.mark.parametrize(
    ("parser", "coords", "dims"),
    [
        ("hpd-parsing", [100, 200, 600, 300], (2400, 3200)),
        ("ovisocr3", [100, 200, 600, 300], (1000, 1000)),
        ("navidc-ocr", [60, 80, 360, 120], (600, 400)),
        ("unlimited-ocr", [100, 200, 600, 300], (1000, 1000)),
    ],
)
def test_model_specific_coordinates_and_exclusion_of_synthetic_descriptions(tmp_path, parser, coords, dims):
    path = source_pdf(tmp_path)
    result = {
        "parser": parser,
        "width": dims[0],
        "height": dims[1],
        "parsing_res_list": [{"block_content": "한글 테스트", "block_bbox": coords}],
    }
    if parser == "ovisocr3":
        result["sourceTextBlocks"] = result.pop("parsing_res_list")
        result["parsing_res_list"] = [{"block_content": "Generated summary"}]
    output = build_searchable_pdf({"ocrResults": [result]}, path)
    with fitz.open(stream=output, filetype="pdf") as doc:
        assert_at(doc[0], "한글 테스트", [0.1, 0.2, 0.6, 0.3])
        assert "Generated" not in doc[0].get_text()
    assert "한글 테스트" in PdfReader(io.BytesIO(output)).pages[0].extract_text()


def test_native_text_is_not_added_twice_and_preserves_extra_text(tmp_path):
    path = source_pdf(tmp_path)
    task = {"ocrResults": [{"ocrLines": [{"text": "Existing text"}, {"text": "Additional OCR"}]}]}
    output = build_searchable_pdf(task, path)
    text = PdfReader(io.BytesIO(output)).pages[0].extract_text()
    assert text.count("Existing text") == 1 and "Additional OCR" in text


def test_manually_deleted_text_never_reappears_and_extra_separators_do_not_truncate(tmp_path):
    task = {
        "manualEditedAt": 1,
        "markdown": "Corrected\n\n---\n\nAfter thematic break",
        "ocrResults": [{"text": "stale"}],
    }
    assert page_text(task, 1) == [["Corrected", "After thematic break"]]
    task["markdown"] = ""
    with pytest.raises(ExportError, match="no OCR text"):
        build_searchable_pdf(task, source_pdf(tmp_path))


def test_fallback_without_usable_dimensions_keeps_unpositioned_text_and_images(tmp_path):
    path = tmp_path / "photo.png"
    path.write_bytes(png())
    data = {
        "parser": "pp-ocrv6",
        "pageImage": "invalid",
        "ocrLines": [
            {"text": "日本語", "box": [float("nan"), 2, 3, 4]},
            {"text": "Fallback text", "box": [9, 8, 7, 6]},
        ],
    }
    output = build_searchable_pdf({"ocrResults": [data]}, path)
    with fitz.open(stream=output, filetype="pdf") as doc:
        assert "日本語" in doc[0].get_text() and "Fallback text" in doc[0].get_text()
        assert doc[0].get_images()


def test_duplicate_representation_is_skipped_but_duplicate_real_rows_survive():
    lines = [{"text": "Total"}, {"text": "Total"}]
    layout = [{"block_content": "Total\nTotal\nContinuation"}]
    task = {"ocrResults": [{"ocrLines": lines, "parsing_res_list": layout}]}
    assert page_text(task, 1) == [["Total", "Total", "Continuation"]]


def test_out_of_range_page_does_not_get_silently_mapped_to_the_last_page(tmp_path):
    task = {"ocrResults": [{"sourcePage": 3, "text": "wrong page"}]}
    with pytest.raises(ExportError, match="page"):
        build_searchable_pdf(task, source_pdf(tmp_path, pages=2))


def test_positioned_batch_shares_fonts_and_has_a_fallback_for_mixed_scripts(tmp_path):
    path = source_pdf(tmp_path, pages=2)
    task = {
        "ocrResults": [
            {
                "sourcePage": 1,
                "width": 400,
                "height": 600,
                "ocrLines": [
                    {"text": f"Line {i} 测试", "box": [30, 20 + i * 20, 300, 37 + i * 20]} for i in range(24)
                ],
            },
            {
                "sourcePage": 2,
                "width": 400,
                "height": 600,
                "ocrLines": [
                    {"text": "Tiếng Việt ᴬ", "box": [20, 30, 190, 60]},
                    {"text": "한국어 中文", "box": [20, 90, 240, 120]},
                ],
            },
        ]
    }
    output = build_searchable_pdf(task, path)
    with fitz.open(stream=output, filetype="pdf") as doc:
        assert doc[0].get_text().count("测试") == 24
        assert len(doc[0].get_fonts()) <= 3
        assert "Tiếng Việt ᴬ" in doc[1].get_text()
        assert "한국어 中文" in doc[1].get_text()
    assert "Tiếng Việt ᴬ" in PdfReader(io.BytesIO(output)).pages[1].extract_text()


def test_page_dimensions_and_box_validation_for_nested_paddle_layout():
    from ocr_text_layer import coordinate_size, relative_box

    assert coordinate_size({"width": 0, "height": 200, "prunedResult": {"width": 100, "height": 50}}) == (
        100,
        50,
    )
    for box in [[1, 2], [None, 1, 2, 3], [0, 0, float("inf"), 1], [1, 1, 1, 2]]:
        assert relative_box(box, (100, 50)) is None
    assert relative_box([[0, 0], [200, 0], [200, 80], [0, 80]], (100, 50)) == (0, 0, 1, 1)


def test_vl18_titles_and_html_rows_are_searchable_without_markup(tmp_path):
    task = {
        "ocrResults": [
            {
                "prunedResult": {
                    "width": 400,
                    "height": 320,
                    "parsing_res_list": [
                        {
                            "block_label": "paragraph_title",
                            "block_content": "## INVOICE",
                            "block_bbox": [22, 50, 160, 90],
                        },
                        {
                            "block_label": "table",
                            "block_bbox": [50, 120, 350, 220],
                            "block_content": "<table border=1><tr><th>Item</th><th>Qty</th><th>Amount</th></tr>"
                            "<tr><td>Note&amp;book</td><td>2</td><td>20.00</td></tr>"
                            "<tr><td>Pen</td><td>3</td><td>15.00</td></tr></table>",
                        },
                        {"block_label": "image", "block_content": '<div><img src="imgs/figure.jpg" /></div>'},
                    ],
                }
            }
        ]
    }
    expected = ["INVOICE", "Item Qty Amount", "Note&book 2 20.00", "Pen 3 15.00"]
    assert page_text(task, 1) == [expected]
    with fitz.open(stream=build_searchable_pdf(task, source_pdf(tmp_path)), filetype="pdf") as doc:
        text = doc[0].get_text()
        for line in expected:
            assert line in text
        assert "##" not in text and "imgs/" not in text
        assert doc[0].search_for("Pen")[0].y0 > doc[0].search_for("Note&book")[0].y0


def test_raw_ocr_and_source_code_are_not_markdown_but_user_tables_are():
    literal = "## C# **literal** <b>test</b>"
    assert page_text({"ocrResults": [{"ocrLines": [{"text": literal}]}]}, 1) == [[literal]]
    task = {
        "manualEditedAt": 1,
        "markdown": (
            "# Summary\n| Name | Price |\n| :--- | ---: |\n| A\\|B | $12 |\n"
            "```python\n# keep <b>code</b>\n```\n\n##no-heading\n"
            "![decoration](images/x.png)\n[Spec](https://example.invalid/spec)"
        ),
    }
    assert page_text(task, 1) == [
        ["Summary", "Name Price", "A|B $12", "# keep <b>code</b>", "##no-heading", "Spec"]
    ]


def edited_task(markdown, *pages):
    """A task whose pages hold one block per line, stacked from top to bottom."""
    return {
        "manualEditedAt": 1,
        "markdown": markdown,
        "ocrResults": [{
            "sourcePage": number, "width": 100, "height": 100, "markdown": {"text": "\n\n".join(lines)},
            "parsing_res_list": [
                {"block_content": line, "block_bbox": [10, 10 * index, 90, 10 * index + 8]}
                for index, line in enumerate(lines)
            ],
        } for number, lines in enumerate(pages, start=1)],
    }


def test_edited_multipage_text_stays_on_its_page_and_position(tmp_path):
    task = edited_task("Alpha\n\nBravo fixed\n\nCharlie\n\nAdded\n\nDelta\n\nFoxtrot",
                       ["Alpha", "Brovo"], ["Charlie", "Delta"], ["Echo", "Foxtrot"])
    pages = _task_lines(task, 3)
    assert [[line.text for line in page] for page in pages] == [
        ["Alpha", "Bravo fixed"], ["Charlie", "Added", "Delta"], ["Foxtrot"]
    ]
    assert pages[0][1].box == (0.1, 0.1, 0.9, 0.18)
    assert pages[1][1].box is None
    assert pages[2][0].box == (0.1, 0.1, 0.9, 0.18)
    with fitz.open(stream=build_searchable_pdf(task, source_pdf(tmp_path, pages=3)), filetype="pdf") as doc:
        assert [bool(page.search_for("Foxtrot")) for page in doc] == [False, False, True]
        assert not any(page.search_for("Echo") for page in doc)


def test_edited_paragraph_covers_the_ocr_lines_it_joins():
    task = edited_task("First half second half\n\nTail", ["unused"], ["Tail"])
    page = task["ocrResults"][0]
    page["markdown"]["text"] = "First half second half"
    page["parsing_res_list"] = []
    page["ocrLines"] = [{"text": "First half", "box": [10, 10, 90, 20]}, {"text": "second half", "box": [10, 30, 60, 40]}]
    first, second = _task_lines(task, 2)
    assert [(line.text, line.box) for line in first] == [
        ("First half", (0.1, 0.1, 0.9, 0.2)), ("second half", (0.1, 0.3, 0.6, 0.4))
    ]
    assert [line.text for line in second] == ["Tail"]
    task["markdown"] = "First half, second part\n\nTail"
    first, second = _task_lines(task, 2)
    assert [(line.text, line.box) for line in first] == [("First half, second part", (0.1, 0.1, 0.9, 0.4))]


def test_edited_text_survives_reordering_repeats_and_unusable_pages():
    task = edited_task("Repeat\n\nRepeat\n\nUnlisted\n\nTop", ["Top", "Repeat"], ["Repeat"])
    task["ocrResults"][0]["markdown"]["text"] = "Repeat\n\nTop"
    task["ocrResults"].append("damaged")
    lines = [line for page in _task_lines(task, 2) for line in page]
    assert sorted(line.text for line in lines) == ["Repeat", "Repeat", "Top", "Unlisted"]
    with pytest.raises(ExportError, match="outside the 1-page"):
        _task_lines(task, 1)


def test_editing_a_long_document_is_fast():
    pages = [[f"Page {page} line {line}" if line % 5 else "Common row" for line in range(60)] for page in range(200)]
    edited = [line + ("!" if index % 3 == 0 else "") for index, line in enumerate(line for page in pages for line in page)]
    started = time.perf_counter()
    result = _task_lines(edited_task("\n\n".join(edited), *pages), 200)
    assert time.perf_counter() - started < 20
    assert [len(page) for page in result] == [60] * 200
