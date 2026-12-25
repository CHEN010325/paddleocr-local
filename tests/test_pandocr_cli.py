import base64
import io
import json
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest

import pandocr_cli


@pytest.mark.parametrize("model_id", ["remote-a", "ovisocr3", "paddleocr-vl-1.6"])
def test_external_engines_do_not_require_exclusivity_or_a_switch(tmp_path, model_id):
    path = tmp_path / "sample.png"
    path.write_bytes(b"synthetic")
    ids = ["remote-a", "ovisocr3", "paddleocr-vl-1.6", "paddleocr-vl-1.8"]
    engines = [{"id": key, "managed": False} for key in ids]

    def respond(request):
        if request.url.path == "/api/models":
            return httpx.Response(200, json={"data": engines, "default": "remote-a"})
        if request.url.path == "/api/model-runtime":
            return httpx.Response(200, json={
                "controlMode": "api", "controlAvailable": False,
                "runningModelIds": ids, "readyModelIds": ids,
                "models": {entry["id"]: {**entry, "ready": True} for entry in engines},
            })
        if request.url.path == "/api/parse":
            assert f'name="modelId"\r\n\r\n{model_id}\r\n'.encode() in request.content
            return httpx.Response(200, json={"markdown": "Hello"})
        return httpx.Response(409, json={"detail": "No local controller"})

    client = pandocr_cli.PandOCRClient("http://test")
    client.close()
    with httpx.Client(transport=httpx.MockTransport(respond), base_url="http://test") as http:
        client.client = http
        assert client.parse(path, model_id, deploy=True)["markdown"] == "Hello"


def test_external_service_offline_does_not_attempt_deployment():
    def respond(request):
        if request.url.path == "/api/model-runtime":
            return httpx.Response(200, json={
                "controlMode": "api", "models": {"remote": {"ready": False, "managed": False}},
            })
        return httpx.Response(409)

    client = pandocr_cli.PandOCRClient("http://test")
    client.close()
    with httpx.Client(transport=httpx.MockTransport(respond), base_url="http://test") as http:
        client.client = http
        with pytest.raises(RuntimeError, match="remote.*unavailable"):
            client.ensure_model("remote", deploy=True)


def test_cli_uses_server_default_and_preserves_marginal_text(tmp_path, monkeypatch):
    path = tmp_path / "page.png"
    path.write_bytes(b"sample")
    output = tmp_path / "output"
    real_client = httpx.Client

    def respond(request):
        if request.url.path == "/api/models":
            return httpx.Response(200, json={"default": "pp-ocrv6", "data": [{"id": "pp-ocrv6"}]})
        if request.url.path == "/api/model-runtime":
            return httpx.Response(200, json={"models": {"pp-ocrv6": {"ready": True}}})
        assert request.url.path == "/api/parse"
        assert b"footnote" not in request.content
        assert b'name="modelId"\r\n\r\npp-ocrv6' in request.content
        return httpx.Response(200, json={"markdown": "footnote text"})

    monkeypatch.setattr(httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(respond), **kw))
    assert pandocr_cli.main(["parse", str(path), "--output", str(output)]) == 0
    assert (output / "page.pp-ocrv6.md").read_text(encoding="utf8") == "footnote text"


@pytest.mark.parametrize("command, preferred, other", [
    ("watch", "pp-ocrv6", "paddleocr-vl-1.8"),
    ("parse", "paddleocr-vl-1.8", "pp-ocrv6"),
])
def test_implicit_model_keeps_managed_cli_defaults_but_respects_external_ids(
    tmp_path, monkeypatch, command, preferred, other
):
    source = tmp_path / "scan.png"
    source.write_bytes(b"scan")
    args = ["watch", str(tmp_path), "--once"] if command == "watch" else ["parse", str(source)]
    catalog = {"default": other, "data": [{"id": preferred}, {"id": other}]}
    monkeypatch.setattr(pandocr_cli.PandOCRClient, "models", lambda self: catalog)
    monkeypatch.setattr(pandocr_cli.PandOCRClient, "parse", lambda self, path, model, **kw: {"markdown": model})
    monkeypatch.setattr(pandocr_cli.PandOCRClient, "ensure_model", lambda self, model, **kw: {})
    for model in (preferred, other):
        assert pandocr_cli.main([*args, "--output", str(tmp_path)]) == 0
        assert (tmp_path / f"{pandocr_cli.output_stem(source, model)}.md").read_text() == model
        for item in catalog["data"]:
            item["managed"] = False


