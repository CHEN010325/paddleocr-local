import base64
import copy

import fitz
import pytest


def figure_pdf(caption=True, split=False):
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.draw_rect(fitz.Rect(310, 180, 560 if not split else 420, 300), color=(0, 0, 1))
    if split:
        page.draw_rect(fitz.Rect(435, 180, 560, 300), color=(1, 0, 0))
    page.insert_text((320, 230), 'ACTUAL FIGURE LABEL')
    if caption:
        page.insert_text((310, 322), 'Fig. 1. A complete vector diagram.')
    else:
        page.insert_text((310, 322), 'Table 1. Comparison of methods.')
    data = doc.tobytes()
    doc.close()
    return data


def test_recovers_whole_vector_figure_and_caption():
    from ovisocr3_pdf import recover_pdf_figures
    figures = recover_pdf_figures(figure_pdf(split=True))
    assert len(figures) == 1
    figure = figures[0]
    assert figure['pageIndex'] == 0
    assert figure['bbox'][0] <= 517 and figure['bbox'][2] >= 933
    assert figure['caption'].startswith('Fig. 1.')
    pix = fitz.Pixmap(base64.b64decode(figure['imageBase64']))
    assert pix.width > 450 and pix.height > 200


def test_does_not_promote_table_or_uncaptioned_drawing():
    from ovisocr3_pdf import recover_pdf_figures
    assert recover_pdf_figures(figure_pdf(caption=False)) == []


def test_enrichment_replaces_bad_model_crop_without_duplicates_or_source_pollution():
    from ovisocr3_pdf import enrich_ovis_pdf_result
    old_link = '![image](ocr_images/bad.jpg)'
    page = {'pageIndex': 0, 'width': 1000, 'height': 1000,
            'parsing_res_list': [{'block_label': 'image', 'block_bbox': [520, 225, 680, 380], 'block_content': old_link}],
            'sourceTextBlocks': [{'block_label': 'text', 'block_content': 'ACTUAL SOURCE'}],
            'markdown': {'text': old_link + '\n\nFig. 1. A complete vector diagram.', 'images': {'ocr_images/bad.jpg': 'BAD'}}}
    result = {'markdown': page['markdown']['text'], 'images': {'ocr_images/bad.jpg': 'BAD'}, 'ocrResults': [page]}
    original_source = copy.deepcopy(page['sourceTextBlocks'])
    enrich_ovis_pdf_result(result, figure_pdf())
    assert 'bad.jpg' not in result['markdown']
    assert len(result['images']) == 1
    assert page['markdown']['text'].count('![') == 1
    assert page['sourceTextBlocks'] == original_source
    snapshot = copy.deepcopy(result)
    enrich_ovis_pdf_result(result, figure_pdf())
    assert result == snapshot


def test_missing_figure_is_inserted_before_caption_on_its_page():
    from ovisocr3_pdf import enrich_ovis_pdf_result
    text = 'Body\n\nFig. 1. A complete vector diagram.\n\nAfter caption'
    page = {'pageIndex': 0, 'parsing_res_list': [], 'markdown': {'text': text, 'images': {}}}
    result = {'markdown': text, 'images': {}, 'layoutParsingResults': [page]}
    enrich_ovis_pdf_result(result, figure_pdf())
    assert result['markdown'].index('![') < result['markdown'].index('Fig. 1.')
    assert 'After caption' in result['markdown']
    assert page['parsing_res_list'] == []
    assert len(page['sourceFigureBlocks']) == 1


def test_persisted_batch_local_indices_use_one_based_source_page():
    from ovisocr3_pdf import enrich_ovis_pdf_result
    doc = fitz.open(stream=figure_pdf(), filetype='pdf')
    doc.new_page(width=600, height=800)
    pages = [{'pageIndex': 0, 'sourcePage': i + 1, 'markdown': {'text': text, 'images': {}},
              'parsing_res_list': []} for i, text in enumerate(['Fig. 1. A complete vector diagram.', 'Second page'])]
    result = {'ocrResults': pages, 'markdown': 'Fig. 1. A complete vector diagram.\n\nSecond page', 'images': {}}
    enrich_ovis_pdf_result(result, doc.tobytes())
    assert '![' in pages[0]['markdown']['text']
    assert pages[1]['markdown']['text'] == 'Second page'
    doc.close()


