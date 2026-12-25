"""Protocol regressions against the pinned Unlimited-OCR-2 model contract."""
import io
import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from PIL import Image

import unlimited_ocr_adapter as adapter


def page():
    out = io.BytesIO()
    Image.new("RGB", (32, 32), "white").save(out, "PNG")
    return out.getvalue()


def test_sglang_page_markers_and_page_guards():
    with patch.object(adapter, "get_no_repeat_processor_str", return_value="processor"):
        payload = adapter.build_sglang_payload([page(), page()], 0)
    content = payload["messages"][0]["content"]
    assert content[-1] == {"type": "text", "text": "<PAGE><image><PAGE><image>Multi page parsing."}
    assert all(item["type"] == "image_url" for item in content[:-1])
    assert payload["images_config"]["crop_mode"] is False
    assert payload["custom_params"]["page_token_id"] == 128827
    assert payload["custom_params"]["eos_token_id"] == 1
    assert payload["custom_params"]["max_page_tokens"] == 20000


def test_single_page_prompt_includes_page_boundary():
    payload = adapter.build_sglang_payload([page()], 1)
    assert payload["messages"][0]["content"][-1]["text"] == "<PAGE><image>Multi page parsing."
    assert payload["images_config"]["crop_mode"] is True


def test_transformers_single_page_uses_trained_prompt_and_output_budget():
    model = SimpleNamespace(infer=MagicMock(return_value="<PAGE>Hello"))
    with patch.object(adapter, "cleanup_torch_accelerator_cache"):
        text, _ = adapter.run_transformers_inference_sync(None, model, [page()], 1)
    assert text == "<PAGE>Hello"
    args = model.infer.call_args.kwargs
    assert args["prompt"] == "Multi page parsing."
    assert args["max_new_tokens"] == adapter.MAX_TOKENS
    assert args["max_length"] > args["max_new_tokens"]


def test_transformers_multi_page_retains_input_page_order():
    model = SimpleNamespace(infer_multi=MagicMock(return_value=("<PAGE>A<PAGE>B", 6)))
    with patch.object(adapter, "cleanup_torch_accelerator_cache"):
        text, config = adapter.run_transformers_inference_sync(None, model, [page(), page()], 0)
    assert text == "<PAGE>A<PAGE>B"
    args = model.infer_multi.call_args.kwargs
    assert args["prompt"] == "Multi page parsing."
    assert args["max_new_tokens"] == adapter.MAX_TOKENS
    assert len(args["image_files"]) == 2
    assert config['output_tokens'] == 6


def test_official_multi_page_context_exhaustion_is_not_a_success():
    # infer_multi drops finish_reason and exposes only the token count. The
    # context can fill up well before max_new_tokens with a long prompt.
    model = SimpleNamespace(
        _uocr_generate=MagicMock(),
        infer=MagicMock(return_value={
            "text": "<PAGE>A<PAGE>partial", "token_ids": [1, 2, 3], "finish_reason": "length",
        }),
        infer_multi=MagicMock(return_value=("<PAGE>A<PAGE>partial", 3)),
    )
    with patch.object(adapter, "cleanup_torch_accelerator_cache"):
        text, config = adapter.run_transformers_inference_sync(None, model, [page(), page()], 0)
    with pytest.raises(HTTPException) as failure:
        adapter.build_adapter_response(text, 2, 0, config)
    assert failure.value.status_code == 502
    args = model.infer.call_args.kwargs
    assert args["return_dict"] is True and args["crop_mode"] is False
    assert len(args["image_file"]) == 2
    assert args["max_new_tokens"] == adapter.MAX_TOKENS


def test_ocr2_preserves_native_mask_on_non_cuda_device():
    class Mask:
        def __init__(self, name):
            self.name = name

        def __getitem__(self, index):
            return Mask(f"{self.name}[{index}]")

        def unsqueeze(self, axis):
            return Mask(f"{self.name} expanded {axis}")

        def cuda(self):
            raise AssertionError("CUDA must not be initialized for an MPS input")

    model = SimpleNamespace(model=MagicMock(), _uocr_generate=MagicMock())
    with patch.object(adapter, "MODEL_REVISION", adapter.DEFAULT_MODEL_REVISIONS["baidu/Unlimited-OCR-2"]):
        adapter.configure_ocr2_inputs(model, "mps", "fp32")
    prefill = model.model.register_forward_pre_hook.call_args.args[0]
    mask = Mask("mask")
    _, inputs = prefill(model.model, (), {"images": [(MagicMock(), MagicMock(), None)], "images_seq_mask": mask})
    # Exact indexing path in the pinned custom model.
    assert inputs["images_seq_mask"][0].unsqueeze(-1).cuda().name == "mask[0] expanded -1"
    assert type(mask) is Mask


