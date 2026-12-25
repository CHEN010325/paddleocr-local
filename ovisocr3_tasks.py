"""Pinned OvisOCR3 task contracts, shared by the adapter and the workbench."""
import json
import hashlib
import re
from pathlib import Path

from fastapi import HTTPException
from pydantic import BaseModel, Field

from ocr_pages import RepeatedOutput, without_repetition

PROMPT_DIR = Path(__file__).with_name('ovisocr3_prompts')
# The official prompt defines four content encodings, not 24 independent renderers.
# In particular headers, references, algorithms, seals, notes and vertical text
# are literal Markdown: keep paragraphs, lists, code and emitted reading order.
CATEGORY_CONTENT_KINDS = {
    'abstract': 'markdown', 'algorithm': 'markdown', 'aside_text': 'markdown',
    'chart': 'visual', 'content': 'markdown', 'display_formula': 'display_latex',
    'doc_title': 'document_heading', 'figure_title': 'markdown', 'footer': 'markdown',
    'footer_image': 'visual', 'footnote': 'markdown', 'formula_number': 'markdown',
    'header': 'markdown', 'header_image': 'visual', 'image': 'visual',
    'inline_formula': 'inline_latex', 'number': 'markdown',
    'paragraph_title': 'section_heading', 'reference_content': 'markdown',
    'seal': 'markdown', 'table': 'html_table', 'text': 'markdown',
    'vertical_text': 'markdown', 'vision_footnote': 'markdown',
}
CATEGORIES = set(CATEGORY_CONTENT_KINDS)
# "3", "3a" and the chapter-wise "3.1" or "3-1". The look-ahead keeps "3.1" whole.
# "Figure 3 compares ..." and "图 3 展示了" begin a sentence about a figure, not its caption.
CAPTION_TITLE = (r'(?=\s*[.:：、]|\s*$|\s+(?!(?:展示|显示|给出|描述|表示|说明|比较|对比|反映|列出|表明|可以|可见|所示|中的?|为|是|和|与|及|将|则)|(?-i:[a-z])))')
FIGURE_NUMBER = r'(\d+(?:[.\-–]\d+)*[A-Za-z]?)(?![.\-–]?\d)'
VISUAL_CATEGORIES = frozenset(label for label, kind in CATEGORY_CONTENT_KINDS.items() if kind == 'visual')

# Public parameter names deliberately match the API and saved-task snapshot.
_DEFINITIONS = [
    ('document_structured', '文档解析（结构化）', '文档解析', []),
    ('document_markdown', '文档解析（Markdown）', '文档解析', []),
    ('document_layout', '版面检测（不识别正文）', '文档解析', []),
    ('plain_ocr', '纯文本识别', '通用 OCR', []),
    ('word_spotting', '逐词识别与定位', '通用 OCR', []),
    ('reference_grounding', '指定文字定位', '通用 OCR', ['references']),
    ('region_ocr', '区域文字识别', '通用 OCR', ['region']),
    ('formula_recognition', '公式识别', '通用 OCR', []),
    ('chart_parsing', '图表数据解析', '通用 OCR', []),
    ('text_translation', '区域文字翻译', '通用 OCR', ['region', 'targetLanguage']),
    ('image_classification', '图像分类', '通用 OCR', ['targetDescription', 'candidateLabels']),
    ('visual_question_answering', '图像问答', '通用 OCR', ['question']),
    ('position_aware_vqa', '带定位的图像问答', '通用 OCR', ['question']),
    ('kie_open', '开放键值抽取', '信息抽取', []),
    ('kie_fields', '指定字段抽取', '信息抽取', ['fields']),
    ('kie_schema', '按 JSON 示例抽取', '信息抽取', ['schema']),
    ('figure_captioning', '文档解析与图像描述', '图像描述', []),
    ('crosspage_table', '文档解析与跨页表格重建', '跨页表格', []),
]
TASKS = {name: {'id': name, 'label': label, 'group': group, 'parameters': fields}
         for name, label, group, fields in _DEFINITIONS}
DOCUMENT_TASKS = {'document_structured', 'document_markdown', 'figure_captioning', 'crosspage_table', 'document_auto'}
JSON_TASKS = {'document_structured', 'document_layout', 'word_spotting', 'reference_grounding',
              'chart_parsing', 'position_aware_vqa', 'kie_open', 'kie_fields', 'kie_schema',
              'figure_captioning', 'crosspage_table'}