def test_watch_retries_initial_model_lookup_when_server_recovers(tmp_path, monkeypatch):
    (tmp_path / "scan.png").write_bytes(b"scan")
    calls = []

    def catalog(self):
        calls.append(True)
        if len(calls) == 1:
            raise httpx.ConnectError("server starting")
        return {"default": "remote"}

    cycles = iter((False, True))

    def tick(_):
        if next(cycles):
            raise KeyboardInterrupt

    monkeypatch.setattr(pandocr_cli.PandOCRClient, "models", catalog)
    monkeypatch.setattr(pandocr_cli.PandOCRClient, "parse", lambda *a, **kw: {"markdown": "ok"})
    monkeypatch.setattr(pandocr_cli.time, "sleep", tick)
    assert pandocr_cli.main(["watch", str(tmp_path), "--output", str(tmp_path)]) == 130
    assert (tmp_path / "scan.remote.md").read_text() == "ok"


def test_publish_failure_restores_existing_result_and_removes_partial_files(tmp_path, monkeypatch):
    path = tmp_path / "scan.pdf"
    previous = {"markdown": "old", "images": {"x.png": "b2xk"}}
    state = pandocr_cli.OutputState(tmp_path)
    pandocr_cli.write_result(state, path, "model", previous, 1)
    replace = Path.replace

    def busy(source, target):
        if target == tmp_path / "scan.model.md":
            raise PermissionError("file in use")
        return replace(source, target)

    monkeypatch.setattr(Path, "replace", busy)
    new = {"markdown": "new", "images": {"x.png": "bmV3", "y.png": "AA=="}}
    with pytest.raises(PermissionError):
        pandocr_cli.write_result(state, path, "model", new, 2)
    assert (tmp_path / "scan.model.assets" / "x.png").read_bytes() == b"old"
    assert not (tmp_path / "scan.model.assets" / "y.png").exists()
    assert (tmp_path / "scan.model.md").read_text() == "old"
    assert json.loads((tmp_path / "scan.model.json").read_text()) == previous


def test_compare_report_does_not_overwrite_an_engine_named_comparison(tmp_path):
    class Client:
        seconds = {}

        def parse(self, path, model_id, *, deploy=False):
            return {"markdown": model_id}

    summaries = pandocr_cli.compare_file(Client(), tmp_path / "scan.pdf", ["comparison", "other"], tmp_path, False)
    assert (tmp_path / summaries[0]["markdown"]).read_text() == "comparison"
    assert json.loads((tmp_path / "scan.comparison.json").read_text()) == summaries


def test_watch_once_reports_failed_files_and_keeps_good_outputs(tmp_path, monkeypatch, capsys):
    for name in ("a.png", "b.png"):
        (tmp_path / name).write_bytes(b"image")

    def parse(self, path, model_id, *, deploy=False):
        if path.name == "a.png":
            raise httpx.ConnectError("offline")
        return {"markdown": "ok"}

    monkeypatch.setattr(pandocr_cli.PandOCRClient, "models", lambda self: {"data": [{"id": "pp-ocrv6"}]})
    monkeypatch.setattr(pandocr_cli.PandOCRClient, "parse", parse)
    out = tmp_path / "out"
    assert pandocr_cli.main(["watch", str(tmp_path), "--model", "pp-ocrv6", "--output", str(out), "--once"]) == 1
    assert "offline" in capsys.readouterr().err
    assert (out / "b.pp-ocrv6.md").is_file()


def test_recursive_watch_does_not_parse_its_own_extracted_images(tmp_path, monkeypatch):
    (tmp_path / "source.pdf").write_bytes(b"document")
    out = tmp_path / "out"
    out.mkdir()
    (out / "crop.png").write_bytes(b"image")
    monkeypatch.setattr(pandocr_cli.PandOCRClient, "models", lambda self: {"data": [{"id": "pp-ocrv6"}]})
    monkeypatch.setattr(pandocr_cli.PandOCRClient, "parse", lambda *args, **kwargs: {"markdown": "ok"})
    assert pandocr_cli.main(["watch", str(tmp_path), "--recursive", "--once",
                             "--model", "pp-ocrv6", "--output", str(out)]) == 0
    assert [f.name for f in out.glob("*.md")] == ["source.pp-ocrv6.md"]


def test_model_ready_requires_target_to_be_the_only_running_logical_model():
    clean = {
        "activeModelId": "pp-ocrv6",
        "runningModelIds": ["pp-ocrv6"],
        "readyModelIds": ["pp-ocrv6"],
        "exclusivityViolation": False,
        "models": {"pp-ocrv6": {"ready": True}},
    }
    overlap = {
        **clean,
        "runningModelIds": ["pp-ocrv6", "ovisocr2"],
        "readyModelIds": ["pp-ocrv6", "ovisocr2"],
        "exclusivityViolation": True,
    }

    assert pandocr_cli.PandOCRClient.model_is_exclusively_ready(clean, "pp-ocrv6") is True
    assert pandocr_cli.PandOCRClient.model_is_exclusively_ready(overlap, "pp-ocrv6") is False