def test_persisted_top_level_batch_image_alias_is_replaced():
    from ovisocr3_pdf import enrich_ovis_pdf_result
    raw_key = 'ocr_images/ovisocr3_p1_image_1.jpg'
    global_key = 'ocr_images/batch_123_ovisocr3_p1_image_1.jpg'
    raw_link = f'![image]({raw_key})'
    page = {'pageIndex': 0, 'batchId': 'batch_123', 'parsing_res_list': [
        {'block_label': 'image', 'block_bbox': [510, 225, 940, 380], 'block_content': raw_link}],
        'markdown': {'text': raw_link, 'images': {raw_key: 'BAD'}}}
    result = {'markdown': f'![image]({global_key})', 'images': {global_key: 'BAD'}, 'ocrResults': [page]}
    enrich_ovis_pdf_result(result, figure_pdf())
    assert global_key not in result['images']
    assert result['markdown'].count('![') == 1
    assert 'batch_123' not in result['markdown']


def test_unmatched_model_region_is_retained_while_verified_figure_alias_is_replaced():
    from ovisocr3_pdf import enrich_ovis_pdf_result
    raw_key = 'ocr_images/ovisocr3_p1_image_1.jpg'
    head_alias = 'ocr_images/b_enhanced_page_1_bbox_0_0_999_100.jpg'
    figure_alias = 'ocr_images/b_enhanced_page_1_bbox_510_225_940_380.jpg'
    page = {'sourcePage': 1, 'pageIndex': 0, 'parsing_res_list': [
        {'block_label': 'image', 'block_bbox': [0, 0, 999, 100], 'block_content': f'![image]({raw_key})'}],
        'markdown': {'text': f'![image]({raw_key})\n\nKEEP BODY\n\nFig. 1. The diagram.', 'images': {raw_key: 'HEAD'}}}
    result = {'ocrResults': [page], 'markdown': f'![image]({head_alias})\n\nKEEP BODY\n\n![image]({figure_alias})\n\nFig. 1. The diagram.',
              'images': {head_alias: 'HEAD', figure_alias: 'PARTIAL'},
              'ovisResult': {'originalMarkdown': f'![image]({figure_alias})'}}
    original = copy.deepcopy(result['ovisResult'])
    enrich_ovis_pdf_result(result, figure_pdf())
    assert result['markdown'].count('![') == 2
    assert head_alias in result['markdown']
    assert figure_alias not in result['markdown']
    assert 'KEEP BODY' in result['markdown'] and 'KEEP BODY' in page['markdown']['text']
    assert result['ovisResult'] == original
    assert result['originalImages'][figure_alias] == 'PARTIAL'
    assert result['images'][head_alias] == 'HEAD'
    assert len(result['images']) == 2


def test_image_alt_is_safe_when_source_caption_contains_square_brackets():
    from ovisocr3_pdf import enrich_ovis_pdf_result
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.draw_rect(fitz.Rect(310, 180, 560, 300))
    page.insert_text((310, 322), 'Fig. 1. A complete diagram [baseline].')
    result = {'markdown': '', 'layoutParsingResults': [{'pageIndex': 0, 'markdown': {'text': '', 'images': {}}}]}
    enrich_ovis_pdf_result(result, doc.tobytes())
    assert '![Figure 1](' in result['markdown']
    doc.close()


