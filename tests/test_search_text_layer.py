"""Search highlights must land on the printed words, whatever the model returned."""

import io

import fitz
import pytest
from pypdf import PdfReader

import ocr_text_layer as layer
from exporters import build_searchable_pdf

ENGLISH = (
    "The harbour city of Hamburg grew quickly after the canal opened and merchants "
    "from Lisbon settled along the northern quay where warehouses, workshops and a "
    "small observatory were built during the following decade of steady expansion."
)
CHINESE = "汉堡港口在运河开通之后迅速发展，来自里斯本的商人定居在北岸码头，仓库、作坊和一座小型天文台在随后稳定扩张的十年间陆续建成，城市人口也随之增加了一倍以上。"


def printed(tmp_path, blocks, *, scan=True, rotate=0, size=(420, 600)):
    """Typeset blocks, then keep either the real text or only a picture of it."""
    with fitz.open() as doc:
        page = doc.new_page(width=size[0], height=size[1])
        for text, rect, options in blocks:
            assert page.insert_textbox(fitz.Rect(rect), text, **options) >= 0
        truth = {}
        for word in page.get_text("words"):
            truth.setdefault(word[4], fitz.Rect(word[:4]))
        path = tmp_path / "source.pdf"
        if not scan:
            doc.save(path)
            return path, truth, page.get_text("blocks")
        picture = page.get_pixmap(dpi=150)
        boxes = page.get_text("blocks")
    with fitz.open() as doc:
        page = doc.new_page(width=size[0], height=size[1])
        page.insert_image(page.rect, stream=picture.tobytes("png"))
        page.set_rotation(rotate)
        doc.save(path)
    return path, truth, boxes


def region(block, size=(420, 600)):
    return {"block_content": " ".join(block[4].split("\n")).strip(), "block_bbox": list(block[:4])}


def result(blocks, size=(420, 600), **extra):
    return {"width": size[0], "height": size[1], "parsing_res_list": blocks, **extra}


def exported(path, *results):
    return fitz.open(stream=build_searchable_pdf({"ocrResults": list(results)}, path))


def found(page, text):
    return [rect * page.rotation_matrix for rect in page.search_for(text)]


def test_words_of_a_wrapped_paragraph_are_highlighted_on_their_own_line(tmp_path):
    path, truth, blocks = printed(tmp_path, [
        (ENGLISH, (40, 60, 380, 160), {"fontsize": 12}),
    ])
    with exported(path, result([region(blocks[0])])) as doc:
        for word in ("Hamburg", "merchants", "northern", "observatory", "expansion."):
            (box,) = found(doc[0], word)
            center = (truth[word].tl + truth[word].br) / 2
            assert box.y0 <= center.y <= box.y1
            assert abs((box.x0 + box.x1) / 2 - center.x) < 25
            assert box.height < 20


def test_chinese_paragraphs_follow_the_printed_lines(tmp_path):
    path, _, blocks = printed(tmp_path, [
        (CHINESE, (40, 60, 380, 160), {"fontsize": 14, "fontname": "china-s"}),
    ])
    lines = [line for line in blocks[0][4].split("\n") if line.strip()]
    assert len(lines) > 2
    content = {**region(blocks[0]), "block_content": "".join(lines)}
    with exported(path, result([content])) as doc:
        assert len(doc[0].get_text().split()) == len(lines)
        top, bottom = blocks[0][1], blocks[0][3]
        height = (bottom - top) / len(lines)
        for index, line in enumerate(lines):
            # The middle of each line survives any difference at its ends.
            if len(line) < 10:
                continue
            middle = len(line) // 2
            (box,) = found(doc[0], line[middle - 2 : middle + 2])
            assert abs((box.y0 + box.y1) / 2 - (top + (index + 0.5) * height)) < height / 2


def test_text_the_pdf_already_contains_is_not_added_again(tmp_path):
    path, _, blocks = printed(tmp_path, [
        (ENGLISH, (40, 60, 380, 160), {"fontsize": 12}),
    ], scan=False)
    paragraph = region(blocks[0])
    stamp = {"block_content": "RECEIVED 2026", "block_bbox": [200, 400, 340, 430]}
    with exported(path, result([paragraph, stamp])) as doc:
        text = doc[0].get_text()
        assert text.count("Hamburg") == 1 and text.count("RECEIVED 2026") == 1
    # Without positions the wording itself tells what is already there.
    with exported(path, {"text": f"{paragraph['block_content']}\nHandwritten note"}) as doc:
        text = doc[0].get_text()
        assert text.count("observatory") == 1 and "Handwritten note" in text


