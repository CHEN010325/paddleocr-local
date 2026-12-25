"""Document-wide stage two using the pinned official algorithm and cached page parses."""
import base64
import json
import re
import tempfile
from pathlib import Path

from PIL import Image
from fastapi import HTTPException

import ovisocr3_reference as reference
from ocr_pages import page_count, pdf_slice, render_pages
from ovisocr3_config import ovis_env
from ovisocr3_tasks import task_prompt, decode_result, document_content, page_hash, visual_content, VISUAL_CATEGORIES


class PDFPages:
    """Bounded full-document protocol: render/validate one original page at a time."""
    def __init__(self, data, records, task, *, dpi, max_pages):
        self.data, self.records, self.dpi = data, records, dpi
        self.max_pixels = max(1, int(ovis_env("MAX_RENDER_PIXELS", "60000000")))
        self.count = page_count(data, max_pages, limit_status=422)
        if not isinstance(records, list) or len(records) != self.count:
            raise HTTPException(422, 'pageResults must cover the complete original document')
        for index, record in enumerate(records):
            if (not isinstance(record, dict) or type(record.get('pageIndex')) is not int or record['pageIndex'] != index
                    or record.get('task') != task or not isinstance(record.get('rawOutput'), str)):
                raise HTTPException(422, 'Cached page results do not match the original document/task/order')

    def __len__(self):
        return self.count

    def _page(self, index):
        """Render the page as it was recognised: from the document, or cut out of it by the workbench."""
        for cut in (False, True):
            data = pdf_slice(self.data, index, index + 1) if cut else self.data
            image, = render_pages(data, dpi=self.dpi, max_pages=None, max_pixels=self.max_pixels,
                                  start=0 if cut else index, limit=1)
            if self.records[index].get('sourceHash') == page_hash(image):
                return image
            image.close()
        raise HTTPException(422, 'Cached page results do not match original source pixels')

    def __iter__(self):
        for index in range(self.count):
            image = self._page(index)
            try:
                yield image
            finally:
                image.close()


# Per-page files refer to crops one directory above them.
_CROP_PREFIX = re.compile(r'\.\./(?=(?:page_\d+/)?images/bbox_)')
# Stands for a page without any text, which the reference code would reject.
_BLANK_PAGE = '<!-- blank page -->'


def enhance_document(images, raw_outputs, stage1_task, infer, renderer=None, cancelled=lambda: False):
    if stage1_task not in {'document_structured', 'document_markdown', 'figure_captioning'}:
        raise HTTPException(422, 'Cross-page reconstruction requires document parsing results')
    if len(images) != len(raw_outputs) or not images:
        raise HTTPException(422, 'One original parse result is required per source page')
    # Validate everything before stage two; do not "recover" malformed stage-one JSON.
    decoded = [decode_result(stage1_task, raw, {}) for raw in raw_outputs]
    with tempfile.TemporaryDirectory(prefix='ovisocr3-crosspage-') as scratch:
        root = Path(scratch)
        paths = []
        for n, image in enumerate(images, 1):
            path = root / f'page_{n}.png'
            image.save(path)
            paths.append(str(path))
        raw_predictions = []
        cursor = 0

        def backend(input_paths, prompt, folder, stage):
            nonlocal cursor
            if stage == 1:
                value = decoded[cursor]
                cursor += 1
                if stage1_task == 'document_markdown':
                    return value if value.strip() else _BLANK_PAGE, 'stop'
                # Caption markup is projected as readable text/code for page
                # rendering without executable HTML.
                blocks = [dict(block, content=(
                    visual_content(block) if stage1_task == 'figure_captioning' and block['category'] in VISUAL_CATEGORIES
                    else document_content(block['category'], block['content']))) for block in value]
                return json.dumps(blocks, ensure_ascii=False), 'stop'
            if cancelled():
                raise reference.DocumentCancelled('The client closed the request')
            opened = []
            try:
                for path in input_paths:
                    with Image.open(path) as image:
                        opened.append(image.convert('RGB'))
                raw = infer(opened, prompt)
                raw_predictions.append({'pair': folder.name, 'rawOutput': raw})
                return raw, 'stop'
            finally:
                for image in opened:
                    image.close()

        owned_renderer = renderer is None
        if owned_renderer:
            renderer = reference._BrowserRenderer(Path(__file__).with_name('ovisocr3_assets') / 'mathjax.js')
        output = root / 'output'
        try:
            result = reference._run_document(
                paths, output, backend, renderer,
                page_prompt=task_prompt(stage1_task), table_prompt=task_prompt('crosspage_table'),
                stage1_prompt='document_markdown' if stage1_task == 'document_markdown' else 'document_structured')
            error = result['error']
            if error and error.get('type') == 'Stage1OutputIncomplete':
                # Raw [] is valid complete structured output for a blank page. The
                # upstream research helper treats no emitted content as a warning.
                error['pages'] = [warning['page'] for warning in result['stage1_parse_warnings']
                                  if decoded[warning['page'] - 1] not in ([], '')]
                if not error['pages']:
                    error = None
            if error and error.get('type') == 'DocumentCancelled':
                raise HTTPException(499, 'The client closed the request')
            pages = [(output / 'pages' / f'page_{n:04d}.md') for n in range(1, len(images) + 1)]
            # Pages whose reconstruction never ran are None; the caller keeps its own text.
            pages = [_CROP_PREFIX.sub('', path.read_text(encoding='utf-8')).replace(_BLANK_PAGE, '').strip()
                     if path.is_file() else None for path in pages]
            assets = {str(p.relative_to(output)).replace('\\', '/'): base64.b64encode(p.read_bytes()).decode('ascii')
                      for p in output.glob('page_*/images/*') if p.is_file()}
            # Every source page remains available even when a pair could not be
            # reconstructed. Inference is deterministic, so a retry cannot help:
            # the document is complete, with a note about these pages.
            return {'pages': pages, 'images': assets, 'status': 'complete' if all(page is not None for page in pages) else 'partial',
                    'crossPageTables': result['merged_tables'], 'steps': result['steps'],
                    'failedPairs': [failure['pages'] for failure in result['pair_errors']],
                    'warnings': [*([error] if error else []), *result['pair_errors']],
                    'rawPredictions': raw_predictions, 'sourcePageCount': len(images)}
        finally:
            if owned_renderer:
                renderer.close()