def test_page_markers_override_coordinate_heuristics_and_stay_out_of_markdown():
    raw = "<PAGE><|det|>text [0, 0, 100, 100]<|/det|>First<PAGE><|det|>text [0, 200, 100, 300]<|/det|>Second"
    response = adapter.build_adapter_response(raw, 2, 0, {}, [page(), page()])
    assert "<PAGE>" not in response["markdown"]
    pages = response["layoutParsingResults"]
    assert pages[0]["parsing_res_list"][0]["block_content"] == "First"
    assert pages[1]["parsing_res_list"][0]["block_content"] == "Second"


def test_plain_output_is_distributed_by_explicit_page_markers():
    response = adapter.build_adapter_response("<PAGE>First<PAGE>Second", 2, 0, {}, [page(), page()])
    assert [p["markdown"]["text"] for p in response["layoutParsingResults"]] == ["First", "Second"]


def test_stream_stdout_preserves_first_page_marker_on_its_own_line():
    raw = "INFO: preparing\n<PAGE>\n<|det|>text [0,0,100,100]<|/det|>First\n<PAGE>\n<|det|>image [0,200,100,300]<|/det|>Second"
    captured = adapter.extract_layout_text_from_transformers_stdout(raw)
    blocks = adapter.parse_layout_blocks(captured)
    adapter.assign_block_pages(blocks, 2)
    assert [b["page_index"] for b in blocks] == [0, 1]


def test_compose_and_controller_use_the_same_ocr2_runtime_contract():
    import pytest
    if not shutil.which("docker"):
        pytest.skip("Docker CLI unavailable")
    root = Path(__file__).resolve().parents[1]
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PANDOCR_", "UNLIMITED_OCR_"))}
    env["PANDOCR_MODEL_CONTROLLER_TOKEN"] = "test-token"
    config = json.loads(subprocess.check_output(
        ["docker", "compose", "--env-file", str(root / "env.docker"), "--profile", "unlimited-ocr", "config", "--format", "json"],
        cwd=root, env=env, text=True,
    ).replace("$$", "$"))["services"]  # Compose escapes it in what it prints.
    controller_env = {**env, **config["pandocr-controller"]["environment"]}
    code = (
        "import json,server; print(json.dumps({name:server.container_payload_for(name,host_root='/workspace',network_name='test') "
        "for name in ['unlimited-ocr-api','unlimited-ocr-sglang']}))"
    )
    dynamic = json.loads(subprocess.check_output([sys.executable, "-c", code], cwd=root, env=controller_env, text=True))
    assert dynamic["unlimited-ocr-sglang"]["Cmd"] == config["unlimited-ocr-sglang"]["command"]
    sg_env = dict(v.split("=", 1) for v in dynamic["unlimited-ocr-sglang"]["Env"])
    for key in ['SGLANG_UOCR_GRAPH_METADATA_REFRESH', 'SGLANG_UOCR_GRAPH_METADATA_INPUTS']:
        assert sg_env[key] == config['unlimited-ocr-sglang']['environment'][key] == '1'
    assert sg_env['SGLANG_ENABLE_HEALTH_ENDPOINT_GENERATION'] == '0'
    command = dynamic['unlimited-ocr-sglang']['Cmd']
    assert command[:2] == ["sh", "-c"] and command[2].endswith('exec python3 -m sglang.launch_server "$@"')
    assert '--disable-cuda-graph' not in command
    assert command[command.index('--cuda-graph-max-bs-decode') + 1] == '2'
    assert command[command.index('--max-running-requests') + 1] == '2'
    assert command[command.index('--context-length') + 1] == '32768'
    assert command[command.index('--mem-fraction-static') + 1] == '0.65'
    assert '/ready' in dynamic['unlimited-ocr-sglang']['Healthcheck']['Test'][-1]
    api_env = dict(v.split("=", 1) for v in dynamic["unlimited-ocr-api"]["Env"])
    for key in ["UNLIMITED_OCR_MODEL_NAME", "UNLIMITED_OCR_MODEL_REVISION", "UNLIMITED_OCR_SERVED_MODEL_NAME", "UNLIMITED_OCR_CONTEXT_LENGTH", "UNLIMITED_OCR_MAX_TOKENS", "UNLIMITED_OCR_SGLANG_MAX_TOKENS", "UNLIMITED_OCR_PDF_MAX_DIMENSION"]:
        assert api_env[key] == config["unlimited-ocr-api"]["environment"][key]


def test_request_failure_does_not_poison_loaded_model_health():
    with patch.object(adapter, "TRANSFORMERS_MODEL_ERROR", None), patch.object(adapter, "TRANSFORMERS_MODEL", object()):
        assert adapter.transformers_error_detail(ValueError("invalid image")) == "invalid image"
        assert adapter.TRANSFORMERS_MODEL_ERROR is None


def test_ocr2_does_not_reuse_first_generation_dependency_images():
    import server
    assert server.docker_image_name_for('unlimited-ocr-api') == 'pandocr-unlimited-ocr2-transformers:hf5.27.1'
    assert server.docker_image_name_for('unlimited-ocr-sglang') == 'pandocr-unlimited-ocr2-sglang:latest'