@pytest.mark.parametrize("text", [
    "赵㙍与䶮先生", "𠮷野家", "مرحبا بالعالم", "שלום עולם", "☑ 同意 ☐ 不同意 ✔", "한국어 中文", "Tiếng Việt ᴬ", "e\u0301te\u0301",
])
def test_every_script_is_searchable_in_reading_order(tmp_path, text):
    path, _, _ = printed(tmp_path, [])
    line = {"text": text, "box": [40, 60, 300, 90]}
    with exported(path, {"width": 420, "height": 600, "ocrLines": [line]}) as doc:
        (raw,) = [
            "".join(char["c"] for span in line["spans"] for char in span["chars"])
            for block in doc[0].get_text("rawdict")["blocks"] for line in block.get("lines", [])
        ]
        assert "\x00" not in raw and "\ufffd" not in raw
        assert sorted(raw) == sorted(text)
        box = fitz.Rect(doc[0].get_text("words")[0][:4])
        for word in doc[0].get_text("words"):
            box |= fitz.Rect(word[:4])
        assert box.width == pytest.approx(260, abs=8)


def test_vertical_columns_are_read_from_top_to_bottom_and_right_to_left(tmp_path):
    path, _, _ = printed(tmp_path, [])
    column = {"text": "竖排文字示例", "box": [300, 60, 325, 210]}
    with exported(path, {"width": 420, "height": 600, "ocrLines": [column]}) as doc:
        (line,) = [line for block in doc[0].get_text("dict")["blocks"] for line in block.get("lines", [])]
        assert line["dir"] == pytest.approx((0, 1), abs=0.01)
        assert fitz.Rect(line["bbox"]).height == pytest.approx(150, abs=8)
    pair = {"block_content": "第一列文字内容 第二列文字内容", "block_bbox": [280, 60, 330, 260]}
    with exported(path, result([pair])) as doc:
        (first,), (second,) = found(doc[0], "第一列"), found(doc[0], "第二列")
        assert first.x0 > second.x0


def test_slanted_lines_follow_their_detected_corners(tmp_path):
    path, _, _ = printed(tmp_path, [])
    line = {"text": "Slanted caption", "box": [50, 100, 350, 180],
            "poly": [[52, 100], [350, 152], [346, 180], [50, 128]]}
    with exported(path, {"width": 420, "height": 600, "ocrLines": [line]}) as doc:
        (shown,) = [line for block in doc[0].get_text("dict")["blocks"] for line in block.get("lines", [])]
        assert shown["dir"][1] / shown["dir"][0] == pytest.approx(52 / 298, abs=0.01)


@pytest.mark.parametrize(("angle", "expected"), [
    (90, (0.8, 0.1, 0.9, 0.6)), (180, (0.4, 0.8, 0.9, 0.9)), (270, (0.1, 0.4, 0.2, 0.9)),
])
def test_positions_are_turned_back_when_the_service_turned_the_page(tmp_path, angle, expected):
    path, _, _ = printed(tmp_path, [], size=(400, 400))
    line = {"text": "TURNED PAGE", "box": [40, 40, 240, 80]}
    page = {"width": 400, "height": 400, "ocrLines": [line],
            "prunedResult": {"doc_preprocessor_res": {"angle": angle, "model_settings": {}}}}
    with exported(path, page) as doc:
        (box,) = found(doc[0], "TURNED PAGE")
        assert [v / 400 for v in box] == pytest.approx(expected, abs=0.02)


def test_positions_on_a_flattened_page_are_not_used(tmp_path):
    path, _, _ = printed(tmp_path, [])
    page = {"width": 420, "height": 600, "ocrLines": [{"text": "Curved page", "box": [40, 400, 240, 440]}],
            "prunedResult": {"doc_preprocessor_res": {"angle": 0, "model_settings": {"use_doc_unwarping": True}}}}
    with exported(path, page) as doc:
        (box,) = found(doc[0], "Curved page")
        assert box.y0 < 40


def test_linked_and_protected_documents_can_be_exported(tmp_path):
    path = tmp_path / "linked.pdf"
    with fitz.open() as doc:
        for number in range(400):
            doc.new_page()
        for number in range(399):
            doc[number].insert_link({"kind": fitz.LINK_GOTO, "from": fitz.Rect(1, 1, 60, 30), "page": number + 1})
        doc.save(path, encryption=fitz.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="")
    with exported(path, {"sourcePage": 400, "text": "Last page"}) as doc:
        assert len(doc) == 400 and "Last page" in doc[399].get_text() and not doc[0].get_text().strip()
        assert doc[7].get_links()[0]["page"] == 8