def test_model_ready_is_backward_compatible_but_rejects_wrong_active_model():
    legacy = {"models": {"pp-ocrv6": {"ready": True}}}
    wrong_active = {**legacy, "activeModelId": "ovisocr2"}

    assert pandocr_cli.PandOCRClient.model_is_exclusively_ready(legacy, "pp-ocrv6") is True
    assert pandocr_cli.PandOCRClient.model_is_exclusively_ready(wrong_active, "pp-ocrv6") is False


def test_result_markdown_prefers_complete_top_level_text_without_page_duplication():
    result = {
        "markdown": "page one\n\npage two",
        "layoutParsingResults": [
            {"markdown": {"text": "page one"}},
            {"markdown": {"text": "page two"}},
        ],
    }

    assert pandocr_cli.result_markdown(result) == "page one\n\npage two"


def test_result_markdown_falls_back_to_unique_fragments_within_each_page():
    result = {
        "layoutParsingResults": [
            {"markdown": {"text": "first"}, "raw": {"markdown": "first"}},
            {"nested": {"markdown": "second"}},
        ]
    }

    assert pandocr_cli.result_markdown(result) == "first\n\nsecond"


def test_write_result_safely_extracts_images_and_rewrites_markdown(tmp_path: Path):
    source = tmp_path / "sample.pdf"
    source.write_bytes(b"pdf")
    png = b"\x89PNG\r\n\x1a\n"
    result = {
        "markdown": "![crop](images/crop.png)",
        "images": {"images/crop.png": base64.b64encode(png).decode("ascii")},
    }

    summary = pandocr_cli.write_result(pandocr_cli.OutputState(tmp_path / "out"), source, "pp-ocrv6", result, 1.25)

    assert summary["status"] == "success"
    assert summary["resources"] == ["sample.pp-ocrv6.assets/images/crop.png"]
    assert (tmp_path / "out" / summary["resources"][0]).read_bytes() == png
    markdown = (tmp_path / "out" / summary["markdown"]).read_text(encoding="utf-8")
    assert "sample.pp-ocrv6.assets/images/crop.png" in markdown
    assert json.loads((tmp_path / "out" / summary["json"]).read_text(encoding="utf-8")) == result


def test_cli_rewrites_each_image_once_even_when_generated_names_are_also_input_names(tmp_path):
    markdown = """<img data-src="x.png" src='x.png'> [link](x.png) ![photo](figure (1).png)"""
    images = {"x.png": "YQ==", "s.assets/x.png": "Yg==", "figure (1).png": "Yw=="}
    text, _, _ = pandocr_cli.write_result_images(tmp_path, "s", {"images": images}, markdown)
    assert text == """<img data-src="x.png" src='s.assets/x.png'> [link](s.assets/x.png) ![photo](s.assets/figure (1).png)"""


def test_compare_continues_after_one_model_error_and_writes_report(tmp_path: Path):
    source = tmp_path / "sample.png"
    source.write_bytes(b"image")

    class Client:
        seconds = {}

        def parse(self, path, model_id, *, deploy=False):
            if model_id == "broken":
                raise httpx.ConnectError("offline")
            return {"markdown": f"result from {model_id}"}

    summaries = pandocr_cli.compare_file(
        Client(), source, ["first", "broken", "last"], tmp_path / "out", False
    )

    assert [item["status"] for item in summaries] == ["success", "error", "success"]
    report = (tmp_path / "out" / "sample.comparison.md").read_text(encoding="utf-8")
    assert "| broken | error |" in report
    assert "offline" in report
    assert (tmp_path / "out" / "sample.last.md").is_file()
    assert report.index("| last |") < report.index("> broken:")


def test_comparison_does_not_overwrite_models_with_colliding_filenames(tmp_path):
    class Client:
        seconds = {}

        def parse(self, path, model_id, *, deploy=False):
            return {"markdown": model_id}

    models = ["ocr.api", "ocr-api", "OCR-API"]
    results = pandocr_cli.compare_file(Client(), tmp_path / "test.pdf", models, tmp_path, False)
    assert len({item["markdown"].casefold() for item in results}) == 3
    assert [(tmp_path / item["markdown"]).read_text(encoding="utf8") for item in results] == models


