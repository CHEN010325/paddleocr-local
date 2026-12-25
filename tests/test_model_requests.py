"""What the WebUI sends to each model service: the address, the page and the options."""

import base64
import io
import json

import fitz
import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

import server

SERVICES = {
    "paddleocr-vl-1.8": "PADDLE_SERVICE_URL",
    "pp-ocrv6": "PADDLE_OCR_SERVICE_URL",
    "unlimited-ocr": "UNLIMITED_OCR_SERVICE_URL",
    "ovisocr2": "OVISOCR2_SERVICE_URL",
    "hpd-parsing": "HPD_PARSING_SERVICE_URL",
    "navidc-ocr": "NAVIDC_OCR_SERVICE_URL",
}


def document(count):
    """Pages that differ in width, so that each one can be recognized again."""
    with fitz.open() as doc:
        for index in range(count):
            doc.new_page(width=300 + index, height=400).insert_text((40, 40), f"Page {index + 1}")
        return doc.tobytes()


def sent_document(payload):
    return base64.b64decode((payload.get("file") or payload.get("image")).split(",")[-1])


@pytest.fixture
def service(monkeypatch):
    """Answers for every model and records the requests."""
    requests = []

    def respond(request):
        payload = json.loads(request.content)
        requests.append((str(request.url), payload))
        content = sent_document(payload)
        if content.startswith(b"%PDF"):
            with fitz.open(stream=content) as doc:
                names = [f"P{round(page.rect.width) - 299}" for page in doc]
        else:
            names = ["P1"]
        pages = [{"markdown": {"text": name, "images": {}}, "pageIndex": index} for index, name in enumerate(names)]
        if str(request.url) == server.PADDLE_OCR_SERVICE_URL:
            return httpx.Response(200, json={"result": {"ocrResults": [{"prunedResult": {"rec_texts": [name]}} for name in names]}})
        if str(request.url) == server.PADDLE_SERVICE_URL:
            return httpx.Response(200, json={"result": {"layoutParsingResults": pages}})
        return httpx.Response(200, json={"markdown": "\n\n".join(names), "images": {}, "layoutParsingResults": pages,
                                         "task": payload.get("task")})

    async def slot(*_):
        return "lease"

    client = httpx.AsyncClient
    monkeypatch.setattr(server, "MODEL_CATALOG_IDS", list(SERVICES))
    for name in ("UNLIMITED_OCR", "OVISOCR2", "HPD_PARSING", "NAVIDC_OCR"):
        monkeypatch.setattr(server, f"ENABLE_{name}", True)
    monkeypatch.setattr(server, "acquire_ocr_slot", slot)
    monkeypatch.setattr(server, "release_ocr_slot", slot)
    for index, name in enumerate(SERVICES.values()):
        monkeypatch.setattr(server, name, f"http://service-{index}.test/{'layout-parsing' if index == 0 else 'ocr'}")
    monkeypatch.setattr(server.httpx, "AsyncClient",
                        lambda **options: client(**{**options, "transport": httpx.MockTransport(respond)}))
    return requests


def parse(model_id, content, **options):
    client = TestClient(server.app, base_url="http://localhost")
    return client.post("/api/parse", files={"file": ("document", content)}, data={"modelId": model_id, **options})


@pytest.mark.parametrize("model_id", SERVICES)
def test_a_picture_reaches_the_service_of_the_model(service, model_id):
    picture = io.BytesIO()
    Image.new("RGB", (30, 20), "red").save(picture, format="PNG")
    response = parse(model_id, picture.getvalue())
    assert response.status_code == 200 and response.json()["markdown"].strip() == "P1", response.text
    [(url, payload)] = service
    assert url == getattr(server, SERVICES[model_id])
    assert payload["fileType"] == 1
    with Image.open(io.BytesIO(sent_document(payload))) as sent:
        assert sent.size == (30, 20) and sent.convert("RGB").getpixel((5, 5)) == (255, 0, 0)


@pytest.mark.parametrize("model_id", SERVICES)
def test_every_page_is_recognized_once_and_in_order(service, model_id):
    count = 13
    result = parse(model_id, document(count)).json()
    assert result["markdown"].split() == [f"P{index + 1}" for index in range(count)]
    assert [page["markdown"]["text"].strip() for page in result["layoutParsingResults"]] == result["markdown"].split()
    assert {url for url, _ in service} == {getattr(server, SERVICES[model_id])}