def page_hash(page):
    return hashlib.sha256(f'{page.width}x{page.height}:'.encode() + page.tobytes()).hexdigest()


class PairRequest(BaseModel):
    images: list[str] = Field(min_length=2, max_length=2)
    markdowns: list[str] = Field(min_length=2, max_length=2)


def valid_bbox(box):
    return (isinstance(box, list) and len(box) == 4
            and all(type(n) is int and 0 <= n < 1000 for n in box)
            and box[0] < box[2] and box[1] < box[3])


def normalize_bbox(box):
    """Repair a box the model wrote slightly wrong, or return None if it has no usable position.

    A hairline or a box that touches the edge is still a correct location.
    Inference is deterministic, so rejecting it would fail on every retry.
    """
    if (not isinstance(box, (list, tuple)) or len(box) != 4
            # Far outside the page are pixels or nonsense, not a rounding error.
            or any(isinstance(n, bool) or not isinstance(n, (int, float)) or not -20 <= n <= 1020 for n in box)):
        return None
    left, top, right, bottom = (max(0, min(999, round(n))) for n in box)
    result = []
    for low, high in ((left, right), (top, bottom)):
        low, high = min(low, high), max(low, high)
        if low == high:
            low, high = (low, high + 1) if high < 999 else (low - 1, high)
        result.append((low, high))
    return [result[0][0], result[1][0], result[0][1], result[1][1]]


def validate_options(task, options=None):
    if task == 'document_auto':
        if options is not None and (not isinstance(options, dict) or options):
            raise HTTPException(422, 'Automatic document parsing does not require task options')
        return {}
    if task not in TASKS:
        raise HTTPException(422, 'Unknown OvisOCR3 task')
    if options is None:
        options = {}
    if not isinstance(options, dict) or set(options) - set(TASKS[task]['parameters']):
        raise HTTPException(422, 'Invalid taskOptions for ' + task)
    if len(json.dumps(options, ensure_ascii=False)) > 32000:
        raise HTTPException(422, 'taskOptions exceeds 32000 characters')
    options = dict(options)
    for name in TASKS[task]['parameters']:
        value = options.get(name)
        if name == 'region':
            value = options.setdefault(name, [0, 0, 999, 999])
            if not valid_bbox(value):
                raise HTTPException(422, 'region must be [left,top,right,bottom] integers in [0,999]')
        elif name in {'references', 'fields', 'candidateLabels'}:
            if (not isinstance(value, list) or not 1 <= len(value) <= 200
                    or any(not isinstance(x, str) or not x.strip() or len(x) > 1000 for x in value)
                    or len(set(value)) != len(value)):
                raise HTTPException(422, name + ' must be a nonempty array of unique strings')
        elif name == 'schema':
            if not isinstance(value, (dict, list)) or not value:
                raise HTTPException(422, 'schema must be a nonempty JSON output example')
        elif not isinstance(value, str) or not value.strip() or len(value) > 8000:
            raise HTTPException(422, name + ' is required (nonempty string, max 8000 characters)')
    return options


def task_prompt(task, options=None):
    options = validate_options(task, options)
    prompt = (PROMPT_DIR / (('figure_captioning' if task == 'document_auto' else task) + '.txt')).read_text(encoding='utf-8')
    placeholders = {'references': 'references', 'region': 'target_region', 'targetLanguage': 'target_language',
                    'targetDescription': 'target description', 'candidateLabels': 'candidate_labels',
                    'question': 'question', 'fields': 'keys_json', 'schema': 'schema_json'}
    # A single substitution pass prevents injected text from becoming another placeholder.
    replacements = {'{' + placeholders[k] + '}': (v if isinstance(v, str) else
                    json.dumps(v, ensure_ascii=False, separators=(',', ':'))) for k, v in options.items()}
    if replacements:
        prompt = re.sub('|'.join(re.escape(k) for k in replacements), lambda m: replacements[m[0]], prompt)
    return prompt if task == 'position_aware_vqa' else prompt.strip()


