"""Exercise a running WebUI with generated documents and no private fixtures.

The default PP-OCRv6 check needs no GPU or platform-specific font.
Use --model paddleocr-vl-1.8 with a running document parsing service.
"""
import argparse
import io
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor

import fitz
import httpx
from PIL import Image, ImageDraw, ImageFont


def samples():
    with Image.new('RGB', (1200, 600), 'white') as image:
        draw = ImageDraw.Draw(image)
        font = ImageFont.load_default(size=36)
        for y, text in [(50, 'PaddleOCR Local release check'),
                        (160, 'Invoice 2026 - Total: 123.45'),
                        (470, 'Footnote: retain this important text.')]:
            draw.text((40, y), text, font=font, fill='black')
        out = io.BytesIO()
        image.save(out, format='PNG')
        png = out.getvalue()
    yield 'sample.png', png, 1
    # PaddleX can return HTTP 200 for only the first ten pages. Put visible
    # text on page eleven so a missing page or reordered result cannot pass.
    for name, count in [('sample.pdf', 2), ('last-page.pdf', 11)]:
        with fitz.open() as doc:
            for index in range(count):
                if count == 11 and index < 10:
                    doc.new_page(width=300, height=160)
                else:
                    page = doc.new_page(width=600, height=300)
                    page.insert_image(page.rect, stream=png)
            pdf = doc.tobytes()
        yield name, pdf, count


def office_samples(client, url):
    """Exercise concurrent requests using the same filename and distinct content."""
    from docx import Document
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls
    from docx.shared import Pt

    def convert(identifier):
        document = Document()
        document.styles['Normal'].font.size = Pt(18)
        document.add_paragraph(identifier)
        document.add_paragraph('Invoice 2026 - Total: 123.45')
        document.add_paragraph('Footnote: retain this important text.')
        # A Writer-only install can silently discard all native Office equations.
        # The six digits occur solely inside the editable OMML object.
        equation = document.add_paragraph()
        equation._p.append(parse_xml(
            f'<m:oMath {nsdecls("m")}><m:r><m:t>x=314159</m:t></m:r></m:oMath>'
        ))
        buffer = io.BytesIO()
        document.save(buffer)
        response = client.post(url + '/api/convert/to-pdf',
                               files={'file': ('same name.docx', buffer.getvalue())})
        response.raise_for_status()
        return response.content

    identifiers = ('OFFICE ALPHA', 'OFFICE BETA')
    with ThreadPoolExecutor(max_workers=2) as pool:
        converted = list(pool.map(convert, identifiers))
    # Read the resulting PDFs sequentially because PyMuPDF is not thread-safe.
    for identifier, payload in zip(identifiers, converted, strict=True):
        with fitz.open(stream=payload, filetype='pdf') as doc:
            if len(doc) != 1 or identifier not in doc[0].get_text():
                raise RuntimeError(f'Conversion lost or mixed document {identifier}')
            if '314159' not in ''.join(doc[0].get_text().split()):
                raise RuntimeError(f'Native Office formula missing from {identifier}. Check LibreOffice Math.')
        yield identifier + '.pdf', payload, 1


TABLE_ROWS = [
    ("Product", "Qty", "Total"),
    ("Alpha", "10", "20.00"), ("Beta", "20", "45.00"), ("Gamma", "30", "50.00"),
    ("Delta", "40", "80.00"), ("Omega", "50", "90.00"), ("Zeta", "60", "99.00"),
]


def table_on_two_pages():
    # A single table reaches the edge of the first page and continues without
    # an intervening title. A repeated header makes the relationship explicit.
    with fitz.open() as doc:
        for items in (TABLE_ROWS[1:4], TABLE_ROWS[4:]):
            page = doc.new_page(width=440, height=204)
            x_edges = (16, 200, 300, 424)
            for x in x_edges:
                page.draw_line((x, 10), (x, 194), width=1)
            for y in range(10, 195, 46):
                page.draw_line((16, y), (424, y), width=1)
            for idx, row in enumerate((TABLE_ROWS[0], *items)):
                for x, value in zip(x_edges[:-1], row, strict=True):
                    page.insert_text((x + 12, 40 + 46 * idx), value, fontsize=17,
                                     fontname="hebo" if idx == 0 else "helv")
        return doc.tobytes()


def check_continuous_table(client, url, options):
    from lxml import html

    started = time.monotonic()
    response = client.post(
        url + '/api/parse', files={'file': ('continuous-table.pdf', table_on_two_pages())},
        data={**options, 'restructurePages': 'true', 'mergeTables': 'true', 'relevelTitles': 'true'},
    )
    response.raise_for_status()
    data = response.json()
    tables = html.document_fromstring(data['markdown']).xpath('//table')
    if len(data['layoutParsingResults']) != 2 or len(tables) != 1:
        raise RuntimeError('Expected two VL 1.8 page results and one merged table')
    rows = [tuple(cell.text_content().strip() for cell in row.xpath('./th|./td'))
            for row in tables[0].xpath('.//tr')]
    if rows != TABLE_ROWS:
        raise RuntimeError(f'Incorrect cross-page cells: {rows!r}')
    for number, (page, expected, other) in enumerate(zip(
        data['layoutParsingResults'], ('Alpha', 'Zeta'), ('Zeta', 'Alpha'), strict=True
    ), start=1):
        source = ' '.join(block.get('block_content') or '' for block in page.get('sourceTextBlocks', []))
        if expected not in source or other in source:
            raise RuntimeError(f'Misplaced original table text on page {number}')
    return {'file': 'continuous-table.pdf', 'pages': 2, 'cells': 21,
            'seconds': round(time.monotonic() - started, 2)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', default='http://127.0.0.1:8000')
    parser.add_argument('--model', choices=('pp-ocrv6', 'paddleocr-vl-1.8'), default='pp-ocrv6')
    parser.add_argument('--office', action='store_true', help='Also convert two DOCX files concurrently and OCR both PDFs')
    args = parser.parse_args()
    token = os.getenv('PANDOCR_API_TOKEN')
    headers = {'Authorization': f'Bearer {token}'} if token else {}
    options = {'modelId': args.model, 'visualize': 'false', 'markdownIgnoreLabels': '[]'}
    if args.model == 'paddleocr-vl-1.8':
        options['useLayoutDeform'] = 'true'
    results = []
    with httpx.Client(timeout=600, headers=headers, trust_env=False) as client:
        documents = list(samples())
        if args.office:
            documents.extend(office_samples(client, args.url.rstrip('/')))
        for name, content, count in documents:
            started = time.monotonic()
            response = client.post(args.url.rstrip('/') + '/api/parse',
                                   files={'file': (name, content)}, data=options)
            response.raise_for_status()
            data = response.json()
            pages = data['layoutParsingResults']
            if len(pages) != count:
                raise RuntimeError(f'{name} expected {count} pages, received {len(pages)}')
            for content_text in (data['markdown'], pages[-1]['markdown']['text']):
                text = ' '.join(content_text.lower().split())
                if '123.45' not in text or 'retain this important text' not in text:
                    raise RuntimeError(f'{name} missing invoice or footnote on page {count}: {text!r}')
            results.append({'file': name, 'pages': count, 'seconds': round(time.monotonic() - started, 2)})
        if args.model == 'paddleocr-vl-1.8':
            results.append(check_continuous_table(client, args.url.rstrip('/'), options))
    print(json.dumps(results, indent=2))


if __name__ == '__main__':
    main()
