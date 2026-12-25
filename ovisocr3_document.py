"""Document-first orchestration. Task prompts are internal tools, not user modes."""
import json
import re
import logging

from fastapi import HTTPException

from ocr_pages import RepeatedOutput
from ovisocr3_tasks import task_prompt, decode_result, infer_page, VISUAL_CATEGORIES

logger = logging.getLogger(__name__)

VISUAL_LABELS = VISUAL_CATEGORIES
# Notes, captions and references often read "name: text" without being a form.
_NOT_A_FIELD = {'figure_title', 'vision_footnote', 'footnote', 'reference_content', 'header', 'footer',
                'number', 'formula_number', 'aside_text', 'algorithm', 'display_formula'}
_FIELD = re.compile(r'\s*(?!(?:fig(?:ure)?|table|tab|note|source|图|表|注|说明|来源|备注)\b|(?:图|表|注|说明|来源|备注)\s*\d*\s*[:：])'
                    r'[^\n:：]{1,24}[:：]\s*\S[^\n]{0,80}', re.I)
_FORM_NAME = re.compile(r'\b(?:invoice|receipt|application form)\b|发票|收据|申请表|报销单', re.I)


def looks_like_form(blocks):
    """Whether most of the page consists of "name: value" lines, or it is titled as a form."""
    lines = [line for block in blocks if block['category'] not in _NOT_A_FIELD | VISUAL_LABELS
             for line in block['content'].splitlines() if line.strip()]
    if any(len(line) <= 40 and _FORM_NAME.search(line) for line in lines):
        return True
    fields = sum(bool(_FIELD.fullmatch(line)) for line in lines)
    return fields >= 4 and fields * 2 >= len(lines)


def parse_document_page(image, infer, *, refine=None):
    """One page: read layout/content/figures, then refine only relevant regions."""
    refine = refine or infer
    warnings, traces = [], []
    logger.info("Document page primary figure_captioning started")
    raw, blocks = '', None
    try:
        raw = infer_page(infer, image, 'figure_captioning')
        logger.info('Document page primary completed: %d characters', len(raw))
        blocks = decode_result('figure_captioning', raw)
    except HTTPException:
        pass
    if blocks is None or isinstance(raw, RepeatedOutput):
        # Long diagram descriptions can also exceed the output limit.
        try:
            plain = infer_page(infer, image, 'document_structured')
            plain_blocks = decode_result('document_structured', plain)
        except HTTPException:
            if blocks is None:
                raise
        else:
            if blocks is None or not isinstance(plain, RepeatedOutput) or len(plain) > len(raw):
                traces.append({'task':'figure_captioning','rawOutput':raw})
                raw, blocks = plain, plain_blocks
                warnings.append({'message':'图像描述输出无效，已使用结构化文档解析保留正文和版面。'})
    extras = {'charts':[], 'keyValues':{}, 'visualText':[], 'warnings':warnings, 'rawOutputs':traces}
    source_blocks = [
        {'block_bbox':b['bbox'], 'block_label':b['category'], 'block_content':b['content']}
        for b in blocks if b['category'] not in VISUAL_LABELS
    ]

    def tool(task, pages):
        try:
            logger.info('Document refinement %s started', task)
            output = refine(pages, task_prompt(task))
            logger.info('Document refinement %s completed: %d characters', task, len(output))
            traces.append({'task':task,'rawOutput':output})
            return decode_result(task, output)
        except (HTTPException, RuntimeError, ValueError) as exc:
            warnings.append({'task':task,'message':str(exc.detail) if isinstance(exc, HTTPException) else str(exc)})
            return None

    for index, block in enumerate(blocks):
        if block['category'] not in VISUAL_LABELS:
            continue
        left, top, right, bottom = block['bbox']
        crop = image.crop((round(left*image.width/1000),round(top*image.height/1000),
                           round(right*image.width/1000),round(bottom*image.height/1000)))
        try:
            if crop.width < 2 or crop.height < 2:
                continue
            caption = block['content']
            numerical_chart = (block['category']=='chart' or re.search(
                r'\b(?:bar|line|pie|scatter|area|radar)\s+(?:chart|plot|graph)\b|柱状图|折线图|饼图|散点图', caption, re.I))
            # Dense chart geometry can make word-box generation repeat. A chart
            # needs literal labels, while its numeric structure is read separately.
            if numerical_chart and '<mermaid>' not in caption:
                text = tool('plain_ocr', [crop])
                words = [{'bbox':[0,0,999,999], 'text':text}] if text else []
            else:
                words = tool('word_spotting', [crop])
            if words is not None:
                for word in words:
                    x1,y1,x2,y2 = word['bbox']
                    box=[left+round(x1*(right-left)/1000),top+round(y1*(bottom-top)/1000),
                         left+round(x2*(right-left)/1000),top+round(y2*(bottom-top)/1000)]
                    if box[0] < box[2] and box[1] < box[3]:
                        source_blocks.append({'block_bbox':box,'block_label':'text','block_content':word['text']})
                extras['visualText'].append({'blockIndex':index,'words':words})
            if numerical_chart and '<mermaid>' not in caption:
                data = tool('chart_parsing', [crop])
                if data is not None:
                    extras['charts'].append({'blockIndex':index,'bbox':block['bbox'],'data':data})
        finally:
            crop.close()
    if looks_like_form(blocks):
        extracted = tool('kie_open', [image])
        if extracted is not None:
            extras['keyValues'] = extracted
    return raw, extras, source_blocks


def document_supplement(extras):
    """Readable refinements; kept separate from literal source-PDF text."""
    if not isinstance(extras, dict):
        return ''
    sections=[]
    labels=[word.get('text','') for region in extras.get('visualText',[]) if isinstance(region,dict)
            for word in region.get('words',[]) if isinstance(word,dict) and isinstance(word.get('text'),str)]
    if labels:
        sections.append('### 图内文字\n\n'+' '.join(labels))
    for chart in extras.get('charts',[]):
        if isinstance(chart,dict) and chart.get('data'):
            sections.append('### 图表数据\n\n````json\n'+json.dumps(chart['data'],ensure_ascii=False,indent=2)+'\n````')
    if extras.get('keyValues'):
        sections.append('### 结构化字段\n\n````json\n'+json.dumps(extras['keyValues'],ensure_ascii=False,indent=2)+'\n````')
    return '\n\n'.join(sections)