def _shape_matches(value, template):
    """Compare the structure. The prompt asks for values as printed, so a number may be a string."""
    if isinstance(template, dict):
        return isinstance(value, dict) and set(value) == set(template) and all(_shape_matches(value[k], v) for k, v in template.items())
    if isinstance(template, list):
        return isinstance(value, list) and (not template or all(_shape_matches(x, template[0]) for x in value))
    return template is None or not isinstance(value, (dict, list))


def decode_result(task, text, options=None):
    options = validate_options(task, options)
    try:
        value = json.loads(text) if task in JSON_TASKS else text
        if task in {'document_structured', 'document_layout', 'figure_captioning', 'word_spotting', 'reference_grounding'}:
            if not isinstance(value, list):
                raise ValueError('Expected a JSON array')
            for item in value:
                if not isinstance(item, dict):
                    raise ValueError('Expected JSON objects')
                item['bbox'] = normalize_bbox(item.get('bbox'))
                if item['bbox'] is None:
                    raise ValueError('Invalid normalized bounding box')
                if task in {'word_spotting', 'reference_grounding'}:
                    key = 'text' if task == 'word_spotting' else 'reference'
                    if not isinstance(item.get(key), str):
                        raise ValueError('Missing text/reference')
                    if key == 'reference' and item[key] not in options['references']:
                        raise ValueError('Unrequested reference')
                elif item.get('category') not in CATEGORIES or (task != 'document_layout' and not isinstance(item.get('content'), str)):
                    raise ValueError('Invalid document category/content')
            if task == 'reference_grounding' and set(options['references']) - {x['reference'] for x in value}:
                raise ValueError('Missing requested references')
        elif task in {'kie_open', 'kie_fields', 'kie_schema'}:
            if task == 'kie_schema':
                if not _shape_matches(value, options['schema']):
                    raise ValueError('Output does not follow the requested JSON example')
            else:
                # Receipts contain nested items, and a missing value may be null.
                if not isinstance(value, dict):
                    raise ValueError('Expected a key/value object')
                if task == 'kie_fields' and set(value) != set(options['fields']):
                    raise ValueError('Output fields do not match requested fields')
        elif task == 'chart_parsing':
            if (not isinstance(value, dict) or set(value) != {'title','source','x_title','y_title','values'}
                    or any(not isinstance(value.get(k), str) for k in ('title','source','x_title'))
                    or not (isinstance(value['y_title'], str) or isinstance(value['y_title'], list) and len(value['y_title']) == 2 and all(isinstance(x, str) for x in value['y_title']))
                    or not isinstance(value['values'], dict) or not value['values']):
                raise ValueError('Invalid chart JSON')
            def strings_only(node):
                return all(strings_only(v) for v in node.values()) if isinstance(node, dict) else all(strings_only(v) for v in node) if isinstance(node, list) else isinstance(node, str)
            if not strings_only(value['values']):
                raise ValueError('Chart values must preserve scalar data as strings')
        elif task == 'position_aware_vqa':
            if not isinstance(value, dict) or not isinstance(value.get('answer'), str) or not isinstance(value.get('bbox'), str):
                raise ValueError('Invalid answer/bbox JSON')
            match = re.fullmatch(r'\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)', value['bbox'])
            # The prompt allows 1000 as the far edge, one more than other tasks do.
            box = [min(int(n), 999) for n in match.groups() if int(n) <= 1000] if match else []
            if len(box) == 4 and valid_bbox(box):
                value['bbox'] = '(' + ','.join(str(n) for n in box) + ')'
            else:
                # The answer is useful without its position.
                value.update(bbox=None, warning='The model returned no valid position for this answer')
        elif task == 'image_classification' and value.strip() not in options['candidateLabels']:
            raise ValueError('Output is not a candidate label')
        elif task == 'crosspage_table':
            from ovisocr3_reference import parse_tables
            parse_tables(text)
        return value
    except (ValueError, TypeError, KeyError, RecursionError) as exc:
        raise HTTPException(502, 'Invalid OvisOCR3 ' + task + ' result: ' + str(exc)) from exc


class IncompleteOutput(HTTPException):
    """The model was stopped before it ended its answer. ``text`` is what it wrote until then."""

    def __init__(self, text, reason):
        super().__init__(502, f'OvisOCR3 task output is incomplete: {reason}')
        self.text = text