def test_other_real_uncaptioned_graphic_is_preserved():
    from ovisocr3_pdf import enrich_ovis_pdf_result
    doc = fitz.open(stream=figure_pdf(), filetype='pdf')
    doc[0].draw_rect(fitz.Rect(30, 550, 180, 650))
    key = 'ocr_images/real_other.png'
    link = f'![image]({key})'
    page = {'pageIndex': 0, 'parsing_res_list': [
        {'block_label': 'image', 'block_bbox': [50, 687, 300, 813], 'block_content': link}],
        'markdown': {'text': 'Fig. 1. A complete vector diagram.\n\n' + link, 'images': {key: 'REAL'}}}
    result = {'markdown': page['markdown']['text'], 'images': {key: 'REAL'}, 'layoutParsingResults': [page]}
    enrich_ovis_pdf_result(result, doc.tobytes())
    assert result['images'][key] == 'REAL'
    assert link in result['markdown'] and result['markdown'].count('![') == 2
    doc.close()


def test_short_caption_anchors_wide_figure_in_its_right_column():
    from ovisocr3_pdf import recover_pdf_figures
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.draw_rect(fitz.Rect(310, 180, 560, 300))
    page.insert_text((310, 322), 'Fig. 1. Source diagram.')
    figures = recover_pdf_figures(doc.tobytes())
    assert len(figures) == 1
    assert figures[0]['bbox'][2] >= 933
    doc.close()


def test_html_image_aliases_are_replaced_and_deduplicated_with_markdown():
    from ovisocr3_pdf import enrich_ovis_pdf_result
    alias = 'ocr_images/b_enhanced_page_1_bbox_510_225_940_380.jpg'
    old_html = f'<img alt="legacy" src="{alias}" width="100" />'
    page = {'pageIndex': 0, 'parsing_res_list': [
        {'block_label': 'image', 'block_bbox': [510, 225, 940, 380], 'block_content': old_html}],
        'markdown': {'text': old_html + '\n\nFig. 1. Source diagram.', 'images': {alias: 'BAD'}}}
    result = {'markdown': old_html + f'\n\n![old]({alias})\n\nKEEP BODY', 'images': {alias: 'BAD'},
              'layoutParsingResults': [page], 'ovisResult': {'originalMarkdown': old_html}}
    original = copy.deepcopy(result['ovisResult'])
    enrich_ovis_pdf_result(result, figure_pdf())
    assert '<img' not in result['markdown'] and '<img' not in page['markdown']['text']
    assert result['markdown'].count('![') == 1
    assert 'enhanced_page_' not in result['markdown']
    assert 'KEEP BODY' in result['markdown']
    assert result['ovisResult'] == original
    assert len(page['parsing_res_list']) == 1
    assert page['parsing_res_list'][0]['block_content'] == old_html
    assert 'enhanced_page_' not in page['sourceFigureBlocks'][0]['block_content']


def test_rotated_pages_keep_existing_images_until_coordinate_recovery_is_supported():
    from ovisocr3_pdf import recover_pdf_figures,enrich_ovis_pdf_result
    for rotation in (90,180,270):
        doc=fitz.open(stream=figure_pdf(),filetype='pdf');doc[0].set_rotation(rotation);pdf=doc.tobytes();doc.close()
        task={'markdown':'![existing](existing.png)','images':{'existing.png':'ORIGINAL'},
              'ocrResults':[{'pageIndex':0,'parsing_res_list':[],'markdown':{'text':'![existing](existing.png)','images':{'existing.png':'ORIGINAL'}}}]}
        before=copy.deepcopy(task)
        assert recover_pdf_figures(pdf)==[]
        enrich_ovis_pdf_result(task,pdf)
        assert task['ocrResults'][0].pop('sourceRecovery')
        assert task==before


def test_figure_reference_in_body_is_not_a_caption_anchor():
    from ovisocr3_pdf import _insert_by_caption
    text='Earlier prose discusses Fig. 1 as an example.\n\nActual later paragraph.\n\nFig. 1. Source diagram.\n\nAfter diagram.'
    result=_insert_by_caption(text,{'caption':'Fig. 1. Source diagram.'},'![Figure 1](figure.png)')
    assert result.index('Actual later paragraph.') < result.index('![') < result.index('Fig. 1. Source diagram.')