def test_compare_rejects_duplicate_model_ids_before_any_request(tmp_path: Path, monkeypatch):
    source = tmp_path / "sample.png"
    source.write_bytes(b"image")

    class Client:
        def __init__(self, *args, **kwargs):
            pass

        def close(self):
            pass

    monkeypatch.setattr(pandocr_cli, "PandOCRClient", Client)

    assert pandocr_cli.main(["compare", str(source), "--models", "same,same"]) == 1


def test_managed_switch_deploy_error_and_timeout(monkeypatch):
    calls = []
    states = []

    def respond(request):
        if request.method == "GET":
            return httpx.Response(200, json=states.pop(0))
        calls.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={})

    monkeypatch.setattr(pandocr_cli.time, "sleep", lambda _: None)
    client = pandocr_cli.PandOCRClient("http://test")
    client.close()
    with httpx.Client(transport=httpx.MockTransport(respond), base_url="http://test") as http:
        client.client = http
        missing = {"models":{"m":{"state":"missing"}}}
        loading = {"models":{"m":{"state":"loading"}}}
        ready = {"models":{"m":{"ready":True}}, "activeModelId":"m"}
        states.extend([missing, missing, loading, ready])
        with pytest.raises(RuntimeError, match="--deploy"):
            client.ensure_model("m")
        assert not calls
        assert client.ensure_model("m", deploy=True) == ready
        assert calls == [("/api/model-runtime/deploy", {"modelId":"m"})]
        states.extend([loading, {"operation":{"targetModelId":"m","state":"error","message":"no memory"}}])
        with pytest.raises(RuntimeError, match="no memory"):
            client.ensure_model("m")
        assert calls[-1] == ("/api/model-runtime/switch", {"modelId":"m"})
        states.append(loading)
        with pytest.raises(TimeoutError):
            client.ensure_model("m", wait_seconds=0)


@pytest.mark.parametrize("alias,target", [
    ("ovisocr3", "ovisocr2"),
    ("paddleocr-vl-1.6", "paddleocr-vl-1.8"),
])
def test_managed_alias_is_canonicalized_before_switch_and_office_upload(tmp_path, alias, target):
    source = tmp_path / "中文.docx"
    source.write_bytes(b"office")

    def respond(request):
        assert request.headers["authorization"] == "Bearer sample"
        if request.url.path == "/api/models":
            return httpx.Response(200, json={"data":[{"id":target}]})
        if request.url.path == "/api/model-runtime":
            return httpx.Response(200, json={"models":{target:{"ready":True}}})
        if request.url.path == "/api/convert/to-pdf":
            assert b"office" in request.content
            return httpx.Response(200,content=b"%PDF-file")
        assert request.url.path == "/api/parse"
        for expected in ["%PDF-file", "中文.pdf", "application/pdf", 'name="fileType"\r\n\r\n0',
                         f'name="modelId"\r\n\r\n{target}']:
            assert expected.encode() in request.content
        if target == "paddleocr-vl-1.8":
            assert b'name="visualize"\r\n\r\nfalse' in request.content
        return httpx.Response(200,json={"markdown":{"text":"done"}})

    client = pandocr_cli.PandOCRClient("http://test", "sample")
    headers = client.client.headers
    client.close()
    with httpx.Client(transport=httpx.MockTransport(respond), base_url="http://test", headers=headers) as http:
        client.client = http
        with pytest.raises(ValueError, match="Unknown model"):
            client.parse(source, "absent")
        assert pandocr_cli.result_markdown(client.parse(source, alias)) == "done"


def test_watch_uses_server_default_and_skips_unchanged_files(tmp_path, monkeypatch):
    src = tmp_path / "scan.jpg"
    src.write_bytes(b"source")
    nested = tmp_path / "scan.remote.assets"
    nested.mkdir()
    (nested / "photo.png").write_bytes(b"photo")
    seen = []
    monkeypatch.setattr(pandocr_cli.PandOCRClient,"models",lambda self: {"default":"remote"})

    def parse(self, path, model_id, **kwargs):
        seen.append((path, model_id))
        return {"markdown":"ok"}

    monkeypatch.setattr(pandocr_cli.PandOCRClient, "parse", parse)
    count = 0

    def tick(interval):
        nonlocal count
        count += 1
        if count == 2:
            src.write_bytes(b"updated source")
        if count == 3:
            raise KeyboardInterrupt

    monkeypatch.setattr(pandocr_cli.time, "sleep", tick)
    assert pandocr_cli.main(["watch",str(tmp_path),"--recursive","--output",str(tmp_path)]) == 130
    assert seen == [(src, "remote"), (src, "remote")]