@pytest.mark.parametrize("model_id, options, expected", [
    ("paddleocr-vl-1.8", {
        "topP": "0.5", "temperature": "0.1", "minPixels": "1000", "maxPixels": "90000", "useSealRecognition": "false",
        "useChartRecognition": "true", "promptLabel": "table", "layoutThreshold": '{"0": 0.5}', "layoutUnclipRatio": "[1.0, 1.2]",
        "markdownIgnoreLabels": '["header"]', "layoutMergeBboxesMode": "large",
    }, {
        "topP": 0.5, "temperature": 0.1, "minPixels": 1000, "maxPixels": 90000, "useSealRecognition": False,
        "useChartRecognition": True, "promptLabel": "table", "layoutThreshold": {"0": 0.5}, "layoutUnclipRatio": [1.0, 1.2],
        "markdownIgnoreLabels": ["header"], "layoutMergeBboxesMode": "large",
    }),
    ("pp-ocrv6", {"useTextlineOrientation": "true", "useDocUnwarping": "true"},
     {"useTextlineOrientation": True, "useDocUnwarping": True, "visualize": False}),
    ("navidc-ocr", {"markdownIgnoreLabels": '["page_footnote"]'}, {"markdownIgnoreLabels": ["page_footnote"]}),
    ("ovisocr2", {"task": "document_markdown"}, {"task": "document_markdown"}),
])
def test_options_reach_the_service(service, model_id, options, expected):
    response = parse(model_id, document(1), **options)
    assert response.status_code == 200 and "warnings" not in response.json(), response.text
    payload = service[0][1]
    assert {name: payload.get(name) for name in expected} == expected


def test_wrong_and_unknown_options_are_named(service):
    response = parse("pp-ocrv6", document(1), layoutThreshold="high", useDocUnwarping="perhaps", modelID="secret")
    assert response.status_code == 422 and not service
    assert "layoutThreshold" in response.json()["detail"] and "useDocUnwarping" in response.json()["detail"]
    assert "perhaps" not in response.json()["detail"]
    response = parse("pp-ocrv6", document(1), maxNewTokens="5", useChartRecognitoin="true")
    assert response.json()["warnings"] == ["Unknown parameters were ignored: maxNewTokens, useChartRecognitoin"]
    client = TestClient(server.app, base_url="http://localhost")
    assert client.post("/api/parse", json=["no object"]).status_code == 422


def test_a_part_of_a_saved_document_has_the_requested_pages(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "TASK_DATA_DIR", tmp_path)
    client = TestClient(server.app, base_url="http://localhost")
    client.post("/api/tasks/task_pages1/source", files={"file": ("a.pdf", document(6), "application/pdf")})
    response = client.get("/api/tasks/task_pages1/source/pages?start_page=3&end_page=5")
    with fitz.open(stream=response.content) as doc:
        assert [round(page.rect.width) - 299 for page in doc] == [3, 4, 5]


@pytest.mark.parametrize("model_id", ["pp-ocrv6", "unlimited-ocr"])
def test_only_the_chosen_pages_are_recognized(service, model_id):
    result = parse(model_id, document(20), pages="19-, 2,4-5").json()
    assert result["markdown"].split() == ["P2", "P4", "P5", "P19", "P20"]
    assert result["pages"] == [2, 4, 5, 19, 20]
    assert "pages" not in parse(model_id, document(2)).json()


@pytest.mark.parametrize("pages", ["0", "3", "2-1", "1,,2", "first", "1-9"])
def test_pages_that_do_not_exist_are_refused(service, pages):
    response = parse("pp-ocrv6", document(2), pages=pages)
    assert response.status_code == 422 and "2 pages" in response.json()["detail"] and not service


def test_a_picture_has_no_pages_to_choose_from(service):
    picture = io.BytesIO()
    Image.new("RGB", (30, 20)).save(picture, format="PNG")
    assert parse("pp-ocrv6", picture.getvalue(), pages="1").status_code == 422


def test_saved_text_can_be_searched(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "TASK_DATA_DIR", tmp_path)
    client = TestClient(server.app, base_url="http://localhost")
    texts = {"task_contract": "Preface " * 9 + "The invoice\nnumber is ALPHA-7.", "task_letter": "Dear Straße", "task_empty": ""}
    for task_id, text in texts.items():
        task = {"id": task_id, "name": f"{task_id}.pdf", "status": "completed", "markdown": text, "batches": [],
                "images": {"a.png": base64.b64encode(b"alpha" * 9).decode()}, "ocrResults": []}
        assert client.put(f"/api/tasks/{task_id}", json=task).status_code == 200

    def found(query):
        return {task["id"]: task["excerpt"] for task in client.get("/api/tasks", params={"q": query}).json()["tasks"]}

    assert found("INVOICE  number") == {"task_contract": "…ace The invoice number is ALPHA-7."}
    assert found("letter") == {"task_letter": None}
    assert found("YWxwaGFhbHBoYW") == {}  # Text of a picture is no text of the document.
    assert len(client.get("/api/tasks?q=").json()["tasks"]) == 3
