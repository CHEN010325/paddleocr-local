"""Exercise the active model through the workbench with synthetic documents.

Run from the checkout with python -m scripts.ocr_smoke --model MODEL_ID.
"""
import argparse
import io
import json
import os
import tempfile
import time
from pathlib import Path

import fitz
import httpx
from PIL import Image, ImageDraw, ImageFont


CJK_FONTS = (
    "C:/Windows/Fonts/msyh.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
)
MARKERS = {
    "mixed": (("HELLO WORLD", "中文测试"),),
    "invoice": (("ALPHA-2026", "Notebook", "Pen", "35.00"),),
    "cross": (("Alpha", "Beta"), ("Gamma", "Delta")),
}


def font(size, *, chinese=False):
    for name in CJK_FONTS:
        if Path(name).is_file():
            return ImageFont.truetype(name, size)
    if chinese:
        # DejaVu Sans has no Chinese glyphs. Use MuPDF's bundled fallback in CI.
        return ImageFont.truetype(io.BytesIO(fitz.Font("china-s").buffer), size)
    try:
        return ImageFont.truetype("DejaVuSans.ttf", size)
    except OSError:
        return ImageFont.load_default(size=size)


def image_file(folder, name, size, draw):
    with Image.new("RGB", size, "white") as image:
        draw(ImageDraw.Draw(image))
        path = folder / name
        image.save(path)
    return path


def document_fixtures(folder):
    folder.mkdir(parents=True, exist_ok=True)

    def draw_invoice(canvas):
        canvas.text((60, 45), "INVOICE", font=font(56), fill="black")
        fields = ("Invoice No: ALPHA-2026", "Date: 2026-11-01", "Seller: Example Company", "Customer: Alice")
        for index, line in enumerate(fields):
            canvas.text((60, 145 + 70 * index), line, font=font(32), fill="black")
        rows = [("Item", "Qty", "Amount"), ("Notebook", "2", "20.00"), ("Pen", "3", "15.00")]
        for index, row in enumerate(rows):
            y = 470 + 75 * index
            canvas.rectangle((55, y - 5, 940, y + 65), outline="black", width=2)
            for x, value in zip([70, 520, 720], row, strict=True):
                canvas.text((x, y + 6), value, font=font(30), fill="black")
            for x in (500, 700):
                canvas.line((x, y - 5, x, y + 65), fill="black", width=2)
        canvas.text((60, 830), "Total: 35.00", font=font(44), fill="black")

    invoice = image_file(folder, "invoice.png", (1000, 1100), draw_invoice)
    mixed = image_file(folder, "mixed.png", (900, 400), lambda canvas: canvas.multiline_text(
        (60, 80), "HELLO WORLD\n中文测试", font=font(56, chinese=True), fill="black", spacing=32,
    ))
    cross = folder / "crosspage.pdf"
    with fitz.open() as pdf:
        for number, rows in enumerate([(("Alpha", "10"), ("Beta", "20")), (("Gamma", "30"), ("Delta", "40"))]):
            page = pdf.new_page(width=600, height=800)
            page.insert_text((50, 45), "INVENTORY" if number == 0 else "INVENTORY (continued)", fontsize=22)
            for index, (product, amount) in enumerate([("Product", "Amount"), *rows]):
                y = (580 if number == 0 else 70) + index * 60
                page.draw_rect(fitz.Rect(50, y, 550, y + 60), color=(0, 0, 0), width=1)
                page.draw_line(fitz.Point(360, y), fitz.Point(360, y + 60))
                page.insert_text((65, y + 38), product, fontsize=20)
                page.insert_text((380, y + 38), amount, fontsize=20)
        pdf.save(cross)
    return {"mixed": mixed, "invoice": invoice, "cross": cross}


def check_response(case, result):
    pages = result.get("layoutParsingResults")
    markers = MARKERS[case]
    if not isinstance(pages, list) or len(pages) != len(markers):
        raise ValueError(f"{case} expected {len(markers)} page results")

    def normalized(text):
        return "".join(text.split()).casefold() if isinstance(text, str) else ""

    document = normalized(result.get("markdown"))
    for index, (page, expected) in enumerate(zip(pages, markers, strict=True)):
        text = normalized(page.get("markdown", {}).get("text"))
        if any(normalized(word) not in text or normalized(word) not in document for word in expected):
            raise ValueError(f"{case} missing expected text for page {index + 1}")
        if any(normalized(word) in text for i, words in enumerate(markers) if i != index for word in words):
            raise ValueError(f"{case} contains text from another page on page {index + 1}")


def stream_result(lines):
    final = None
    for line in lines:
        if not line.strip():
            continue
        event = json.loads(line)
        if final is not None or event.get("type") == "error":
            raise ValueError("Unexpected stream error or event after final")
        if event.get("type") == "final":
            final = event.get("result")
            if not isinstance(final, dict):
                raise ValueError("Invalid final result")
    if final is None:
        raise ValueError("Missing final result")
    return final


def run(client, model, folder):
    for case, path in document_fixtures(folder).items():
        options = {"modelId": model, "visualize": "false", "markdownIgnoreLabels": "[]"}
        file = {"file": (path.name, path.read_bytes(), "application/pdf" if case == "cross" else "image/png")}
        started = time.monotonic()
        response = client.post("/api/parse", data=options, files=file)
        response.raise_for_status()
        result = response.json()
        check_response(case, result)
        if model == "unlimited-ocr":
            with client.stream("POST", "/api/unlimited-ocr/stream", data=options, files=file) as stream:
                stream.raise_for_status()
                final = stream_result(stream.iter_lines())
            check_response(case, final)
            if final["markdown"] != result["markdown"]:
                raise ValueError(f"{case} streaming and non-streaming results disagree")
        print(f"{model} {case} passed in {time.monotonic() - started:.2f}s", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--model", required=True, help="Active model ID from /api/models")
    args = parser.parse_args()
    token = os.environ.get("PANDOCR_API_TOKEN")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    with tempfile.TemporaryDirectory() as folder, httpx.Client(
        base_url=args.url, headers=headers, timeout=600, trust_env=False
    ) as client:
        run(client, args.model, Path(folder))


if __name__ == "__main__":
    main()