def test_fallback_markdown_preserves_equal_pages_and_nested_resources(tmp_path):
    page = {"markdown":{"text":"same", "images":{"nested/a.jpg":"eA=="}}}
    result = {"layoutParsingResults":[dict(page,pageIndex=i) for i in range(2)]}
    assert pandocr_cli.result_markdown(result).count("same") == 2
    assert pandocr_cli.result_images(result) == {"nested/a.jpg":"eA=="}
    with pytest.raises(ValueError, match="Invalid base64"):
        pandocr_cli.decode_image_payload("!")


def test_cli_diagnostics_and_input_validation(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(pandocr_cli.PandOCRClient,"models",lambda self: {"default":"remote"})
    monkeypatch.setattr(pandocr_cli.PandOCRClient,"runtime",lambda self: {"controlMode":"api"})
    assert pandocr_cli.main(["doctor"]) == 0
    assert json.loads(capsys.readouterr().out)["runtime"]["controlMode"] == "api"
    assert pandocr_cli.main(["parse", str(tmp_path / "missing.pdf")]) == 1
    wrong = tmp_path / "x.bin"
    wrong.touch()
    assert pandocr_cli.main(["parse", str(wrong)]) == 1
    assert pandocr_cli.main(["watch", str(wrong)]) == 1
    doc = tmp_path / "sample.png"
    doc.touch()
    assert pandocr_cli.main(["compare", str(doc), "--models", "one"]) == 1
    monkeypatch.setattr(pandocr_cli.PandOCRClient,"models",lambda self: {"data":[{"id":"a"},{"id":"b"}]})
    monkeypatch.setattr(pandocr_cli,"compare_file",lambda *a: [{"status":"error"}])
    assert pandocr_cli.main(["compare", str(doc), "--models", "a,b"]) == 1



def test_fallback_markdown_for_legacy_payloads_with_no_layout():
    assert pandocr_cli.result_markdown({"markdown":{"text":" "}, "data":[{"markdown":"A"},
                                        {"markdown":"B"}, {"markdown":"A"}]}) == "A\n\nB"
    assert pandocr_cli.result_markdown({"layoutParsingResults":[{"markdown":"A"}, 4]}) == "A"
    assert not pandocr_cli.PandOCRClient.model_is_exclusively_ready(
        {"models":{"m":{"ready":True}}, "runningModelIds":["x"]}, "m")


@pytest.fixture
def server(monkeypatch):
    """A server whose answers a test can change. Time passes only while the client sleeps."""
    class Server:
        def __init__(self):
            self.models = [{"id": "m"}, {"id": "paddleocr-vl-1.8"}]
            self.runtime = [{"models": {"m": {"ready": True}, "paddleocr-vl-1.8": {"ready": True}}}]
            self.posts, self.answers, self.now, self.slept = [], {}, 0.0, []

        def respond(self, request):
            path = request.url.path
            if path == "/api/models":
                return httpx.Response(200, json={"data": self.models, "default": "m"})
            if path == "/api/model-runtime":
                answer = self.runtime.pop(0) if len(self.runtime) > 1 else self.runtime[0]
            else:
                self.posts.append((path, request.content))
                queue = self.answers.get(path, [{"markdown": "text"}])
                answer = queue.pop(0) if len(queue) > 1 else queue[0]
            if isinstance(answer, Exception):
                raise answer
            if callable(answer):
                return answer(request)
            return answer if isinstance(answer, httpx.Response) else httpx.Response(200, json=answer)

        def sleep(self, seconds):
            self.slept.append(seconds)
            self.now += seconds

    server = Server()
    real = httpx.Client

    def client(**options):
        server.options = dict(options)
        options.pop("verify")
        return real(**{**options, "transport": httpx.MockTransport(server.respond)})

    monkeypatch.setattr(pandocr_cli.httpx, "Client", client)
    monkeypatch.setattr(pandocr_cli.time, "sleep", server.sleep)
    monkeypatch.setattr(pandocr_cli.time, "monotonic", lambda: server.now)
    monkeypatch.delenv("PANDOCR_API_TOKEN", raising=False)
    monkeypatch.delenv("PANDOCR_PROXY", raising=False)
    return server


def lines(capsys):
    captured = capsys.readouterr()
    return [json.loads(line) for line in captured.out.splitlines()], captured.err


def error(status, detail):
    return httpx.Response(status, json={"detail": detail})


def test_requests_use_no_system_proxy_and_the_server_explains_errors(tmp_path, server, capsys):
    path = tmp_path / "a.pdf"
    path.write_bytes(b"x")
    server.answers["/api/parse"] = [error(400, "The PDF is encrypted")]
    assert pandocr_cli.main(["--token", "abc\r\n", "parse", str(path), "--model", "m", "--output", str(tmp_path)]) == 1
    assert server.options["trust_env"] is False and server.options["proxy"] is None
    assert server.options["headers"] == {"Authorization": "Bearer abc"}
    (summary,), messages = lines(capsys)
    assert summary["error"] == "The PDF is encrypted (HTTP 400)" and "a.pdf" in messages
    server.answers["/api/parse"] = [httpx.Response(401), httpx.Response(500, text="<html>")]
    pandocr_cli.main(["parse", str(path), str(path), "--model", "m", "--output", str(tmp_path)])
    summaries, _ = lines(capsys)
    assert "PANDOCR_API_TOKEN" in summaries[0]["error"] and "HTTP 500" in summaries[1]["error"]


@pytest.mark.parametrize("arguments, message", [
    (["--token", "geheim\u200b"], "API token contains characters"), (["--url", "http://host:port"], "pandocr:"),
])
def test_wrong_connection_settings_are_explained_without_the_token(capsys, arguments, message):
    assert pandocr_cli.main([*arguments, "doctor"]) == 1
    error = capsys.readouterr().err
    assert message in error and "geheim" not in error and "Traceback" not in error


def test_a_loading_model_is_awaited(server):
    client = pandocr_cli.PandOCRClient("http://test")
    ready = {"models": {"m": {"ready": True}}}
    loading = {"operation": {"state": "switching", "targetModelId": "m"}, "models": {"m": {}}}
    server.runtime = [loading, httpx.ConnectError("restart"), error(503, "starting"), loading, ready]
    client.ensure_model("m")
    assert server.posts == []
    # Another model is loading, then documents are recognized, then it is this one's turn.
    other = {"operation": {"state": "switching", "targetModelId": "x"}, "models": {"m": {}}}
    idle = {"operation": {"state": "ready", "targetModelId": "x"}, "models": {"m": {}}}
    server.runtime = [other, idle, idle, loading, ready]
    server.answers["/api/model-runtime/switch"] = [error(409, "OCR is running"), {}]
    client.ensure_model("m")
    assert len(server.posts) == 2
    server.runtime = [idle, idle]
    with pytest.raises(RuntimeError, match="Another model was started"):
        client.ensure_model("m")
    server.runtime = [httpx.ConnectError("offline")]
    with pytest.raises(httpx.ConnectError):  # Nobody has started the server.
        client.ensure_model("m")
    server.runtime = [idle]
    server.answers["/api/model-runtime/switch"] = [error(507, "disk full")]
    with pytest.raises(pandocr_cli.ServerError, match="disk full"):
        client.ensure_model("m")
    server.answers["/api/model-runtime/switch"] = [error(409, "OCR is running")]
    with pytest.raises(TimeoutError):
        client.ensure_model("m", wait_seconds=60)


def test_a_busy_server_is_asked_again(tmp_path, server):
    path = tmp_path / "a.png"
    path.write_bytes(b"x")
    client = pandocr_cli.PandOCRClient("http://test")
    server.answers["/api/parse"] = [error(409, "Model runtime is switching"), {"markdown": "text"}]
    assert client.parse(path, "m") == {"markdown": "text"} and len(server.posts) == 2
    server.answers["/api/parse"] = [error(503, "not ready")]
    with pytest.raises(pandocr_cli.ServerError):
        client.parse(path, "m")
    assert len(server.posts) == 5


def test_a_bad_file_does_not_stop_the_others(tmp_path, server, capsys):
    paths = [tmp_path / name for name in ("a.pdf", "b.pdf", "c.pdf")]
    for path in paths:
        path.write_bytes(b"x")
    arguments = ["parse", *map(str, paths), "--model", "m", "--output", str(tmp_path / "out")]
    server.answers["/api/parse"] = [{"markdown": "a"}, error(400, "damaged"), {"markdown": "c"}]
    assert pandocr_cli.main(arguments) == 1
    assert [item["status"] for item in lines(capsys)[0]] == ["success", "error", "success"]
    server.answers["/api/parse"] = [{"markdown": "a"}, error(400, "damaged"), {"markdown": "c"}]
    assert pandocr_cli.main([*arguments, "--fail-fast"]) == 1
    summaries, messages = lines(capsys)
    assert len(summaries) == 2 and "1 more file(s) not parsed" in messages


def test_documents_of_the_same_name_keep_their_outputs_between_runs(tmp_path, server, capsys):
    out = tmp_path / "out"
    names = []
    for folder in ("one", "two", "one"):
        path = tmp_path / folder / "report.pdf"
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"x")
        server.answers["/api/parse"] = [{"markdown": folder}]
        assert pandocr_cli.main(["parse", str(path), "--model", "m", "--output", str(out)]) == 0
        names.append(lines(capsys)[0][0]["markdown"])
    assert names[0] == names[2] == "report.m.md" and names[1].startswith("report.m-")
    assert [(out / name).read_text() for name in names[:2]] == ["one", "two"]
    (out / ".pandocr-state.json").write_text("{", encoding="utf-8")
    assert pandocr_cli.main(["parse", str(path), "--model", "m", "--output", str(out)]) == 1
    assert "delete it to start again" in capsys.readouterr().err