def test_second_generation_block_tokens_render_and_keep_page_coordinates():
    raw = '<PAGE><BLOCK>title<LEVEL1>[10, 20, 900, 80]<FORK><CHILD>ALPHA 中文<PAGE><BLOCK>text[20, 30, 800, 90]<FORK><CHILD>BETA 第二页'
    rendered, images = adapter.render_unlimited_ocr_document(raw)
    assert 'ALPHA 中文' in rendered and 'BETA 第二页' in rendered
    assert all(token not in rendered for token in ['<BLOCK>', '<FORK>', '<CHILD>', '<LEVEL1>', '[10,'])
    pages = adapter.build_layout_parsing_results(raw, rendered, images, 2, 0, {})
    assert pages[0]['parsing_res_list'][0]['block_bbox'] == [10, 20, 900, 80]
    assert pages[1]['parsing_res_list'][0]['block_content'] == 'BETA 第二页'


def test_second_generation_image_block_without_body_keeps_crop():
    raw = '<PAGE><BLOCK>text[10, 10, 900, 50]<CHILD>Hello<BLOCK>image[20, 100, 600, 700]'
    blocks = adapter.parse_layout_blocks(raw)
    assert [block['label'] for block in blocks] == ['text', 'image']
    rendered, images = adapter.render_unlimited_ocr_document(raw, [page()])
    assert len(images) == 1 and '![' in rendered
    assert 'image[' not in rendered


def test_controller_recovers_windows_host_root_when_running_on_linux():
    import server
    mounts = {'Mounts': [{'Destination': '/app/static', 'Source': r'D:\paddleocr-vl-webui\static'}]}
    with patch.object(server, 'docker_inspect_self', AsyncMock(return_value=mounts)):
        assert asyncio.run(server.docker_host_repo_root()) == 'D:/paddleocr-vl-webui'


def test_incomplete_block_coordinates_are_not_rendered_as_document_text():
    raw = '<PAGE><BLOCK>text[1,2,900,100]<FORK>Hello<BLOCK>title<LEVEL1>[68, 67, 67,'
    rendered, _ = adapter.render_streaming_markdown(raw)
    assert rendered == 'Hello'


def test_runaway_block_coordinate_loop_triggers_guard_before_rendering():
    raw = '<PAGE><BLOCK>title<LEVEL1>[68,' + '100,' * 24
    assert adapter.detect_unlimited_structural_artifacts(raw) == 'layout coordinate loop'


def test_sglang_polling_checks_readiness_without_generating_tokens():
    client = AsyncMock()
    client.get.return_value = SimpleNamespace(status_code=200)
    client.__aenter__.return_value = client
    with patch.object(adapter.httpx, 'AsyncClient', return_value=client):
        assert asyncio.run(adapter.sglang_health_status())['ready']
    client.get.assert_awaited_once_with(f'{adapter.SGLANG_URL}/ready')


def test_large_scanned_multi_page_pdf_is_rasterized_at_bounded_resolution():
    import fitz
    with fitz.open() as document:
        for _ in range(5):
            document.new_page(width=1293.33, height=1856)
        pdf = document.tobytes()
    images = adapter.pdf_to_png_pages(pdf, 300)
    assert len(images) == 5
    for encoded in images:
        with Image.open(io.BytesIO(encoded)) as image:
            assert max(image.size) <= 2048


def test_sglang_stream_reports_usage_and_rejects_truncated_document():
    import pytest
    from fastapi import HTTPException
    async def lines():
        yield 'data: ' + json.dumps({'choices':[{'delta':{'content':'<PAGE>Partial'}}]})
        yield 'data: ' + json.dumps({'choices':[{'delta':{},'finish_reason':'length'}], 'usage':{'completion_tokens':32}})
        yield 'data: [DONE]'
    metadata = {}
    with pytest.raises(HTTPException, match='token budget'):
        asyncio.run(adapter.collect_streaming_response(SimpleNamespace(aiter_lines=lines), metadata))
    assert metadata['output_tokens'] == 32
    assert metadata['finish_reason'] == 'length'


def test_remote_web_routes_ocr_to_controller_selected_backend_after_switch():
    import server
    with patch.object(server, 'MODEL_CONTROL_MODE', 'remote'), patch.object(
        server, 'unlimited_ocr_runtime_backend', 'transformers'
    ), patch.object(server, 'controller_api_request', AsyncMock(return_value={'backend':'sglang'})):
        payload = asyncio.run(server.build_managed_unlimited_ocr_payload(server.OCRRequest(image='a'), 'YQ==', 1))
    assert payload['backend'] == 'sglang'


def test_selected_physical_gpu_is_not_masked_twice_inside_sglang_container():
    import server
    with patch.object(server, 'PANDOCR_GPU_DEVICE_ID', '3'):
        payload=server.container_payload_for('unlimited-ocr-sglang',host_root='/workspace',network_name='test')
    assert payload['HostConfig']['DeviceRequests'][0]['DeviceIDs'] == ['3']
    env=dict(entry.split('=',1) for entry in payload['Env'])
    assert env['CUDA_VISIBLE_DEVICES']=='0'


