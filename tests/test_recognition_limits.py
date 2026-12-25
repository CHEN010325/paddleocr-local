"""Output limits, damaged pictures, dead engines and closed connections."""

import asyncio
import base64
import io
import json
import signal
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import fitz
import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image

import hpd_parsing_adapter as hpd
import navidc_ocr_adapter as navi
import ocr_pages


def encoded(image, kind="PNG", **options):
    buffer = io.BytesIO()
    image.save(buffer, format=kind, **options)
    return buffer.getvalue()


def test_large_picture_is_reduced_and_keeps_its_direction():
    exif = Image.Exif()
    exif[0x0112] = 6
    photo = encoded(Image.new("RGB", (400, 200), "red"), "JPEG", exif=exif)
    with ocr_pages.load_image(photo, 20000) as page:
        assert page.size == (100, 200)
    with ocr_pages.load_image(photo, 0, max_edge=100) as page:
        assert page.size == (50, 100)
    with ocr_pages.load_image(photo, 10**9) as page:
        assert page.size == (200, 400)


def test_transparent_and_16_bit_pictures_become_readable():
    with ocr_pages.load_image(encoded(Image.new("RGBA", (8, 8), (0, 0, 0, 0))), 0) as page:
        assert page.getpixel((0, 0)) == (255, 255, 255)
    scan = Image.new("I;16", (8, 8), 65535)
    scan.putpixel((0, 0), 32768)
    with ocr_pages.load_image(encoded(scan), 0) as page:
        assert page.getpixel((0, 0)) == (127, 127, 127) and page.getpixel((4, 4)) == (255, 255, 255)


@pytest.mark.parametrize("data", [b"", b"no picture", encoded(Image.new("RGB", (64, 64), "red"))[:60]])
def test_damaged_picture_is_a_client_error(data):
    with pytest.raises(HTTPException) as error:
        ocr_pages.load_image(data, 0)
    assert error.value.status_code == 400


def test_dead_engine_restarts_the_service(monkeypatch):
    kill = Mock()
    monkeypatch.setattr(ocr_pages.os, "kill", kill)

    class EngineDeadError(Exception):
        pass

    def work():
        try:
            raise EngineDeadError
        except EngineDeadError as error:
            raise RuntimeError("inference failed") from error

    with pytest.raises(HTTPException) as error:
        asyncio.run(ocr_pages.run_inference(work))
    assert error.value.status_code == 503
    assert kill.call_args.args[1] == signal.SIGTERM
    kill.reset_mock()
    with pytest.raises(ValueError):
        asyncio.run(ocr_pages.run_inference(int, "x"))
    kill.assert_not_called()


def test_closed_connection_stops_long_work():
    async def exercise():
        started = asyncio.Event()
        loop = asyncio.get_running_loop()

        async def is_disconnected():
            return started.is_set()

        def work(cancelled):
            loop.call_soon_threadsafe(started.set)
            for _ in range(500):
                if cancelled():
                    return "stopped"
                ocr_pages.threading.Event().wait(0.01)
            return "finished"

        assert await ocr_pages.run_cancellable(NS(is_disconnected=is_disconnected), work) == "stopped"

    asyncio.run(exercise())


def test_hpd_does_not_start_the_next_pages_for_a_closed_connection(monkeypatch):
    with fitz.open() as doc:
        for _ in range(4):
            doc.new_page(width=72, height=72)
        content = doc.tobytes()
    parse = AsyncMock(return_value=("text", []))
    monkeypatch.setattr(hpd, "parse_page", parse)
    monkeypatch.setattr(hpd, "MAX_CONCURRENCY", 1)
    monkeypatch.setattr(hpd, "stop_if_disconnected", AsyncMock(side_effect=[None, HTTPException(499, "closed")]))
    response = TestClient(hpd.app).post("/ocr", json={"file": base64.b64encode(content).decode()})
    assert response.status_code == 499
    assert parse.await_count == 1


class Tokens(list):
    """A two-dimensional tensor, as far as the check needs one."""

    @property
    def shape(self):
        return len(self), len(self[0])

    def cpu(self):
        return self

    def tolist(self):
        return list(self)


