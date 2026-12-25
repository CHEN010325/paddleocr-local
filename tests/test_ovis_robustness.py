"""Ovis keeps every page when the model, the layout or one page pair is unusual."""

import json

import fitz
import pytest
from fastapi import HTTPException
from PIL import Image

import ovisocr3_reference as reference
from ovisocr3_crosspage import enhance_document
from ovisocr3_pdf import enrich_ovis_pdf_result, needs_source_recovery, recover_pdf_figures
from ovisocr3_pdf_order import project_native_pdf_pages
from ovisocr3_tasks import decode_result, normalize_bbox


def pdf(draw, width=600, height=800):
    with fitz.open() as doc:
        draw(doc.new_page(width=width, height=height))
        return doc.tobytes()


def page_result(text, blocks=()):
    return {"markdown": text, "images": {}, "ocrResults": [
        {"pageIndex": 0, "markdown": {"text": text, "images": {}}, "parsing_res_list": list(blocks)}]}


@pytest.mark.parametrize("box, expected", [
    ([0, 0, 1000, 1000], [0, 0, 999, 999]),
    ([10, 20, 5, 40], [5, 20, 10, 40]),
    ([10, 20, 10, 40], [10, 20, 11, 40]),
])
def test_slightly_wrong_boxes_are_repaired(box, expected):
    assert normalize_bbox(box) == expected
    raw = json.dumps([{"bbox": box, "category": "text", "content": "Body"}])
    assert decode_result("document_structured", raw)[0]["bbox"] == expected


def test_one_failing_page_pair_does_not_stop_the_others():
    table = "<table><tr><td>%d</td></tr></table>"
    calls = []

    def infer(images, prompt):
        calls.append(len(images))
        if len(calls) == 1:
            return "not JSON"
        return json.dumps([{"source_pages": [1, 2], "html": table % 5}])

    class Renderer:
        def render(self, source, owner, paths, folder, name):
            return reference.RenderResult(paths[owner - 1], source, {}, {})

    images = [Image.new("RGB", (60, 60)) for _ in range(3)]
    result = enhance_document(images, [table % n for n in (1, 2, 3)], "document_markdown", infer, Renderer())
    assert result["status"] == "complete" and len(calls) == 2
    assert len(result["failedPairs"]) == 1 and len(result["crossPageTables"]) == 1
    assert len(result["pages"]) == 3
    joined = "".join(result["pages"])
    assert sum(joined.count(table % n) for n in (1, 2, 3, 5)) == 2 and table % 5 in joined


def test_blank_pages_stay_blank():
    result = enhance_document([Image.new("RGB", (60, 60))] * 2, ["", "text"], "document_markdown", None, object())
    assert result["pages"] == ["", "text"] and result["status"] == "complete"


def test_closed_connection_ends_the_reconstruction():
    table = "<table><tr><td>1</td></tr></table>"
    with pytest.raises(HTTPException) as error:
        enhance_document([Image.new("RGB", (60, 60))] * 2, [table] * 2, "document_markdown",
                         lambda *_: pytest.fail("no inference expected"), object(), cancelled=lambda: True)
    assert error.value.status_code == 499


def test_hidden_text_of_a_pdf_is_not_revealed():
    def draw(page):
        page.insert_text((50, 60), "The first visible paragraph has enough text for the projection of this page.")
        page.insert_text((50, 100), "Account holder Confidential Person signed this second visible paragraph.")
        page.draw_rect(fitz.Rect(134, 88, 238, 104), fill=(0, 0, 0))
        page.insert_text((50, 160), "WHITE ON WHITE SECRET", color=(1, 1, 1))
        page.insert_text((50, 200), "INVISIBLE SECRET", render_mode=3)

    result = page_result("Model text")
    project_native_pdf_pages(result, pdf(draw), [])
    text = json.dumps([result["markdown"], result["ocrResults"][0].get("sourceOrderBlocks")])
    assert "SECRET" not in text and "Confidential" not in text


def test_three_columns_keep_the_order_of_the_model():
    def draw(page):
        for column in range(3):
            for row in range(6):
                page.insert_text((30 + column * 190, 60 + row * 90), f"Column {column} row {row} has text", fontsize=9)

    blocks = [{"block_label": "text", "block_bbox": [40 + c * 310, 60 + r * 110, 300 + c * 310, 90 + r * 110],
               "block_content": f"Column {c} row {r} has text"} for c in range(3) for r in range(6)]
    text = "\n\n".join(b["block_content"] for b in blocks)
    result = page_result(text, blocks)
    project_native_pdf_pages(result, pdf(draw), [])
    assert result["markdown"] == text
    assert result["ocrResults"][0]["sourceOrderDiagnostic"]["reason"] == "unsupported-column-layout"


def test_document_is_not_rebuilt_when_a_page_has_no_text_of_its_own():
    result = page_result("Whole document")
    result["ocrResults"].append({"pageIndex": 1})
    project_native_pdf_pages(result, pdf(lambda page: page.insert_text((50, 60), "Native text " * 8)), [])
    assert result["markdown"] == "Whole document"


def figure(page, top, caption):
    page.draw_rect(fitz.Rect(100, top, 380, top + 150), color=(0, 0, 0), fill=(.6, .7, .9))
    for x in range(120, 350, 30):
        page.draw_line((x, top + 20), (x + 20, top + 130))
    page.insert_text((150, top + 175), caption, fontsize=10)


def test_chapter_figure_numbers_stay_apart():
    def draw(page):
        figure(page, 60, "Figure 3.1. First diagram of the chapter.")
        figure(page, 400, "Figure 3.2. Second diagram of the chapter.")

    figures = recover_pdf_figures(pdf(draw))
    assert len(figures) == 2 and len({item["key"] for item in figures}) == 2
    assert {item["key"].rsplit("_", 1)[-1] for item in figures} == {"3.1.png", "3.2.png"}


def test_recovered_results_are_not_processed_again():
    result = page_result("Text")
    assert needs_source_recovery(result)
    enrich_ovis_pdf_result(result, pdf(lambda page: page.insert_text((50, 60), "Text")))
    assert not needs_source_recovery(result)
    assert not needs_source_recovery({**page_result("Text"), "manualEditedAt": "2026-12-24"})


def test_page_renderer_ignores_active_content():
    from bs4 import BeautifulSoup

    cleaned = BeautifulSoup('<p>a<![CDATA[<script>alert(1)</script>]]><!-- x --><script>b</script></p>', "html.parser")
    reference.sanitize(cleaned)
    assert "script" not in str(cleaned).lower() and "CDATA" not in str(cleaned)