def test_cancelled_model_load_does_not_start_a_second_weight_copy():
    async def scenario():
        started = asyncio.Event()
        release = asyncio.Event()
        calls = 0
        async def slow_load(*_args):
            nonlocal calls
            calls += 1
            started.set()
            await release.wait()
            return 'tokenizer', 'model'
        with patch.object(adapter, 'TRANSFORMERS_MODEL', None), patch.object(
            adapter, 'TRANSFORMERS_TOKENIZER', None
        ), patch.object(adapter, 'TRANSFORMERS_MODEL_LOCK', asyncio.Lock()), patch.object(
            adapter.asyncio, 'to_thread', side_effect=slow_load
        ):
            first = asyncio.create_task(adapter.get_transformers_components())
            await started.wait()
            first.cancel()
            try: await first
            except asyncio.CancelledError: pass
            second = asyncio.create_task(adapter.get_transformers_components())
            await asyncio.sleep(0)
            release.set()
            assert await second == ('tokenizer', 'model')
            assert calls == 1
    asyncio.run(scenario())


def test_multi_page_result_cannot_succeed_with_missing_page_markers():
    import pytest
    from fastapi import HTTPException
    with pytest.raises(HTTPException, match='page boundaries'):
        adapter.build_adapter_response('<PAGE>Only the first page', 2, 0, {})


def test_unload_cannot_overtake_inference_waiting_for_model_load():
    async def scenario():
        started, release = asyncio.Event(), asyncio.Event()
        order = []
        async def components():
            started.set()
            await release.wait()
            return 'tokenizer', 'model'
        async def worker(*_args):
            order.append('inference')
            return 'text', {}
        with patch.object(adapter, 'TRANSFORMERS_INFERENCE_LOCK', asyncio.Lock()), patch.object(
            adapter, 'TRANSFORMERS_MODEL_LOCK', asyncio.Lock()
        ), patch.object(adapter, 'TRANSFORMERS_LOAD_TASK', None), patch.object(
            adapter, 'get_transformers_components', side_effect=components
        ), patch.object(adapter.asyncio, 'to_thread', side_effect=worker), patch.object(
            adapter, 'cleanup_torch_accelerator_cache', side_effect=lambda:order.append('unload')
        ):
            inference=asyncio.create_task(adapter.generate_transformers_markdown([page()],1))
            await started.wait()
            unload=asyncio.create_task(adapter.unload_transformers_components())
            await asyncio.sleep(0)
            release.set()
            await asyncio.gather(inference,unload)
            assert order == ['inference','unload']
    asyncio.run(scenario())


def test_closing_transformers_stream_stops_worker_before_releasing_gpu_lock():
    import threading
    import time
    async def scenario():
        test_stop, finished = threading.Event(), threading.Event()
        def inference(_tokenizer, _model, _pages, _file_type, writer):
            try:
                writer.write('<PAGE><BLOCK>text[1,1,900,100]<FORK>' + 'recognition progress ' * 3 + '\n')
                while not test_stop.is_set():
                    writer.write('More text ')
                    time.sleep(.002)
                return '<PAGE>Done', {}
            finally:
                finished.set()
        with patch.object(adapter, 'TRANSFORMERS_INFERENCE_LOCK', asyncio.Lock()), patch.object(
            adapter, 'get_transformers_components', AsyncMock(return_value=('t','m'))
        ), patch.object(adapter, 'run_transformers_inference_sync', side_effect=inference):
            generator=adapter.stream_transformers_adapter_events([page()],1)
            try:
                while (await anext(generator))['type'] != 'progress':
                    pass
                await generator.aclose()
                assert finished.is_set(), 'stream close must join its GPU worker'
                assert not adapter.TRANSFORMERS_INFERENCE_LOCK.locked()
            finally:
                test_stop.set()
                await asyncio.to_thread(finished.wait, 1)
    asyncio.run(scenario())


def test_stream_guard_does_not_rescan_the_document_for_every_token():
    async def lines():
        for _ in range(330):
            yield 'data: ' + json.dumps({'choices':[{'delta':{'content':'x'}}]})
        yield 'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}'
        yield 'data: [DONE]'
    with patch.object(adapter, 'detect_degenerate_repetition', return_value=None) as inspect:
        text=asyncio.run(adapter.collect_streaming_response(SimpleNamespace(aiter_lines=lines)))
    assert text == 'x' * 330
    assert inspect.call_count <= 4


def sse(text='', reason=None, **event):
    return 'data: ' + json.dumps({'choices':[{'delta':{'content':text},'finish_reason':reason}], **event})


def response(*lines):
    async def aiter_lines():
        for line in lines:
            yield line
    return SimpleNamespace(aiter_lines=aiter_lines, status_code=200)