@pytest.mark.parametrize("limits, output, truncated", [
    ({"max_new_tokens": 2}, [1, 1, 5, 6], True),
    ({"max_new_tokens": 2}, [1, 1, 5, 9], False),
    ({"max_new_tokens": 3}, [1, 1, 5, 9], False),
    ({"max_length": 4}, [1, 1, 5, 6], True),
    ({}, [1, 1, 5, 6], False),
])
def test_transformers_report_cut_off_output(limits, output, truncated):
    model = NS(generate=lambda **_: Tokens([output]), generation_config=NS(eos_token_id=[9, 10]))
    navi.report_truncation(model)
    if truncated:
        with pytest.raises(navi.OutputTruncated):
            model.generate(input_ids=Tokens([[1, 1]]), **limits)
    else:
        assert model.generate(input_ids=Tokens([[1, 1]]), **limits) == [output]


def test_navidc_reports_the_page_and_the_setting(monkeypatch):
    parser = NS(
        parse_async=AsyncMock(side_effect=RuntimeError("The output was truncated due to length limit.")),
        parse_batch_async=AsyncMock(side_effect=navi.OutputTruncated("The output was truncated due to length limit.")),
    )
    monkeypatch.setattr(navi, "get_parser", AsyncMock(return_value=parser))
    response = TestClient(navi.app).post("/ocr", files={"file": ("a.png", encoded(Image.new("RGB", (20, 20))))})
    assert response.status_code == 502
    assert "NAVIDC_OCR_MAX_TOKENS" in response.json()["detail"]


@pytest.mark.parametrize("text, expected", [
    ("第一行文字\n第二行文字", "第一行文字第二行文字"),
    ("one line\nanother line", "one line another line"),
    ("1. first\n2. second", "1. first\n2. second"),
    ("- a\n- b\n- c", "- a\n- b\n- c"),
])
def test_hpd_line_wraps(text, expected):
    assert hpd.normalize_prose(text) == expected


def test_hpd_keeps_code_as_code():
    assert hpd.format_code("if x:\n    y = 1") == "```\nif x:\n    y = 1\n```"


def test_external_engine_blank_page_and_request_fields():
    import json
    from unittest.mock import patch
    import ocr_engines as engines

    answers = iter([("", "stop"), (None, "stop"), ("", None), ("half", "length")])
    requests = []

    def handle(request):
        requests.append(json.loads(request.content))
        text, reason = next(answers)
        return httpx.Response(200, json={"choices": [{"message": {"content": text}, "finish_reason": reason}]})

    config = engines.EngineConfig(id="a", label="A", protocol="openai", url="http://ocr.test/v1", model="m",
                                  topP=0.9, extraBody={"max_completion_tokens": 100, "seed": 1})
    client = httpx.AsyncClient
    with patch.object(engines.httpx, "AsyncClient", lambda **options: client(transport=httpx.MockTransport(handle))):
        content = encoded(Image.new("RGB", (20, 20)))
        for _ in range(2):
            assert asyncio.run(engines.recognize(config, content, 1, {}))["markdown"] == ""
        for reason in ("no recognition text", "truncated"):
            with pytest.raises(HTTPException, match=reason):
                asyncio.run(engines.recognize(config, content, 1, {}))
    assert requests[0]["top_p"] == 0.9 and requests[0]["seed"] == 1
    assert requests[0]["max_completion_tokens"] == 100 and "max_tokens" not in requests[0]
    with pytest.raises(ValueError, match="messages"):
        engines.EngineConfig(id="a", label="A", protocol="openai", url="http://ocr.test/v1", model="m",
                             extraBody={"messages": []})


@pytest.mark.parametrize(("error", "status", "reason"), [
    (httpx.ReadTimeout("slow"), 504, "did not finish page 2 in time"),
    (httpx.ConnectError("gone"), 502, "stopped responding on page 2"),
])
def test_hpd_names_the_page_that_failed(monkeypatch, error, status, reason):
    client = NS(post=AsyncMock(side_effect=error))
    with Image.new("RGB", (20, 20)) as image, pytest.raises(HTTPException, match=reason) as caught:
        asyncio.run(hpd.parse_page(client, image, asyncio.Semaphore(1), 2))
    assert caught.value.status_code == status


LOOP = "实现新质生产力、" * 400
ROWS = "<tr><td>日期</td><td></td><td></td><td></td><td></td></tr>"


@pytest.mark.parametrize("text, kept", [
    ("会议指出，" + LOOP + "实现新", "会议指出，实现新质生产力、"),
    ("<table>" + ROWS * 60 + "<tr><td>日", "<table>" + ROWS + "</table>"),
    ("<table><tr><td>合计</td>" + "<td>0</td>" * 200, "<table><tr><td>合计</td><td>0</td></tr></table>"),
    ("前文<table><tr><td>" + "总" * 900, "前文"),
    ("Formula $$" + "x + " * 400, "Formula $$x + \n$$"),
    ("<table>" + ROWS * 60 + "</table>", None),
    ("表格 " + "是 " * 20, None),
    ("", None),
])
def test_only_an_endless_repetition_is_removed(text, kept):
    found = ocr_pages.without_repetition(text)
    assert found == kept and (kept is None or isinstance(found, ocr_pages.RepeatedOutput))