def test_manual_markdown_corrections_are_not_overwritten_by_pdf_recovery():
    from ovisocr3_pdf import enrich_ovis_pdf_result
    result={'manualEditedAt':123,'markdown':'User corrected wording and intentionally removed a figure.',
            'images':{},'ocrResults':[{'pageIndex':0,'markdown':{'text':'Old model output','images':{}},'parsing_res_list':[]}]}
    before=copy.deepcopy(result)
    assert enrich_ovis_pdf_result(result,figure_pdf())==before


def test_figure_recovery_preserves_model_blocks_order_and_chart_category():
    from ovisocr3_pdf import enrich_ovis_pdf_result
    link = '![chart](model.png)'
    blocks = [
        {'block_label': 'reference_content', 'block_bbox': [50, 700, 450, 760], 'block_content': '[1] Source.'},
        {'block_label': 'chart', 'block_bbox': [510, 225, 940, 380], 'block_content': link + '\n\nChart description.'},
        {'block_label': 'header_image', 'block_bbox': [0, 0, 999, 100], 'block_content': '![logo](logo.png)'}]
    before = copy.deepcopy(blocks)
    page = {'pageIndex': 0, 'parsing_res_list': blocks,
            'markdown': {'text': '\n\n'.join(b['block_content'] for b in blocks),
                         'images': {'model.png': 'CROP', 'logo.png': 'LOGO'}}}
    task = {'markdown': page['markdown']['text'], 'images': dict(page['markdown']['images']), 'ocrResults': [page]}
    enrich_ovis_pdf_result(task, figure_pdf())
    assert page['parsing_res_list'] == before
    derived = page['sourceFigureBlocks']
    assert [b['block_label'] for b in derived] == ['reference_content', 'chart', 'header_image']
    assert derived[1]['sourceModelIndex'] == 1
    assert derived[1]['figureSource'] == 'pdf'
    assert 'Chart description.' in derived[1]['block_content']
    assert '![logo](logo.png)' in task['markdown']
    assert task['images']['logo.png'] == 'LOGO'


def test_legacy_native_fallback_restores_model_before_replacing_image_links():
    from ovisocr3_pdf import enrich_ovis_pdf_result
    link = '![chart](model.png)'
    original = link + '\n\nChart description.\n\nFig. 1. A complete vector diagram.'
    page = {'pageIndex': 0, 'sourceOrder': {'method': 'pdf-native', 'version': 1},
            'sourceOrderBlocks': [], 'originalMarkdown': original,
            'parsing_res_list': [{'block_label': 'chart', 'block_bbox': [510, 225, 940, 380], 'block_content': link}],
            'markdown': {'text': 'Legacy flattened view.', 'images': {'model.png': 'CROP'}}}
    task = {'markdown': 'Legacy flattened view.', 'sourceOrder': {'method': 'pdf-native'},
            'images': {'model.png': 'CROP'}, 'ocrResults': [page]}
    enrich_ovis_pdf_result(task, figure_pdf())
    assert 'model.png' not in task['markdown']
    assert '![Figure 1](' in task['markdown']
    assert 'Chart description.' in task['markdown']
    assert page['originalMarkdown'] == original
    assert task['markdown'] == page['markdown']['text']


@pytest.mark.parametrize('persisted', [False, True])
def test_legacy_page_restore_does_not_overwrite_completed_crosspage_merge(persisted):
    from ovisocr3_pdf import enrich_ovis_pdf_result
    with fitz.open() as doc:
        doc.new_page()
        pdf = doc.tobytes()
    page = {'pageIndex': 0, 'sourceOrder': {'method': 'pdf-native', 'version': 1},
            'originalMarkdown': 'ORIGINAL_PAGE', 'parsing_res_list': [],
            'markdown': {'text': 'Legacy view.', 'images': {}}}
    task = {'markdown': '<table><tr><td>ENHANCED_MERGED_TABLE</td></tr></table>',
            'ocrResults': [page], 'images': {}}
    enhancement = {'crossPageTables': [{'source_pages': [1, 2]}]}
    task.update({'ovisResult': {'enhancement': enhancement}} if persisted else {'enhancement': enhancement})
    before = copy.deepcopy(task)
    enrich_ovis_pdf_result(task, pdf)
    assert page.pop('sourceRecovery')
    assert task == before