@pytest.mark.parametrize('lines, message', [
    ([sse('half a document')], 'connection was closed'),
    ([sse('half a document'), 'data: [DONE]'], 'connection was closed'),
    ([sse('half', 'abort')], 'abort'),
    ([sse('half'), 'data: {"error":{"message":"CUDA out of memory","code":500}}', 'data: [DONE]'], 'CUDA out of memory'),
    ([sse('half', 'length')], 'token budget'),
    ([sse('half', 'stop'), 'data: {"choices":[],"usage":{"completion_tokens":20000}}'], 'token budget'),
])
def test_broken_sglang_answers_are_never_complete_documents(lines, message):
    from fastapi import HTTPException
    with pytest.raises(HTTPException, match=message):
        asyncio.run(adapter.collect_streaming_response(response(*lines)))
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    client.stream.return_value.__aenter__ = AsyncMock(return_value=response(*lines))
    client.stream.return_value.__aexit__ = AsyncMock(return_value=False)

    async def events():
        return [event async for event in adapter.stream_adapter_events([page()], 1, 'sglang')]
    with patch.object(adapter.httpx, 'AsyncClient', return_value=client):
        last = asyncio.run(events())[-1]
    assert last['type'] == 'error' and message in last['detail']


REPEATED_BUT_GOOD = {
    'questionnaire': ''.join(f'<|det|>text [80, {n}, 900, {n + 9}]<|/det|>{n}. Question number {n} of the survey?\n'
                             'A. Strongly agree  B. Agree  C. Neutral  D. Disagree\n' for n in range(1, 41)),
    'form lines': '□ 是  □ 否  □ 不适用（请在下方说明原因并签字确认）\n' * 15,
    'chinese blocks': ''.join(f'<|det|>text [120, {n * 40}, 880, {n * 40 + 30}]<|/det|>{line}\n' for n, line in enumerate(
        ['甲方应当按照合同约定支付款项。', '乙方负责提供全部技术资料。', '双方应当保守商业秘密。', '本合同自签字之日起生效。'] * 5)),
    'equal cells': '<table>' + '<tr><td>Not applicable</td><td>Not applicable</td><td>Does not apply</td></tr>' * 40 + '</table>',
    'long table': '<table>' + ''.join(f'<tr><td>{n}</td><td>Not applicable</td></tr>' for n in range(400)),
    'blanks': '1. The capital of France is $\\underline{\\quad \\quad \\quad \\quad \\quad \\quad \\quad}$.\n' * 5,
    'contents': 'Introduction ' + '. ' * 200 + '1\n' + 'Methods ' + '. ' * 200 + '9\n',
    'algorithm': '<|det|>algorithm [10, 10, 900, 900]<|/det|>' + ''.join(
        f'{n}: if x[{n}] > {n * 7} then y{n} = f{n}(x)\n{n}: end if\n{n}: end while\n' for n in range(1, 150)),
}


@pytest.mark.parametrize('name', REPEATED_BUT_GOOD)
def test_ordinary_repetition_is_not_a_decoder_loop(name):
    text = REPEATED_BUT_GOOD[name]
    for end in range(256, len(text) + 256, 256):
        assert adapter.detect_degenerate_repetition(text[:end]) is None, text[max(0, end - 80):end]


@pytest.mark.parametrize('text', [
    '第一段正文。' + '模型一直重复这句话，' * 60,
    'Some text. ' + 'the same phrase again and ' * 60,
    '<|det|>text [1,2,3,4]<|/det|>' + ''.join(f'<|det|>text [1,{n},3,4]<|/det|>重复的内容块\n' for n in range(80)),
    ' '.join(f'attention weight normalization {n}' for n in range(60)),
    '<table>' + '<tr><td>hallucinated value</td></tr>' * 200,
])
def test_decoder_loops_are_found_in_every_script(text):
    assert adapter.detect_degenerate_repetition(text)


def test_transformers_generation_is_stopped_by_the_same_guard():
    writer = adapter.QueueTextWriter()
    with pytest.raises(adapter.DegenerateGenerationError):
        for _ in range(400):
            writer.write('模型一直重复这句话，')
    assert len(writer.text()) < 2000
    writer.reset()
    assert writer.write('ok') == 2 and writer.text() == 'ok'


def test_a_page_that_reached_its_limit_is_incomplete():
    with patch.object(adapter, 'MAX_PAGE_TOKENS', 3):
        assert adapter.page_limit_reached([1, 2, adapter.PAGE_TOKEN_ID, 5, 6, 7])
        assert not adapter.page_limit_reached([1, 2, adapter.PAGE_TOKEN_ID, 5, 6])
        assert not adapter.page_limit_reached(None)


def test_memory_retry_starts_over_and_is_reported():
    attempts = []

    class Model:
        def infer(self, *_args, **options):
            attempts.append(options['base_size'])
            print('partial text of the attempt')
            if len(attempts) == 1:
                raise RuntimeError('MPS backend out of memory')
            return {'text': 'page text', 'finish_reason': 'stop'}

    writer = adapter.QueueTextWriter()
    with patch.object(adapter, 'TRANSFORMERS_RUNTIME', {'device': 'mps'}):
        text, config = adapter.run_transformers_inference_sync(None, Model(), [page()], 1, writer)
    assert text == 'page text' and len(attempts) == 2
    assert writer.text().count('partial text') == 1
    result = adapter.build_adapter_response(text, 1, 1, config)
    assert result['layoutParsingResults'][0]['warnings'][0]['code'] == 'reduced-resolution'
    attempts.clear()
    with patch.object(adapter, 'TRANSFORMERS_RUNTIME', {'device': 'cuda'}), pytest.raises(RuntimeError):
        adapter.run_transformers_inference_sync(None, Model(), [page()], 1, writer)
    assert len(attempts) == 1