def test_one_repeating_block_does_not_fail_the_page_with_hpd():
    raw = f"<BLOCK>text [0,0,900,100]<CHILD>前文<BLOCK>text [0,100,900,200]<CHILD>{LOOP}\n<BLOCK>text [0,200,900,300]<CHILD>后文"
    response = httpx.Response(200, json={"choices": [{"message": {"content": raw}, "finish_reason": "stop"}]})
    client = NS(post=AsyncMock(return_value=response))
    with Image.new("RGB", (20, 20)) as image:
        page = asyncio.run(hpd.parse_page(client, image, asyncio.Semaphore(1)))
        result = hpd.build_response([image, image], [page, ("好", [{"type": "text", "bbox": None, "text": "好"}])])
    assert client.post.call_args.kwargs["json"]["repetition_detection"]["min_count"] == 20
    first, second = result["layoutParsingResults"]
    assert first["markdown"]["text"] == "前文\n\n实现新质生产力、\n\n后文"
    assert first["warnings"][0]["code"] == "repeated-output" and "warnings" not in second


def test_hpd_requests_share_the_graphics_card():
    async def slots():
        loop = asyncio.get_running_loop()
        assert hpd.model_slots(loop, 1) is hpd.model_slots(loop, 1)
        return hpd.model_slots(loop, 1)

    assert asyncio.run(slots()) is not asyncio.run(slots())


def test_hpd_renders_posters_at_a_useful_size():
    with fitz.open() as document:
        document.new_page(width=2384, height=3370)
        page, = hpd.load_pages(document.tobytes(), 0)
    with page:
        assert max(page.size) == hpd.MAX_PAGE_EDGE


def test_proxies_pass_on_why_an_adapter_failed():
    import server

    def error(status, **body):
        return server._upstream_error("HPD-Parsing", httpx.Response(status, **body))

    assert error(504, json={"detail": "page 7 timed out"}).detail == "HPD-Parsing service returned HTTP 504: page 7 timed out"
    for body in ({"text": "oops"}, {"json": ["x"]}, {"json": {"detail": {"a": 1}}}, {"json": {"detail": " "}}):
        assert error(500, **body).detail == "HPD-Parsing service returned HTTP 500"
    assert error(302).status_code == 502


@pytest.mark.parametrize(("bbox", "expected"), [
    ("(10, 20, 1000, 60)", "(10,20,999,60)"), ("(1,2,900,800)", "(1,2,900,800)"), ("(900,2,1,4)", None), ("(1,2,1001,4)", None), ("x", None),
])
def test_an_answer_does_not_depend_on_its_position(bbox, expected):
    import json

    from ovisocr3_tasks import decode_result

    result = decode_result("position_aware_vqa", json.dumps({"answer": "42", "bbox": bbox}), {"question": "?"})
    assert (result["answer"], result["bbox"], "warning" in result) == ("42", expected, expected is None)


def test_generated_descriptions_are_marked():
    from ovisocr3_tasks import caption_markdown

    assert caption_markdown("<caption>A cat.\n\nIt sleeps.</caption>") == "\n\n> 图片描述（模型生成）：A cat.\n> \n> It sleeps.\n\n"
    assert caption_markdown("<caption> </caption>x") == "x"


@pytest.mark.parametrize(("text", "caption"), [
    ("Figure 3: Results", True), ("Fig. 3 Results of X", True), ("图 3 系统结构", True), ("图3：为何", True), ("Figure 3", True),
    ("Figure 3 compares the two", False), ("Figure 3 and Figure 4", False), ("图 3 展示了结果", False), ("图 3 中的曲线", False),
    ("Figure 3.2 shows", False), ("FIG. 3. shows", True),
])
def test_sentences_about_a_figure_are_not_captions(text, caption):
    import ovisocr3_pdf

    assert bool(ovisocr3_pdf._CAPTION.match(text)) == caption


def structured(*blocks, cut=""):
    text = json.dumps([{"bbox": [10, 10 * n, 900, 10 * n + 9], "category": "text", "content": content}
                       for n, content in enumerate(blocks, 1)], ensure_ascii=False)
    return text[:-3] + cut if cut else text


