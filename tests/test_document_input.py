"""Pages cut from a document, and unusual pictures, must look as they do to the user."""

import io

import fitz
import numpy as np
import pytest
from fastapi import HTTPException
from PIL import Image, ImageDraw

import ocr_pages


def dark(pdf, page=0):
    with fitz.open(stream=pdf) as doc:
        return sum(value < 128 for value in doc[page].get_pixmap(colorspace=fitz.csGRAY, alpha=False).samples)


def saved(doc, **options):
    with doc:
        return doc.tobytes(**options)


def linked_pdf(count, target):
    doc = fitz.open()
    for number in range(count):
        doc.new_page().insert_text((50, 50), f"page {number + 1}")
    for number in range(count):
        if (to := target(number)) < count:
            link = {"kind": fitz.LINK_GOTO, "from": fitz.Rect(10, 10, 60, 30), "page": to}
            doc[number].insert_link(link)
    return doc


@pytest.mark.parametrize("target", [lambda n: n + 1, lambda n: 0], ids=["next page", "back to contents"])
def test_a_page_linked_to_every_other_page_is_cut_out_alone(tmp_path, target):
    path = tmp_path / "linked.pdf"
    linked_pdf(400, target).save(path)
    part = ocr_pages.pdf_slice(path, 200, 201)
    with fitz.open(stream=part) as doc:
        assert len(doc) == 1 and doc[0].get_text().strip() == "page 201"
    assert len(part) < 5000


def form_and_layers():
    doc = fitz.open()
    for _ in range(3):
        doc.new_page()
    field = fitz.Widget()
    field.field_type, field.field_name = fitz.PDF_WIDGET_TYPE_TEXT, "name"
    field.field_value, field.rect = "FILLED 123", fitz.Rect(50, 50, 300, 80)
    doc[1].add_widget(field)
    hidden = doc.add_ocg("draft", on=False)
    doc[1].insert_text((50, 200), "HIDDEN LAYER", fontsize=40, oc=hidden)
    return doc


@pytest.mark.parametrize("encryption", [None, fitz.PDF_ENCRYPT_AES_128, fitz.PDF_ENCRYPT_AES_256])
def test_form_entries_hidden_layers_and_owner_passwords_survive_cutting(encryption):
    options = {} if encryption is None else {"encryption": encryption, "owner_pw": "owner", "user_pw": ""}
    source = saved(form_and_layers(), **options)
    part = ocr_pages.pdf_slice(source, 1, 2)
    assert dark(part) == dark(source, 1) > 0
    with fitz.open(stream=part) as doc:
        # Drawn into the page, so renderers without form support show it too.
        assert not doc.is_encrypted and not list(doc[0].widgets())
        assert "FILLED 123" in doc[0].get_text()


def test_a_document_that_needs_a_password_is_a_client_error():
    source = saved(form_and_layers(), encryption=fitz.PDF_ENCRYPT_AES_256, owner_pw="o", user_pw="u")
    with pytest.raises(HTTPException) as error:
        ocr_pages.pdf_slice(source, 0, 1)
    assert error.value.status_code == 400


def picture(mode="RGB", size=(300, 200)):
    image = Image.new("L", size, 255)
    ImageDraw.Draw(image).rectangle((20, 20, 120, 60), fill=0)
    return image.convert(mode)


def encoded(image, format="PNG", **options):
    buffer = io.BytesIO()
    image.save(buffer, format=format, **options)
    return buffer.getvalue()


def opened(data):
    return Image.open(io.BytesIO(data)).convert("RGB")


def test_ordinary_files_are_passed_on_unchanged():
    for data in (encoded(picture()), encoded(picture(), "JPEG"), encoded(picture("L")), encoded(picture("1"), "TIFF")):
        assert ocr_pages.normalize_input(data, None) == (data, 1)
    pdf = saved(form_and_layers())
    assert ocr_pages.normalize_input(pdf, None) == (pdf, 0)
    assert ocr_pages.normalize_input(b"\xef\xbb\xbf\r\n" + pdf, None) == (pdf, 0)
    assert ocr_pages.normalize_input(b"not an image", None) == (b"not an image", 1)


def test_transparent_and_sixteen_bit_pictures_reach_the_model_as_the_user_sees_them():
    transparent = Image.new("RGBA", (300, 200), (0, 0, 0, 0))
    ImageDraw.Draw(transparent).rectangle((20, 20, 120, 60), fill=(0, 0, 0, 255))
    palette = transparent.convert("P")
    palette.info["transparency"] = palette.getpixel((200, 100))
    samples = np.full((200, 300), 4000, np.uint16)
    samples[20:60, 20:120] = 100
    scan = Image.fromarray(samples)
    for data in (encoded(transparent), encoded(palette, "GIF"), encoded(scan, "TIFF")):
        page = opened(ocr_pages.normalize_input(data, 1)[0])
        assert min(page.getpixel((200, 100))) > 240
        assert max(page.getpixel((50, 40))) < 20


def test_every_page_of_a_scanned_tiff_becomes_a_pdf_page():
    pages = [picture("1", (300 + 10 * n, 200)) for n in range(3)]
    data = encoded(pages[0], "TIFF", save_all=True, append_images=pages[1:])
    content, file_type = ocr_pages.normalize_input(data, None)
    assert file_type == 0
    with fitz.open(stream=content) as doc:
        assert len(doc) == 3
        assert [page.get_images()[0][2] for page in doc] == [300, 310, 320]


def test_photos_become_pdf_pages_without_recompression_and_stay_upright():
    upright = Image.effect_noise((800, 1200), 80).convert("RGB")
    upright.paste("red", (0, 0, 800, 400))
    exif = Image.Exif()
    exif[0x0112] = 6
    photo = encoded(upright.transpose(Image.Transpose.ROTATE_90), "JPEG", quality=90, exif=exif)
    pdf = ocr_pages.image_to_pdf(photo)
    assert len(pdf) < len(photo) + 4000
    with fitz.open(stream=pdf) as doc:
        assert doc[0].rect.height > doc[0].rect.width
        shown = doc[0].get_pixmap()
        assert shown.pixel(shown.width // 2, shown.height // 10)[0] > 200
        assert shown.pixel(shown.width // 2, shown.height // 10)[1] < 60


def test_a_long_screenshot_keeps_its_proportions():
    with fitz.open(stream=ocr_pages.image_to_pdf(encoded(picture("L", (400, 12000))))) as doc:
        assert doc[0].rect.height / doc[0].rect.width == pytest.approx(30, rel=0.01)


@pytest.mark.parametrize("data", [b"broken", encoded(picture())[:80]])
def test_unreadable_pictures_are_client_errors(data):
    with pytest.raises(HTTPException) as error:
        ocr_pages.image_to_pdf(data)
    assert error.value.status_code == 400


def test_oversized_pages_are_refused_before_decoding():
    with pytest.raises(HTTPException) as error:
        ocr_pages.image_to_pdf(encoded(picture()), max_pixels=100)
    assert error.value.status_code == 413