def test_failed_preload_is_reported_at_once():
    from fastapi.testclient import TestClient
    with patch.object(adapter, 'get_transformers_components', AsyncMock(side_effect=OSError('weights are missing'))):
        answer = TestClient(adapter.app).post('/backend/transformers/preload')
    assert answer.status_code == 503 and 'weights are missing' in answer.json()['detail']


def test_a_full_batch_of_pages_fits_the_pixel_limit():
    import fitz
    with fitz.open() as doc:
        for _ in range(4):
            doc.new_page(width=595, height=842)
        content = doc.tobytes()
    with patch.object(adapter, 'MAX_RENDER_PIXELS', 4 * 1000 * 1200):
        pages, _ = adapter.prepare_image_pages_and_texts(content, 0, 300)
        sizes = [Image.open(io.BytesIO(data)).size for data in pages]
    assert len(sizes) == 4 and sum(w * h for w, h in sizes) <= 4 * 1000 * 1200
    assert all(max(size) >= 1024 for size in sizes)


def test_repeated_previews_crop_a_figure_once():
    raw = '<|det|>image [100,100,500,500]<|/det|>'
    pages = adapter.PageRasters([page()])
    with patch.object(adapter, '_crop_page', wraps=adapter._crop_page) as crop:
        first = adapter.render_streaming_markdown(raw, pages)
        assert adapter.render_streaming_markdown(raw + '<|det|>text [1,1,9,9]<|/det|>more', pages)[1] == first[1]
    assert first[1] and crop.call_count == 1


def test_repeated_sync_cancellation_keeps_lock_until_gpu_worker_exits():
    import threading
    import pytest
    async def scenario():
        started, release, finished = threading.Event(), threading.Event(), threading.Event()
        def worker(*_args):
            started.set()
            try:
                release.wait(3)
                return 'text', {}
            finally: finished.set()
        with patch.object(adapter, 'TRANSFORMERS_INFERENCE_LOCK', asyncio.Lock()), patch.object(
            adapter, 'get_transformers_components', AsyncMock(return_value=('t','m'))
        ), patch.object(adapter, 'run_transformers_inference_sync', side_effect=worker):
            task=asyncio.create_task(adapter.generate_transformers_markdown([page()],1))
            try:
                while not started.is_set(): await asyncio.sleep(.001)
                task.cancel(); await asyncio.sleep(0)
                task.cancel(); await asyncio.sleep(0)
                assert adapter.TRANSFORMERS_INFERENCE_LOCK.locked()
            finally:
                release.set()
                with pytest.raises(asyncio.CancelledError): await task
                await asyncio.to_thread(finished.wait, 1)
            assert finished.is_set()
            assert not adapter.TRANSFORMERS_INFERENCE_LOCK.locked()
    asyncio.run(scenario())


def test_cancelled_stream_keeps_gpu_lock_inside_anyio_cancel_scope():
    import anyio
    import threading
    async def scenario():
        release, finished = threading.Event(), threading.Event()
        seen = asyncio.Event()
        def worker(_t, _m, _pages, _kind, writer):
            try:
                writer.write('<PAGE><BLOCK>text[1,1,900,100]<FORK>' + 'progress text ' * 5 + '\n')
                release.wait(3)
                return '<PAGE>done', {}
            finally: finished.set()
        async def consume():
            async for event in adapter.stream_transformers_adapter_events([page()],1):
                if event['type']=='progress': seen.set()
        with patch.object(adapter, 'TRANSFORMERS_INFERENCE_LOCK', asyncio.Lock()), patch.object(
            adapter, 'get_transformers_components', AsyncMock(return_value=('t','m'))
        ), patch.object(adapter, 'run_transformers_inference_sync', side_effect=worker):
            try:
                async with anyio.create_task_group() as group:
                    group.start_soon(consume)
                    await seen.wait()
                    group.cancel_scope.cancel()
                    with anyio.CancelScope(shield=True):
                        await anyio.sleep(.02)
                        assert adapter.TRANSFORMERS_INFERENCE_LOCK.locked()
                        release.set()
            finally: release.set()
            assert finished.is_set()
            assert not adapter.TRANSFORMERS_INFERENCE_LOCK.locked()
    asyncio.run(scenario())