def test_a_corrected_text_is_kept(tmp_path):
    state = pandocr_cli.OutputState(tmp_path)
    path = tmp_path / "a.pdf"
    pandocr_cli.write_result(state, path, "m", {"markdown": "first"}, 1)
    assert "warnings" not in pandocr_cli.write_result(state, path, "m", {"markdown": "second"}, 1)
    (tmp_path / "a.m.md").write_text("corrected by hand", encoding="utf-8")
    warning, = pandocr_cli.write_result(state, path, "m", {"markdown": "third"}, 1)["warnings"]
    copy, = tmp_path.glob("a.m.edited-*.md")
    assert copy.name in warning and copy.read_text() == "corrected by hand"
    assert (tmp_path / "a.m.md").read_text() == "third"


def test_images_of_the_previous_result_are_removed(tmp_path):
    state = pandocr_cli.OutputState(tmp_path)
    path = tmp_path / "a.pdf"
    images = {"figures/x.png": "eA==", "y.png": "eQ=="}
    pandocr_cli.write_result(state, path, "m", {"markdown": "", "images": images}, 1)
    (tmp_path / "a.m.assets/own.txt").write_text("not from here", encoding="utf-8")
    pandocr_cli.write_result(state, path, "m", {"markdown": "", "images": {"y.png": "eQ=="}}, 1)
    assert sorted(p.name for p in (tmp_path / "a.m.assets").rglob("*")) == ["own.txt", "y.png"]