@pytest.mark.parametrize("cut, kept", [
    ("新质生产力、" * 400, "Second新质生产力、"),
    ("<table><tr><td>a</td></tr>" + "<tr><td>0</td><td>0</td></tr>" * 200,
     "Second<table><tr><td>a</td></tr><tr><td>0</td><td>0</td></tr></table>"),
    (r"\n\"x\" \\alpha" * 200, "Second\n\"x\" \\alpha"),
])
def test_ovis_page_keeps_the_blocks_before_a_repetition(cut, kept):
    """One page of 21 repeated itself, with both prompts, and the whole paper failed."""
    from ocr_pages import RepeatedOutput
    from ovisocr3_document import parse_document_page
    from ovisocr3_tasks import IncompleteOutput

    asked = []

    def infer(_images, prompt):
        asked.append(prompt)
        raise IncompleteOutput(structured("First", "Second", cut=cut), "repetition")

    raw, _extras, blocks = parse_document_page(Image.new("RGB", (20, 20)), infer)
    assert isinstance(raw, RepeatedOutput) and len(asked) == 2
    assert [block["block_content"] for block in blocks] == ["First", kept]


def test_ovis_prefers_a_complete_page_to_a_repeated_one():
    from ocr_pages import RepeatedOutput
    from ovisocr3_document import parse_document_page
    from ovisocr3_tasks import IncompleteOutput

    answers = iter([IncompleteOutput(structured("First", "Second", cut="ab " * 900), "repetition"), structured("Whole")])

    def infer(_images, _prompt):
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    raw, extras, blocks = parse_document_page(Image.new("RGB", (20, 20)), infer)
    assert not isinstance(raw, RepeatedOutput) and [block["block_content"] for block in blocks] == ["Whole"]
    assert extras["warnings"]


@pytest.mark.parametrize("first, reason, kept", [
    (structured("First", "Second", cut="ab " * 900), "repetition", True),
    (structured("First", "Second", cut=" and a text that just goes on"), "length", False),
])
def test_ovis_keeps_a_shortened_page_when_the_second_prompt_fails(first, reason, kept):
    from ocr_pages import RepeatedOutput
    from ovisocr3_document import parse_document_page
    from ovisocr3_tasks import IncompleteOutput

    answers = iter([(first, reason), ("no blocks", "length")])

    def infer(_images, _prompt):
        raise IncompleteOutput(*next(answers))

    page = Image.new("RGB", (20, 20))
    if kept:
        raw, _extras, blocks = parse_document_page(page, infer)
        assert isinstance(raw, RepeatedOutput) and blocks[0]["block_content"] == "First"
    else:
        with pytest.raises(HTTPException):
            parse_document_page(page, infer)


@pytest.mark.parametrize("task, text", [
    ("document_structured", structured("First", "Second", cut=" and a text that just goes on")),
    ("document_structured", "no blocks " * 300),
    ("chart_parsing", '{"title": "' + "ab " * 900),
    ("crosspage_table", "<table>" + "<tr><td>1</td></tr>" * 300),
])
def test_ovis_output_that_was_cut_is_an_error(task, text):
    from ovisocr3_tasks import IncompleteOutput, infer_page

    def infer(*_):
        raise IncompleteOutput(text, "length")

    with pytest.raises(HTTPException) as failed:
        infer_page(infer, None, task, "prompt")
    assert failed.value.status_code == 502


@pytest.mark.parametrize("task", ["document_auto", "document_structured"])
def test_ovis_names_the_page_that_was_repeated(monkeypatch, task):
    import ovisocr2_adapter as adapter
    from ovisocr3_tasks import IncompleteOutput

    monkeypatch.setattr(adapter, "get_parser", AsyncMock(return_value=object()))
    monkeypatch.setattr(adapter, "dynamic_infer", Mock(side_effect=IncompleteOutput(
        structured("First", "Second", cut="ab " * 900), "repetition")))
    picture = io.BytesIO()
    Image.new("RGB", (40, 40), "white").save(picture, "PNG")
    answer = TestClient(adapter.app).post("/ocr", json={
        "file": base64.b64encode(picture.getvalue()).decode(), "fileType": 1, "task": task})
    assert answer.status_code == 200, answer.text
    page = answer.json()["layoutParsingResults"][0]
    assert page["warnings"] == [ocr_pages.REPETITION_WARNING]
    assert "First" in page["markdown"]["text"] and len(page["markdown"]["text"]) < 100