@pytest.mark.parametrize("failure", ["", "import", "weights", "incomplete"])
def test_pinned_ocr2_transformers5_preserves_rotary_buffers_and_restores_imports(monkeypatch, failure):
    """V5 meta loading used to discard OCR-2's page positions and decode junk."""
    revision = adapter.DEFAULT_MODEL_REVISIONS["baidu/Unlimited-OCR-2"]
    monkeypatch.setattr(adapter, "MODEL_REVISION", revision)
    monkeypatch.setattr(adapter, "MODEL_NAME", "baidu/Unlimited-OCR-2")
    monkeypatch.setattr(adapter, "memory_for_whole_files", lambda: failure is None)
    utils = SimpleNamespace()
    if failure == "weights":
        utils.is_torch_fx_available = bool
    original_utils = vars(utils).copy()

    class Device:
        def __init__(self, kind):
            self.type = kind

    class ConfigBase:
        def __init__(self, **kw):
            self.positions = kw["max_position_embeddings"]

        @classmethod
        def from_pretrained(cls, repo, *, revision):
            assert repo == adapter.MODEL_NAME and revision == adapter.MODEL_REVISION
            return cls(max_position_embeddings=131072)

    class GeneratedConfig(ConfigBase):
        def __init__(self, **kw):
            raise AssertionError("Generated config dropped the parent initializer")

    def yarn(cfg, device):
        assert device == "cpu"
        if cfg == "unrelated":
            return 4
        return cfg.rope_parameters["rope_theta"] / cfg.rope_parameters["factor"]

    functions = {"yarn": yarn}

    class Model:
        config_class = GeneratedConfig

        @classmethod
        def get_init_context(cls, *args, **kwargs):
            return ["dtype", Device("meta"), Device("cpu")]

        @classmethod
        def from_pretrained(cls, repo, *, revision, config, dtype, use_safetensors, **kwargs):
            assert config.positions == 131072
            assert dtype == "fp16" and use_safetensors
            assert kwargs.get("disable_mmap", False) is (failure is None)
            assert repo == adapter.MODEL_NAME and revision == adapter.MODEL_REVISION
            assert [getattr(c, "type", c) for c in cls.get_init_context()] == ["no_init", "dtype", "cpu"]
            rope = SimpleNamespace(rope_theta=10000, rope_scaling={"factor": 4},
                                   head_dim=128, hidden_size=128, max_position_embeddings=131072,
                                   num_attention_heads=1)
            assert functions["yarn"](rope, "cpu") == 2500
            assert functions["yarn"]("unrelated", "cpu") == 4
            value = cls()
            value._move_missing_keys_from_meta_to_device({"embed"} if failure == "incomplete" else set())
            if failure == "weights":
                raise RuntimeError("malformed weights")
            return value

    def resolve(symbol, repo, *, revision):
        assert symbol == "modeling_unlimitedocr.UnlimitedOCRForCausalLM"
        assert repo == adapter.MODEL_NAME and revision == adapter.MODEL_REVISION
        assert callable(utils.is_torch_fx_available)
        if failure == "import":
            raise RuntimeError("import failed")
        return Model

    tokenizer = MagicMock(return_value="tokenizer")
    hf = SimpleNamespace(
        __version__="5.27.1",
        AutoTokenizer=SimpleNamespace(from_pretrained=tokenizer),
        initialization=SimpleNamespace(no_init_weights=lambda: "no_init"),
    )
    for name, module in {
        "transformers": hf,
        "transformers.utils": SimpleNamespace(import_utils=utils),
        "transformers.modeling_rope_utils": SimpleNamespace(ROPE_INIT_FUNCTIONS=functions),
        "transformers.dynamic_module_utils": SimpleNamespace(get_class_from_dynamic_module=resolve),
        "torch": SimpleNamespace(device=Device),
    }.items():
        monkeypatch.setitem(sys.modules, name, module)
    if failure:
        with pytest.raises(RuntimeError, match={"import": "import failed", "weights": "malformed weights",
                                                "incomplete": "missing"}[failure]):
            adapter.load_ocr2_transformers("fp16")
    else:
        tok, model = adapter.load_ocr2_transformers("fp16")
        assert tok == "tokenizer" and isinstance(model, Model)
        assert tokenizer.call_args.kwargs["revision"] == revision
        assert tokenizer.call_args.kwargs["config"].positions == 131072
    assert vars(utils) == original_utils
    assert functions == {"yarn": yarn}


def test_custom_ocr_model_does_not_use_the_official_v5_shim(monkeypatch):
    hf = SimpleNamespace(
        __version__="5.27.1",
        AutoTokenizer=SimpleNamespace(from_pretrained=MagicMock(return_value="tokenizer")),
        AutoModel=SimpleNamespace(from_pretrained=MagicMock(return_value="model")),
    )
    monkeypatch.setitem(sys.modules, "transformers", hf)
    monkeypatch.setattr(adapter, "MODEL_REVISION", "custom")
    assert adapter.load_ocr2_transformers("float32") == ("tokenizer", "model")
    assert hf.AutoModel.from_pretrained.call_args.kwargs["revision"] == "custom"

