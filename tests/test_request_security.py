"""Who may call the API, how much they may send, and what every response carries."""

import json

import pytest
from fastapi.testclient import TestClient

import server


@pytest.fixture
def web(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "TASK_DATA_DIR", tmp_path)
    monkeypatch.setattr(server, "API_TOKEN", "")
    monkeypatch.setattr(server, "ENFORCE_ORIGIN_CHECK", True)
    monkeypatch.setattr(server, "CORS_ORIGINS", ["http://localhost:8000", "http://desk.example:80"])
    monkeypatch.setattr(server, "ALLOWED_HOSTS", {"pandocr-web"})
    return monkeypatch, TestClient(server.app, base_url="http://localhost:8000", raise_server_exceptions=False)


@pytest.mark.parametrize("host,status", [
    ("localhost:8000", 200), ("127.0.0.1:8000", 200), ("[::1]:8000", 200), ("192.168.1.20:8000", 200),
    ("pandocr-web:8000", 200), ("desk.example", 200), ("workspace.localhost:8000", 200),
    ("attacker.example:8000", 403), ("localhost.attacker.example", 403), ("", 403), ("[bad", 403),
])
def test_only_known_names_can_read_the_history(web, host, status):
    _, client = web
    assert client.get("/api/tasks", headers={"Host": host}).status_code == status


def test_host_names_are_not_restricted_with_a_token_or_open_cors(web):
    monkeypatch, client = web
    other = {"Host": "ocr.example.com"}
    monkeypatch.setattr(server, "API_TOKEN", "secret")
    assert client.get("/api/tasks", headers={**other, "Authorization": "Bearer secret"}).status_code == 200
    monkeypatch.setattr(server, "API_TOKEN", "")
    monkeypatch.setattr(server, "CORS_ORIGINS", ["*"])
    assert client.get("/api/tasks", headers=other).status_code == 200


def test_malformed_host_does_not_skip_the_token(web):
    monkeypatch, client = web
    monkeypatch.setattr(server, "API_TOKEN", "secret")
    for host in ("x?", "x#", "x/static"):
        assert client.get("/api/tasks", headers={"Host": host}).status_code == 401


@pytest.mark.parametrize("value,expected", [
    ("http://localhost:80", "http://localhost"),
    ("https://host.example:443/", "https://host.example"),
    ("https://host.example:80", "https://host.example:80"),
    ("http://[::1]:8000", "http://[::1]:8000"),
    ("http://host:port", ""),
])
def test_default_ports_are_equal_to_no_port(value, expected):
    assert server.normalize_origin(value) == expected


def test_writes_from_other_sites_are_rejected_with_the_setting_to_change(web):
    _, client = web
    url, task = "/api/tasks/task_origin", {"id": "task_origin"}
    assert client.put(url, json=task, headers={"Origin": "http://desk.example"}).status_code == 200
    rejected = client.put(url, json=task, headers={"Origin": "http://localhost:18000"})
    assert rejected.status_code == 403
    assert "http://localhost:18000" in rejected.json()["detail"]
    assert "PANDOCR_CORS_ORIGINS" in rejected.json()["detail"]
    assert client.put(url, json=task, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403


def test_other_sites_cannot_embed_documents_but_links_to_them_work(web):
    _, client = web
    embedded = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "no-cors"}
    assert client.get("/api/tasks", headers=embedded).status_code == 403
    assert client.get("/api/tasks", headers={**embedded, "Sec-Fetch-Mode": "navigate"}).status_code == 200


def test_preflight_is_answered_before_the_token_check(web):
    monkeypatch, client = web
    monkeypatch.setattr(server, "API_TOKEN", "secret")
    headers = {"Origin": "http://localhost:8000", "Access-Control-Request-Method": "PUT",
               "Access-Control-Request-Headers": "authorization"}
    preflight = client.options("/api/tasks/task_origin", headers=headers)
    assert preflight.status_code == 200
    denied = client.get("/api/tasks", headers={"Origin": "http://localhost:8000"})
    assert denied.status_code == 401
    # Without these the browser hides the reason from the calling page.
    assert denied.headers["access-control-allow-origin"] == "http://localhost:8000"
    assert denied.headers["x-content-type-options"] == "nosniff"
    assert "content-security-policy" in denied.headers


def test_token_with_other_characters_is_denied_not_an_error(web):
    monkeypatch, client = web
    monkeypatch.setattr(server, "API_TOKEN", "secret")
    response = client.get("/api/tasks", headers={"X-Pandocr-Token": "密码".encode()})
    assert response.status_code == 401


def test_chunked_bodies_count_towards_the_limit(web):
    monkeypatch, client = web
    monkeypatch.setattr(server, "MAX_HTTP_BODY_BYTES", 1000)

    def chunks():
        yield json.dumps({"id": "task_large"}).encode()[:-1]
        for _ in range(20):
            yield b" " * 100
        yield b"}"

    response = client.put("/api/tasks/task_large", content=chunks())
    assert response.status_code == 413
    assert "too large" in response.json()["detail"]
    declared = client.put("/api/tasks/task_large", content=b" " * 1001)
    assert declared.status_code == 413
    assert client.put("/api/tasks/task_large", json={"id": "task_large"}).status_code == 200


def test_documents_are_not_left_in_the_browser_cache(web):
    _, client = web
    client.put("/api/tasks/task_cached", json={
        "id": "task_cached", "name": "report.pdf", "originalName": "report.docx", "mimeType": "application/pdf",
    }).raise_for_status()
    client.post("/api/tasks/task_cached/source", files={"file": ("report.pdf", b"%PDF-1.7")}).raise_for_status()
    assert client.get("/api/tasks").headers["cache-control"] == "no-store"
    source = client.get("/api/tasks/task_cached/source")
    assert source.headers["cache-control"] == "private, no-cache"
    # The stored file is the PDF made from the Word document.
    assert 'filename="report.pdf"' in source.headers["content-disposition"]


def test_documentation_pages_may_load_their_viewer():
    async def page(scope, receive, send):
        await server.Response("docs")(scope, receive, send)

    client = TestClient(server.ResponseHeaders(page))
    assert "cdn.jsdelivr.net" in client.get("/docs").headers["content-security-policy"]
    assert "cdn.jsdelivr.net" not in client.get("/").headers["content-security-policy"]


def test_internal_requests_ignore_the_system_proxy_and_share_certificates(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid:3128")
    client = server.internal_client(600)
    assert not client.trust_env
    assert not client._mounts
    assert client.timeout.connect == 10 and client.timeout.read == 600
    assert server._tls_context() is server._tls_context()
    assert server.internal_client(None).timeout.read is None
