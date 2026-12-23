import base64
import json
from pathlib import Path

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
    with pytest.raises(KeyboardInterrupt):
        pandocr_cli.main(["watch", str(tmp_path), "--output", str(tmp_path)])
    assert (tmp_path / "scan.remote.md").read_text() == "ok"


def test_failed_watch_update_does_not_mix_new_images_with_old_text(tmp_path):
    path = tmp_path / "scan.pdf"
    previous = {"markdown": "old", "images": {"x.png": "b2xk"}}
    pandocr_cli.write_result(tmp_path, path, "model", previous, 1)
    new = {"markdown": "new", "images": {"x.png": "bmV3", "bad.png": "!"}}
    with pytest.raises(ValueError, match="Invalid base64"):
        pandocr_cli.write_result(tmp_path, path, "model", new, 2)
    assert (tmp_path / "scan.model.assets" / "x.png").read_bytes() == b"old"
    assert (tmp_path / "scan.model.md").read_text() == "old"
    assert json.loads((tmp_path / "scan.model.json").read_text()) == previous


def test_publish_failure_restores_existing_result_and_removes_partial_files(tmp_path, monkeypatch):
    path = tmp_path / "scan.pdf"
    previous = {"markdown": "old", "images": {"x.png": "b2xk"}}
    pandocr_cli.write_result(tmp_path, path, "model", previous, 1)
    replace = Path.replace

    def busy(source, target):
        if target == tmp_path / "scan.model.md":
            raise PermissionError("file in use")
        return replace(source, target)

    monkeypatch.setattr(Path, "replace", busy)
    new = {"markdown": "new", "images": {"x.png": "bmV3", "y.png": "AA=="}}
    with pytest.raises(PermissionError):
        pandocr_cli.write_result(tmp_path, path, "model", new, 2)
    assert (tmp_path / "scan.model.assets" / "x.png").read_bytes() == b"old"
    assert not (tmp_path / "scan.model.assets" / "y.png").exists()
    assert (tmp_path / "scan.model.md").read_text() == "old"
    assert json.loads((tmp_path / "scan.model.json").read_text()) == previous


def test_compare_report_does_not_overwrite_an_engine_named_comparison(tmp_path):
    class Client:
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

    summary = pandocr_cli.write_result(tmp_path / "out", source, "pp-ocrv6", result, 1.25)

    assert summary["status"] == "success"
    assert summary["resources"] == ["sample.pp-ocrv6.assets/images/crop.png"]
    assert (tmp_path / "out" / summary["resources"][0]).read_bytes() == png
    markdown = (tmp_path / "out" / summary["markdown"]).read_text(encoding="utf-8")
    assert "sample.pp-ocrv6.assets/images/crop.png" in markdown
    assert json.loads((tmp_path / "out" / summary["json"]).read_text(encoding="utf-8")) == result


def test_cli_rewrites_each_image_once_even_when_generated_names_are_also_input_names(tmp_path):
    markdown = """<img data-src="x.png" src='x.png'> [link](x.png) ![photo](figure (1).png)"""
    images = {"x.png": "YQ==", "s.assets/x.png": "Yg==", "figure (1).png": "Yw=="}
    text, _ = pandocr_cli.write_result_images(tmp_path, "s", {"images": images}, markdown)
    assert text == """<img data-src="x.png" src='s.assets/x.png'> [link](s.assets/x.png) ![photo](s.assets/figure (1).png)"""


@pytest.mark.parametrize("name", ["../escape.png", "/absolute.png", "C:/escape.png", "images//crop.png"])
def test_write_result_rejects_unsafe_image_paths(tmp_path: Path, name: str):
    with pytest.raises(ValueError, match="Unsafe image path"):
        pandocr_cli.write_result_images(
            tmp_path,
            "sample.pp-ocrv6",
            {"images": {name: base64.b64encode(b"image").decode("ascii")}},
            "",
        )


def test_parse_files_keeps_same_named_inputs_separate_and_stable(tmp_path: Path):
    first = tmp_path / "one" / "report.pdf"
    second = tmp_path / "two" / "report.pdf"
    first.parent.mkdir()
    second.parent.mkdir()
    first.write_bytes(b"one")
    second.write_bytes(b"two")

    class Client:
        def parse(self, path, model_id, *, deploy=False):
            return {"markdown": path.read_text(encoding="utf-8")}

    used_stems: set[str] = set()
    stems_by_path: dict[str, str] = {}
    summaries = pandocr_cli.parse_files(
        Client(),
        [first, second],
        "pp-ocrv6",
        tmp_path / "out",
        False,
        used_stems=used_stems,
        stems_by_path=stems_by_path,
    )
    repeated = pandocr_cli.parse_files(
        Client(),
        [second],
        "pp-ocrv6",
        tmp_path / "out",
        False,
        used_stems=used_stems,
        stems_by_path=stems_by_path,
    )

    assert summaries[0]["markdown"] != summaries[1]["markdown"]
    assert summaries[1]["markdown"] == repeated[0]["markdown"]
    assert (tmp_path / "out" / summaries[0]["markdown"]).read_text(encoding="utf-8") == "one"
    assert (tmp_path / "out" / summaries[1]["markdown"]).read_text(encoding="utf-8") == "two"


def test_compare_continues_after_one_model_error_and_writes_report(tmp_path: Path):
    source = tmp_path / "sample.png"
    source.write_bytes(b"image")

    class Client:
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
    with pytest.raises(KeyboardInterrupt):
        pandocr_cli.main(["watch",str(tmp_path),"--recursive","--output",str(tmp_path)])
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
    monkeypatch.setattr(pandocr_cli,"compare_file",lambda *a: [{"status":"error"}])
    assert pandocr_cli.main(["compare", str(doc), "--models", "a,b"]) == 1



def test_fallback_markdown_for_legacy_payloads_with_no_layout():
    assert pandocr_cli.result_markdown({"markdown":{"text":" "}, "data":[{"markdown":"A"},
                                        {"markdown":"B"}, {"markdown":"A"}]}) == "A\n\nB"
    assert pandocr_cli.result_markdown({"layoutParsingResults":[{"markdown":"A"}, 4]}) == "A"
    assert not pandocr_cli.PandOCRClient.model_is_exclusively_ready(
        {"models":{"m":{"ready":True}}, "runningModelIds":["x"]}, "m")