def test_a_model_that_cannot_read_a_page_is_not_ready(monkeypatch):
    """Without a C compiler the weights loaded, the service was ready and every page failed."""
    model = MagicMock()
    model.eval.return_value = model.cuda.return_value = model
    model.infer.side_effect = RuntimeError("Failed to find C compiler.")
    monkeypatch.setitem(sys.modules, "torch", MagicMock())
    monkeypatch.setattr(adapter, "select_transformers_device", lambda _torch: "cuda")
    monkeypatch.setattr(adapter, "select_transformers_dtype", lambda *_: "torch.bfloat16")
    monkeypatch.setattr(adapter, "configure_ocr2_inputs", lambda *_: None)
    monkeypatch.setattr(adapter, "load_ocr2_transformers", lambda _dtype: ("tokenizer", model))
    for name in ("TRANSFORMERS_TOKENIZER", "TRANSFORMERS_MODEL", "TRANSFORMERS_LOAD_TASK", "TRANSFORMERS_MODEL_ERROR"):
        monkeypatch.setattr(adapter, name, None)
    monkeypatch.setattr(adapter, "TRANSFORMERS_MODEL_LOCK", asyncio.Lock())
    with pytest.raises(HTTPException) as failed:
        asyncio.run(adapter.preload_transformers_components(force=True))
    assert failed.value.status_code == 503 and "C compiler" in failed.value.detail
    assert adapter.TRANSFORMERS_MODEL is None and "C compiler" in adapter.TRANSFORMERS_MODEL_ERROR


@pytest.mark.parametrize("meminfo, whole", [
    ("MemTotal: 32000000 kB\nMemAvailable:   20000000 kB\n", True),
    ("MemTotal: 32000000 kB\nMemAvailable:    9000000 kB\n", False),
    ("MemTotal: 32000000 kB\n", False),
    (None, False),
])
def test_weights_are_read_in_one_go_only_with_enough_memory(monkeypatch, meminfo, whole):
    def read_text(_path):
        if meminfo is None:
            raise FileNotFoundError
        return meminfo

    monkeypatch.setattr(adapter.Path, "read_text", read_text)
    assert adapter.memory_for_whole_files() is whole


def test_structured_document_keeps_page_markdown_images_and_raw_text_local():
    first = "<PAGE><BLOCK>title<LEVEL1>[20,20,800,80]<FORK>Inventory\n<BLOCK>table[20,80,800,950]<FORK>Alpha"
    second = "<PAGE><BLOCK>append_table[20,80,800,700]<FORK>Gamma\n<BLOCK>image[100,750,990,990]"
    with patch.object(adapter, "crop_block_image", wraps=adapter.crop_block_image) as crop:
        result = adapter.build_adapter_response(first + second, 2, 0, {}, [page(), page()])
    one, two = result['layoutParsingResults']
    assert one['markdown'] == {"text": "# Inventory\n\nAlpha", "images": {}}
    assert one['metadata']['rawMarkdown'] == first and two['metadata']['rawMarkdown'] == second
    assert two['markdown']['text'].startswith("Gamma\n\n![image](ocr_images/unlimited_p2_")
    assert two['markdown']['images'] == result['images'] and len(result['images']) == 1
    assert result['markdown'] == one['markdown']['text'] + "\n\n" + two['markdown']['text']
    assert crop.call_count == 1


def test_structured_and_plain_pages_never_swallow_an_adjacent_page():
    raw = ("<PAGE><BLOCK>text[1,2,3,4]<FORK>First<PAGE>Second<PAGE>"
           "<PAGE><BLOCK>title[2,3,5,6]<FORK>Last")
    result = adapter.build_adapter_response(raw, 4, 0, {})
    pages = result["layoutParsingResults"]
    assert [p["markdown"]["text"] for p in pages] == ["First", "Second", "", "# Last"]
    assert pages[0]['parsing_res_list'][0]['block_content'] == 'First'
    assert pages[2]['parsing_res_list'] == []
    assert result["markdown"] == "First\n\nSecond\n\n# Last"
    assert "".join(p["metadata"]["rawMarkdown"] for p in pages) == raw


def test_legacy_inferred_page_markdown_preserves_source_order_without_duplicating_raw_document():
    raw = "<|det|>text [10,800,100,960]<|/det|>One<|det|>text [10,10,100,50]<|/det|>Two"
    pages = adapter.build_adapter_response(raw, 2, 0, {})["layoutParsingResults"]
    assert [p['markdown']['text'] for p in pages] == ['One', 'Two']
    assert pages[0]['metadata']['rawMarkdown'] == raw
    assert 'rawMarkdown' not in pages[1]['metadata']


def test_unlimited_long_pdf_metadata_scales_with_output_length():
    raw = "".join(f"<PAGE><BLOCK>text[1,2,3,4]<FORK>Page {n}" for n in range(50))
    pages = adapter.build_adapter_response(raw, 50, 0, {})['layoutParsingResults']
    assert sum(len(p['metadata']['rawMarkdown']) for p in pages) == len(raw)
    assert [p['markdown']['text'] for p in pages] == [f"Page {n}" for n in range(50)]