def test_an_unusable_image_does_not_discard_the_text(tmp_path):
    names = ["../escape.png", "/absolute.png", "C:/escape.png", "images//crop.png"]
    result = {
        "markdown": "![](web.png) ![](bad.png)", "warnings": ["from the server"],
        "images": {"web.png": "https://files.test/1.png", "bad.png": "!", **dict.fromkeys(names, "eA==")},
    }
    summary = pandocr_cli.write_result(pandocr_cli.OutputState(tmp_path / "out"), tmp_path / "a.pdf", "m", result, 1)
    assert (tmp_path / "out/a.m.md").read_text() == "![](https://files.test/1.png) ![](bad.png)"
    assert len(summary["warnings"]) == 7 and summary["resources"] == []
    assert not list(tmp_path.rglob("*.png"))


def test_a_file_name_the_console_cannot_show_is_not_an_error(monkeypatch):
    raw = io.BytesIO()
    monkeypatch.setattr(pandocr_cli.sys, "stdout", io.TextIOWrapper(raw, encoding="gbk"))
    for name in ("报告.pdf", "\U0001f600.pdf"):
        pandocr_cli.print_json({"file": name})
    pandocr_cli.sys.stdout.flush()
    assert [json.loads(line)["file"] for line in raw.getvalue().decode("gbk").splitlines()] == ["报告.pdf", "\U0001f600.pdf"]


def test_compare_measures_recognition_alone_and_knows_old_names(tmp_path, server, capsys):
    path = tmp_path / "a.docx"
    path.write_bytes(b"x")

    def slow(seconds, answer):
        def respond(request):
            server.now += seconds
            return answer
        return respond

    server.answers["/api/convert/to-pdf"] = [slow(7, httpx.Response(200, content=b"%PDF"))]
    server.answers["/api/parse"] = [slow(3, httpx.Response(200, json={"markdown": "text"}))]
    loading = {"operation": {"state": "switching", "targetModelId": "m"}, "models": {"m": {}}}
    server.runtime.insert(0, loading)
    assert pandocr_cli.main(["compare", str(path), "--models", "m,paddleocr-vl-1.6", "--output", str(tmp_path)]) == 0
    first, second = lines(capsys)[0]
    assert (first["startSeconds"], first["convertSeconds"], first["parseSeconds"]) == (2.5, 7, 3)
    assert (second["model"], second["convertSeconds"], second["parseSeconds"]) == ("paddleocr-vl-1.8", 0, 3)
    assert "| m | success | 3.0s | 2.5s |" in (tmp_path / "a.comparison.md").read_text(encoding="utf-8")
    assert pandocr_cli.main(["compare", str(path), "--models", "paddleocr-vl-1.6,paddleocr-vl-1.8"]) == 1
    assert "names of the same model" in capsys.readouterr().err