def test_restored_page_markdown_resolves_saved_batch_alias_and_archived_asset():
    from ovisocr3_pdf import enrich_ovis_pdf_result
    with fitz.open() as doc:
        doc.new_page()
        pdf = doc.tobytes()
    raw_key, stored_key = 'ocr_images/raw.jpg', 'ocr_images/batch_raw.jpg'
    original = f'![image]({raw_key})'
    page = {'pageIndex': 0, 'sourceOrder': {'method': 'pdf-native'},
            'originalMarkdown': original, 'parsing_res_list': [],
            'markdown': {'text': 'Old view.', 'images': {raw_key: stored_key}}}
    task = {'markdown': 'Old view.', 'images': {}, 'ocrResults': [page],
            'ovisResult': {'originalImages': {stored_key: 'BASE64_ASSET'}}}
    enrich_ovis_pdf_result(task, pdf)
    assert task['markdown'] == f'![image]({stored_key})'
    assert task['images'][stored_key] == 'BASE64_ASSET'
    assert page['originalMarkdown'] == original


@pytest.mark.parametrize('index', ['unknown', True, None, [], 0])
def test_unbound_or_duplicate_page_cannot_overwrite_an_existing_page(index):
    from ovisocr3_pdf import enrich_ovis_pdf_result
    task = {'markdown': 'first\n\nother', 'ocrResults': [
        {'pageIndex': 0, 'markdown': 'first', 'originalMarkdown': 'first', 'sourceOrder': {'method': 'pdf-native'}},
        {'pageIndex': index, 'markdown': 'other', 'parsing_res_list': []},
    ]}
    saved = copy.deepcopy(task)
    assert enrich_ovis_pdf_result(task, figure_pdf()) == saved


def test_figure_recovery_ignores_stale_page_references_and_caption_without_clear_graphics():
    from ovisocr3_pdf import recover_pdf_figures
    assert len(recover_pdf_figures(figure_pdf(), page_indices=[-5, 0, 10, 0, None, 'x'])) == 1
    for width, intervening in [(0, False), (12, False), (180, True)]:
        with fitz.open() as doc:
            page = doc.new_page(width=600, height=800)
            if width:
                page.draw_rect(fitz.Rect(50, 60, 50 + width, 160))
            if intervening:
                page.insert_text((50, 182), 'Some intervening text.')
            page.insert_text((50, 214), 'Fig. 1. An unrelated caption.')
            assert recover_pdf_figures(doc.tobytes()) == []


def test_ambiguous_crops_do_not_discard_layout_and_missing_links_keep_caption():
    from ovisocr3_pdf import enrich_ovis_pdf_result
    block = {'block_label': 'image', 'block_bbox': [515, 225, 910, 370], 'block_content': 'Literal caption'}
    for count in (1, 2):
        page = {'pageIndex': 0, 'markdown': 'Fig. 1. A complete vector diagram.',
                'parsing_res_list': [block.copy() for _ in range(count)]}
        task = {'markdown': page['markdown'], 'ocrResults': [page]}
        enrich_ovis_pdf_result(task, figure_pdf())
        if count == 2:
            assert set(page['sourceFigureRecovery'].values()) == {'ambiguous_model_regions'}
            assert '![' not in task['markdown']
        else:
            content = page['sourceFigureBlocks'][0]['block_content']
            assert content.startswith('![') and content.endswith('Literal caption')
        assert page['parsing_res_list'][0] == block


def test_invalid_and_partial_image_markup_cannot_swallow_later_valid_links():
    from ovisocr3_pdf import _IMAGE_LINK, _overlaps, _image_key
    text = '![broken] ![empty]() <img src=""> ![valid](one.png) <img src="two.png">'
    assert [_image_key(m) for m in _IMAGE_LINK.finditer(text)] == ['one.png', 'two.png']
    assert _overlaps([None, 0, 20, 40], [20, 10, 50, 70]) is False