def test_a_crop_box_larger_than_the_page_does_not_shift_the_text(tmp_path):
    path = tmp_path / "crop.pdf"
    with fitz.open() as doc:
        page = doc.new_page(width=400, height=400)
        doc.xref_set_key(page.xref, "CropBox", "[-100 -50 300 380]")
        doc.save(path)
    with exported(path, {"width": 300, "height": 380, "ocrLines": [{"text": "EDGE", "box": [30, 38, 150, 76]}]}) as doc:
        words = doc[0].get_text("words")
        pixels = doc[0].get_pixmap()
        assert (pixels.width, pixels.height) == (300, 380)
        assert words[0][:4] == pytest.approx((30, 38, 150, 76), abs=4)


def test_long_exports_stay_small_and_share_one_font(tmp_path):
    path = tmp_path / "pages.pdf"
    with fitz.open() as doc:
        for _ in range(60):
            doc.new_page()
        doc.save(path)
    before = path.stat().st_size
    pages = [{"sourcePage": n + 1, "width": 595, "height": 842,
              "ocrLines": [{"text": f"第 {n} 页第 {i} 行 content", "box": [40, 20 + 20 * i, 400, 36 + 20 * i]}
                           for i in range(40)]} for n in range(60)]
    output = build_searchable_pdf({"ocrResults": pages}, path)
    assert len(output) - before < 200_000
    with fitz.open(stream=io.BytesIO(output)) as doc:
        assert len({font[0] for page in doc for font in page.get_fonts()}) == 1


@pytest.mark.parametrize("angle, first", [(0, (0, 0, 1, .5)), (90, (.5, 0, 1, 1)), (180, (0, .5, 1, 1)), (270, (0, 0, .5, 1))])
def test_a_region_is_cut_in_reading_direction(angle, first):
    lines = layer.split_block(["one", "two"], (0, 0, 1, 1), angle)
    assert lines[0].box == first and lines[1].box != first
    assert {line.region for line in lines} == {(0, 0, 1, 1)}
    assert [line.box for line in layer.split_block(["one"], None)] == [None]


@pytest.mark.parametrize("poly, size", [
    ([[0, 0]] * 4, None), ([[0, 0]] * 3, (10, 10)), ([[0, "x"]] * 4, (10, 10)), ([[0, 0]] * 4, (0, 10)),
    ([[0, 0], [900, 5], [900, 9], [0, 9]], (10, 10)), ([[0, 0], [9, 0], [9, 5], [0, 5]], (10, 10)),
])
def test_unusable_and_straight_corners_are_left_out(poly, size):
    assert layer.relative_quad(poly, size) is None


def test_empty_and_tiny_regions_do_not_stop_an_export(tmp_path):
    """Boxes without print, without an area, or with only control characters."""
    path, _, _ = printed(tmp_path, [("Visible words", (40, 40, 300, 80), {"fontsize": 14})])
    blocks = [
        {"block_content": "nothing is printed here " * 8, "block_bbox": [40, 300, 380, 400]},
        {"block_content": "a narrow region " * 6, "block_bbox": [40, 500, 41, 501]},
        {"block_content": "\x00\x07", "block_bbox": [40, 520, 200, 540]},
        {"block_content": "\u0301", "block_bbox": [40, 540, 200, 560]},
    ]
    with exported(path, result(blocks)) as doc:
        text = doc[0].get_text()
    assert "nothing is printed here" in " ".join(text.split()) and "\x07" not in text


def test_a_crop_box_outside_the_page_is_ignored(tmp_path):
    path, _, blocks = printed(tmp_path, [("Visible words", (40, 40, 300, 80), {"fontsize": 14})])
    with fitz.open(path) as doc:
        doc.xref_set_key(doc[0].xref, "CropBox", "[5000 5000 6000 6000]")
        other = tmp_path / "crop.pdf"
        doc.save(other)
    # MuPDF shows an empty page here, unlike viewers.
    data = build_searchable_pdf({"ocrResults": [result([region(blocks[0])])]}, other)
    assert "Visible words" in PdfReader(io.BytesIO(data)).pages[0].extract_text()