@pytest.fixture
def watch(tmp_path, server, monkeypatch):
    """Run the watcher for some rounds, or once, and count the parsed files."""
    def run(*options, rounds=0, before=None):
        server.posts.clear()
        arguments = ["watch", str(tmp_path / "in"), "--model", "m", "--output", str(tmp_path / "out"), *options]
        done = []

        def sleep(seconds):
            server.sleep(seconds)
            if seconds == 3.0:
                done.append(seconds)
                if len(done) == rounds:
                    raise KeyboardInterrupt
                if before:
                    before(len(done))

        monkeypatch.setattr(pandocr_cli.time, "sleep", sleep)
        code = pandocr_cli.main(arguments if rounds else [*arguments, "--once"])
        return code, len(server.posts)

    (tmp_path / "in").mkdir()
    return run


def test_scheduled_runs_parse_only_what_is_new(tmp_path, server, watch):
    folder = tmp_path / "in"
    for name in ("a.pdf", "~$plan.docx", "._a.pdf", ".hidden.pdf"):
        (folder / name).write_bytes(b"x")
    assert watch() == (0, 1)
    assert watch() == (0, 0)
    assert watch("--force") == (0, 1)
    assert watch("--force", rounds=3) == (130, 1)
    (folder / "a.pdf").write_bytes(b"changed")
    assert watch() == (0, 1)
    (tmp_path / "out/a.m.md").unlink()
    assert watch() == (0, 1)
    server.answers["/api/parse"] = [error(400, "damaged")]
    (folder / "b.pdf").write_bytes(b"x")
    assert watch() == (1, 1)
    assert watch() == (0, 0)  # Reported once. The same content cannot succeed.
    (folder / "b.pdf").write_bytes(b"repaired")
    server.answers["/api/parse"] = [{"markdown": "b"}]
    assert watch() == (0, 1)


def test_failures_that_may_pass_are_retried_less_and_less_often(tmp_path, server, watch):
    (tmp_path / "in/a.pdf").write_bytes(b"x")
    server.answers["/api/parse"] = [error(502, "truncated")]
    assert watch(rounds=40) == (130, 6)
    server.answers["/api/parse"] = [error(502, "truncated"), {"markdown": "ok"}]
    assert watch(rounds=5) == (130, 2)


def test_a_result_that_cannot_be_written_is_not_recognized_again(tmp_path, server, watch, monkeypatch):
    (tmp_path / "in/a.pdf").write_bytes(b"x")
    publish = pandocr_cli._publish_files
    monkeypatch.setattr(pandocr_cli, "_publish_files", Mock(side_effect=PermissionError("file in use")))
    code, requests = watch(rounds=9, before=lambda number: number == 4 and monkeypatch.setattr(pandocr_cli, "_publish_files", publish))
    assert requests == 1 and (tmp_path / "out/a.m.md").read_text() == "text"


def test_watch_stops_for_settings_that_waiting_cannot_repair(tmp_path, server, watch, capsys):
    server.models = [{"id": "other"}]
    assert watch(rounds=3)[0] == 1
    assert "Unknown model: m. Available: other" in capsys.readouterr().err


def test_chosen_pages_are_sent_and_written_next_to_the_whole_document(tmp_path, server, capsys):
    path = tmp_path / "report.pdf"
    path.write_bytes(b"x")
    sent = []

    def answer(request):
        sent.append(b'name="pages"' in request.content and b"2-3, 9-" in request.content)
        return httpx.Response(200, json={"markdown": "some pages" if sent[-1] else "all pages"})

    server.answers["/api/parse"] = [answer, answer]
    output = tmp_path / "out"
    base = ["parse", str(path), "--model", "m", "--output", str(output)]
    assert pandocr_cli.main(base) == 0
    assert pandocr_cli.main([*base, "--pages", "2-3, 9-"]) == 0
    assert sent == [False, True]
    (whole, part), _ = lines(capsys)
    assert (output / whole["markdown"]).read_text(encoding="utf-8").strip() == "all pages"
    assert (output / part["markdown"]).read_text(encoding="utf-8").strip() == "some pages"
    assert part["markdown"] == "report.m.p2-3_9-.md"
