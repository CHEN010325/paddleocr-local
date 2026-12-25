"""Photos must reach every model the way browsers and exports display them."""

import io
from types import SimpleNamespace

import pytest
from PIL import Image

import hpd_parsing_adapter
import navidc_ocr_adapter
import ocr_engines
import ocr_pages
import ovisocr2_adapter
import unlimited_ocr_adapter


def portrait_photo():
    """Stored sideways as phones do; upright it is 80 x 120 with a red top."""
    with Image.new("RGB", (80, 120), "white") as upright:
        upright.paste("red", (0, 0, 80, 40))
        stored = upright.transpose(Image.Transpose.ROTATE_90)
    exif = Image.Exif()
    exif[0x0112] = 6
    buffer = io.BytesIO()
    stored.save(buffer, format="PNG", exif=exif)
    return buffer.getvalue()


def decoded(content):
    return Image.open(io.BytesIO(content))


def engine_page(content):
    config = SimpleNamespace(maxPixels=1_000_000)
    (payload, width, height), = ocr_engines.image_pages(content, 1, config)
    page = decoded(payload)
    assert page.size == (width, height)
    return page


@pytest.mark.parametrize("load", [
    pytest.param(lambda raw: hpd_parsing_adapter.load_pages(raw, 1)[0], id="hpd"),
    pytest.param(lambda raw: navidc_ocr_adapter.prepare_images(raw, 1)[0][0], id="navidc"),
    pytest.param(lambda raw: ovisocr2_adapter.prepare_images(raw, 1)[0][0], id="ovis"),
    pytest.param(lambda raw: decoded(unlimited_ocr_adapter.image_bytes_to_png(raw)), id="unlimited"),
    pytest.param(engine_page, id="external"),
])
def test_portrait_photos_are_upright_for_every_adapter(load):
    with load(portrait_photo()) as page:
        assert page.size == (80, 120)
        assert page.convert("RGB").getpixel((40, 10)) == (255, 0, 0)
        assert page.convert("RGB").getpixel((40, 110)) == (255, 255, 255)
        # The orientation must be gone, or a later reader would rotate again.
        assert page.getexif().get(0x0112, 1) == 1


def test_damaged_orientation_metadata_keeps_the_image(monkeypatch):
    def fail(_image):
        raise ValueError("bad EXIF")

    monkeypatch.setattr(ocr_pages.ImageOps, "exif_transpose", fail)
    with Image.new("RGB", (8, 4)) as image:
        assert ocr_pages.upright_image(image) is image