def complete_blocks(text):
    """The blocks of a JSON list that was cut. The last one ends where the text ends."""
    decoder, blocks, position = json.JSONDecoder(strict=False), [], 0
    while (start := text.find('{', position)) >= 0:
        try:
            block, position = decoder.raw_decode(text, start)
        except ValueError:
            try:
                # Not in the middle of an escape sequence.
                block = json.loads(re.sub(r'(?<!\\)((?:\\\\)*)\\(?:u[0-9a-fA-F]{0,3})?$', r'\1', text[start:]) + '"}', strict=False)
            except ValueError:
                break
            position = len(text)
        if isinstance(block, dict) and {'bbox', 'category', 'content'} <= block.keys():
            blocks.append(block)
    return RepeatedOutput(json.dumps(blocks, ensure_ascii=False)) if blocks else None


def infer_page(infer, image, task, prompt=None):
    """The output of a task for a whole page.

    When the model repeats itself without end, the page keeps what came before.
    One such page made a document of 21 pages fail.
    """
    try:
        return infer([image], prompt or task_prompt(task))
    except IncompleteOutput as error:
        kept = without_repetition(error.text) if task in DOCUMENT_TASKS else None
        if kept is not None and task != 'document_markdown':
            kept = complete_blocks(kept)
        if kept is None:
            raise
        return kept


def _replace_elements(content, opening, closing, render):
    """Same as ``re.sub(opening + '(.*?)' + closing, render, content, flags=re.S)`` for literal tags.

    The lazy regex scans to the end of the text for every unclosed opening tag
    (quadratic on generated output such as ``'<caption>' * n``).  The match for
    an opening tag always ends at the first closing tag after it, and once a
    closing tag is missing no later opening tag can match either.
    """
    pieces = []
    last = position = 0
    while True:
        start = content.find(opening, position)
        if start < 0:
            break
        end = content.find(closing, start + len(opening))
        if end < 0:
            break
        pieces.append(content[last:start])
        pieces.append(render(content[start + len(opening):end]))
        last = position = end + len(closing)
    if not pieces:
        return content
    pieces.append(content[last:])
    return ''.join(pieces)


GENERATED_CAPTION = '图片描述（模型生成）：'


def _generated_caption(body):
    # The page does not contain this text, so it must not read like a paragraph of it.
    lines = [line.strip() for line in body.strip().splitlines()]
    return '\n\n> ' + '\n> '.join([GENERATED_CAPTION + lines[0], *lines[1:]]) + '\n\n' if lines else ''


def caption_markdown(content):
    """Keep descriptions and Mermaid source visible without executing generated markup."""
    content = _replace_elements(content, '<caption>', '</caption>', _generated_caption)
    return _replace_elements(content, '<mermaid>', '</mermaid>', lambda body: '\n\n```mermaid\n' + body.strip() + '\n```\n')


_BBOX_IMAGE = re.compile(r'<img\b[^>]*\bbbox_\d+_\d+_\d+_\d+', re.I)


def visual_content(block):
    """Markdown of a figure block: its crop once, followed by the description."""
    content = caption_markdown(block['content'])
    if _BBOX_IMAGE.search(content):
        # Structured parsing already writes the crop into the content.
        return content
    box = '_'.join(str(n) for n in block['bbox'])
    return f'<img src="images/bbox_{box}.jpg" />' + ('\n\n' + content if content.strip() else '')


def document_content(label, content):
    """Project category-specific content consistently in single-page and stage-two views."""
    kind = CATEGORY_CONTENT_KINDS[label]
    if kind in {'display_latex', 'inline_latex'}:
        formula = content.strip()
        # Already delimited model output is valid LaTeX. Do not nest delimiters
        # or strip literal escaped dollars from the mathematical expression.
        pairs = (('$$', '$$'), ('$', '$'), (r'\[', r'\]'), (r'\(', r'\)'))
        if any(len(formula) >= len(start) + len(end) and formula.startswith(start)
               and formula.endswith(end) for start, end in pairs):
            return content
        return '$$\n' + formula + '\n$$' if kind == 'display_latex' else '$' + formula + '$'
    if kind in {'document_heading', 'section_heading'} and not content.lstrip().startswith('#'):
        return ('# ' if kind == 'document_heading' else '## ') + content
    return content
