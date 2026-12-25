import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import fitz
import pytest
from PIL import Image

from scripts import ocr_smoke


def test_shared_fixtures_work_without_any_installed_cjk_fonts(monkeypatch, tmp_path):
    monkeypatch.setattr(ocr_smoke, "CJK_FONTS", ())
    data = ocr_smoke.document_fixtures(tmp_path)
    with fitz.open(data["cross"]) as document:
        assert len(document) == 2
        assert "Alpha" in document[0].get_text() and "Delta" in document[1].get_text()
    with Image.open(data["mixed"]) as image:
        # Neither line is blank, even on a clean Linux machine.
        assert image.crop((0, 0, 900, 170)).convert("L").getextrema()[0] < 80
        assert image.crop((0, 170, 900, 400)).convert("L").getextrema()[0] < 80
    assert data["invoice"].is_file()


def test_real_model_check_rejects_incomplete_and_misplaced_results():
    one = {"markdown": {"text": "Alpha 10 Beta 20"}}
    two = {"markdown": {"text": "Gamma 30 Delta 40"}}
    result = {"markdown": "Alpha 10 Beta 20 Gamma 30 Delta 40", "layoutParsingResults": [one, two]}
    ocr_smoke.check_response("cross", result)
    for bad in ([one], [two, one], [one, one], [two, two], [one, {}]):
        with pytest.raises(ValueError):
            ocr_smoke.check_response("cross", {**result, "layoutParsingResults": bad})
    combined = {"markdown": {"text": result["markdown"]}}
    with pytest.raises(ValueError, match="another page"):
        ocr_smoke.check_response("cross", {**result, "layoutParsingResults": [combined, two]})
    with pytest.raises(ValueError):
        ocr_smoke.check_response("cross", {**result, "markdown": "Gamma"})
    ocr_smoke.check_response("mixed", {"markdown": "HELLO WORLD 中文测试", "layoutParsingResults": [
        {"markdown": {"text": "Hello world 中 文 测 试"}}
    ]})


def test_stream_requires_one_completed_final_event():
    event = json.dumps({"type": "final", "result": {"markdown": "ok"}})
    assert ocr_smoke.stream_result(["", '{"type":"progress"}', event]) == {"markdown": "ok"}
    for lines in [[], ['{"type":"error"}'], [event, event], [event, '{}'], ['{"type":"final"}']]:
        with pytest.raises(ValueError):
            ocr_smoke.stream_result(lines)


def test_unknown_ovis_case_cannot_pass_a_zero_sample_acceptance_run(tmp_path):
    script = Path(__file__).resolve().parents[1] / "scripts" / "smoke-ovisocr3.py"
    run = subprocess.run(
        [sys.executable, str(script), "--only", "no-such-task", "--output", str(tmp_path)],
        capture_output=True, text=True, encoding="utf-8", timeout=35,
    )
    assert run.returncode != 0 and "no-such-task" in run.stderr

@pytest.mark.parametrize("model", ["pp-ocrv6", "unlimited-ocr"])
def test_command_checks_the_active_model_without_changing_runtime(monkeypatch, model):
    import httpx

    paths = []
    client = httpx.Client

    def handle(request):
        paths.append(request.url.path)
        assert request.headers["Authorization"] == "Bearer test-only"
        assert model.encode() in request.content
        rows = next(markers for stem, markers in ocr_smoke.MARKERS.items()
                    if (stem + ("page.pdf" if stem == "cross" else ".png")).encode() in request.content)
        texts = [" ".join(markers) for markers in rows]
        result = {"markdown": "\n".join(texts), "layoutParsingResults": [
            {"markdown": {"text": text}} for text in texts
        ]}
        if request.url.path == "/api/parse":
            return httpx.Response(200, json=result)
        return httpx.Response(200, text=json.dumps({"type": "final", "result": result}))

    monkeypatch.setenv("PANDOCR_API_TOKEN", "test-only")
    monkeypatch.setattr(sys, "argv", ["check", "--model", model])
    monkeypatch.setattr(httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(handle), **kw))
    ocr_smoke.main()
    pair = ["/api/parse", "/api/unlimited-ocr/stream"] if model == "unlimited-ocr" else ["/api/parse"]
    assert paths == pair * 3


def test_rejects_divergent_stream_even_if_all_markers_are_present(tmp_path):
    import httpx

    def handle(request):
        text = "HELLO WORLD 中文测试"
        result = {"markdown": text, "layoutParsingResults": [{"markdown": {"text": text}}]}
        if request.url.path.endswith("stream"):
            result["markdown"] += " repeated"
            return httpx.Response(200, json={"type": "final", "result": result})
        return httpx.Response(200, json=result)

    with httpx.Client(base_url="http://test", transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(ValueError, match="disagree"):
            ocr_smoke.run(client, "unlimited-ocr", tmp_path)


def test_fonts_fall_back_when_only_pillow_is_available(monkeypatch):
    monkeypatch.setattr(ocr_smoke, "CJK_FONTS", ())
    original = ocr_smoke.ImageFont.truetype

    def no_system_font(source, *args, **kwargs):
        if isinstance(source, str):
            raise OSError("font unavailable")
        return original(source, *args, **kwargs)

    monkeypatch.setattr(ocr_smoke.ImageFont, "truetype", no_system_font)
    assert ocr_smoke.font(18)


def test_fixture_uses_available_system_font(monkeypatch, tmp_path):
    font_file = tmp_path / "CJK.ttf"
    font_file.touch()
    monkeypatch.setattr(ocr_smoke, "CJK_FONTS", (str(font_file),))
    monkeypatch.setattr(ocr_smoke.ImageFont, "truetype", lambda path, size: (path, size))
    assert ocr_smoke.font(36, chinese=True) == (str(font_file), 36)


def test_the_formula_and_chart_checks_notice_small_mistakes(monkeypatch):
    # The script is started from its own folder.
    monkeypatch.setitem(sys.modules, "ocr_smoke", ocr_smoke)
    path = Path(__file__).resolve().parents[1] / "scripts/smoke-ovisocr3.py"
    spec = importlib.util.spec_from_file_location("smoke_ovisocr3", path)
    checks = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checks)
    for right in (r"$$E = mc^2$$", r"$$ E=m c^{2} $$", r"$$\\mathrm{E} = mc^{2}$$", "E = mc²"):
        assert checks.is_expected_formula(right), right
    for wrong in (r"$$E = mc$$", r"$$E = mc^3$$", r"$$F = mc^2$$"):
        assert not checks.is_expected_formula(wrong), wrong
    for right in ("| A | 10 | | B | 20 |", "| A | B | | 10 | 20 |"):
        assert checks.has_expected_bars(right), right
    for wrong in ("| A | 20 | | B | 10 |", "| A | B | | 20 | 10 |", "| A | 10 |", "| A | 100 | | B | 20 |"):
        assert not checks.has_expected_bars(wrong), wrong
