"""Task API integrity tests. All writes stay in a per-test scratch store."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest
from fastapi.testclient import TestClient


TASK_ID = "task_snapshot"
URL = f"/api/tasks/{TASK_ID}"


def document(text):
    return {
        "id": TASK_ID,
        "name": text,
        "status": "completed",
        "markdown": text,
        "images": {},
        "ocrResults": [{"pageIndex": 0, "markdown": {"text": text}}],
        "batches": [{"id": "first", "status": "completed", "pageCount": 1, "markdown": text}],
    }


@pytest.fixture
def store(monkeypatch, tmp_path):
    import server

    monkeypatch.setattr(server, "TASK_DATA_DIR", tmp_path)
    monkeypatch.setattr(server, "API_TOKEN", "", raising=False)
    return server, TestClient(server.app, raise_server_exceptions=False)


def assert_version(client, text):
    data = client.get(URL).raise_for_status().json()
    assert data["name"] == data["markdown"] == data["batches"][0]["markdown"] == text
    assert data["ocrResults"][0]["markdown"]["text"] == text
    assert client.get("/api/tasks").json()["tasks"][0]["name"] == text


@pytest.mark.parametrize("filename", ["task.json", "summary.json", "result.json"])
def test_failed_bundle_write_rolls_back_every_component(store, monkeypatch, filename):
    server, client = store
    client.put(URL, json=document("before")).raise_for_status()
    write = server.write_json_file

    def stop_at_component(path, payload):
        if path.name == filename:
            raise OSError("storage unavailable")
        write(path, payload)

    with monkeypatch.context() as patch:
        patch.setattr(server, "write_json_file", stop_at_component)
        assert client.put(URL, json=document("after")).status_code >= 500
    assert_version(client, "before")
    assert {p.name for p in server.task_dir_path(TASK_ID).iterdir()} == {
        "result.json",
        "task.json",
        "summary.json",
    }


def test_interrupted_write_is_recovered_on_first_list_or_read(store, monkeypatch):
    server, client = store
    client.put(URL, json=document("original")).raise_for_status()
    write = server.write_json_file

    class InterruptedProcess(BaseException):
        pass

    def interrupt(path, payload):
        if path.name == "task.json":
            raise InterruptedProcess()
        write(path, payload)

    with monkeypatch.context() as patch, pytest.raises(InterruptedProcess):
        patch.setattr(server, "write_json_file", interrupt)
        server.write_task_bundle(TASK_ID, document("interrupted"))
    assert server.list_task_summaries()[0]["name"] == "original"
    assert_version(client, "original")
    client.put(URL, json=document("next")).raise_for_status()
    assert_version(client, "next")


def test_reader_cannot_observe_new_result_with_old_metadata(store, monkeypatch):
    server, client = store
    client.put(URL, json=document("old")).raise_for_status()
    staged = Event()
    proceed = Event()
    write = server.write_json_file

    def hold_metadata(path, payload):
        if path.name == "task.json":
            staged.set()
            assert proceed.wait(5)
        write(path, payload)

    monkeypatch.setattr(server, "write_json_file", hold_metadata)
    with ThreadPoolExecutor(max_workers=2) as pool:
        writer = pool.submit(server.write_task_bundle, TASK_ID, document("new"))
        try:
            assert staged.wait(5)
            reader = pool.submit(client.get, URL)
            try:
                result = reader.result(timeout=0.2)
            except TimeoutError:
                result = None
        finally:
            proceed.set()
        writer.result(timeout=5)
        data = (result or reader.result(timeout=5)).raise_for_status().json()
        assert data["name"] == data["markdown"]
    assert_version(client, "new")


@pytest.mark.parametrize(
    "body",
    [
        b"{",
        b'{"id":"task_snapshot","batches":"bad"}',
        b'{"id":"task_snapshot","batches":[null]}',
        b'{"id":"task_snapshot","batches":[{"status":"completed","pageCount":"many"}]}',
        b'{"id":"task_snapshot","batches":[{"id":"b"},{"id":"b"}]}',
        b'{"id":"task_snapshot","markdown":[]}',
        b'{"id":"task_snapshot","updatedAt":NaN}',
    ],
)
def test_malformed_update_never_overwrites_a_valid_document(store, body):
    _, client = store
    client.put(URL, json=document("before")).raise_for_status()
    result = client.put(URL, content=body, headers={"Content-Type": "application/json"})
    assert result.status_code in {400, 422}
    assert_version(client, "before")


def test_corrupt_summary_is_rebuilt_but_missing_declared_results_are_not_silently_emptied(store):
    server, client = store
    client.put(URL, json=document("recoverable")).raise_for_status()
    (server.task_dir_path(TASK_ID) / server.TASK_SUMMARY_FILE).write_text("truncated")
    assert_version(client, "recoverable")
    result = server.task_result_path(TASK_ID)
    result.write_text("broken")
    assert client.get(URL).status_code == 500
    result.unlink()
    assert client.get(URL).status_code == 500
    assert client.get(URL + "/export/docx").status_code == 500
    before = server.task_file_path(TASK_ID).read_bytes()
    assert client.put(URL, json={"id": TASK_ID, "_preserveResult": True}).status_code == 500
    assert server.task_file_path(TASK_ID).read_bytes() == before
    assert client.get(URL).status_code == 500


def test_metadata_update_preserves_legacy_embedded_results_before_first_list(store):
    server, client = store
    legacy = document("original")
    server.write_json_file(server.task_file_path(TASK_ID), legacy)
    client.put(URL, json={
        "id": TASK_ID, "name": "renamed", "_preserveResult": True,
        "batches": [{"id": "first", "status": "completed", "pageCount": 1}],
    }).raise_for_status()
    saved = client.get(URL).raise_for_status().json()
    assert saved["name"] == "renamed"
    assert saved["markdown"] == saved["batches"][0]["markdown"] == "original"
    assert saved["ocrResults"] == legacy["ocrResults"]
    assert client.get("/api/tasks").json()["tasks"][0]["hasMarkdown"] is True


def test_metadata_and_list_do_not_revive_or_discard_sidecar_results(store):
    server, client = store
    client.put(URL, json={"id": TASK_ID}).raise_for_status()
    server.write_json_file(server.task_result_path(TASK_ID), {"markdown": "obsolete"})
    client.put(URL, json={"id": TASK_ID, "_preserveResult": True}).raise_for_status()
    assert client.get(URL).json()["markdown"] == ""

    client.put(URL, json=document("saved")).raise_for_status()
    metadata = server.task_file_path(TASK_ID)
    server.write_json_file(metadata, {**server.read_task_file(metadata), "detailLoaded": False})
    before = server.task_result_path(TASK_ID).read_bytes()
    (server.task_dir_path(TASK_ID) / server.TASK_SUMMARY_FILE).unlink()
    assert client.get("/api/tasks").json()["tasks"][0]["name"] == "saved"
    assert server.task_result_path(TASK_ID).read_bytes() == before
    assert_version(client, "saved")


def test_preview_reads_restored_metadata_after_interrupted_write(store):
    server, client = store
    client.put(URL, json={**document("saved"), "mimeType": "application/pdf"}).raise_for_status()
    server.task_source_path(TASK_ID).write_bytes(b"original")
    meta = server.task_file_path(TASK_ID)
    server.write_json_file(meta.parent / server._TASK_JOURNAL, {"task.json": True})
    meta.replace(meta.with_name(".task.json.previous"))
    response = client.get(URL + "/source").raise_for_status()
    assert response.headers["content-type"] == "application/pdf"
    assert "saved" in response.headers["content-disposition"]


def test_searchable_export_uses_one_consistent_source_and_result(store, monkeypatch):
    server, client = store
    client.put(URL, json=document("old")).raise_for_status()
    source = server.task_source_path(TASK_ID)
    source.write_bytes(b"old")
    replacement = source.with_name("upload.tmp")
    replacement.write_bytes(b"new")
    reading = Event()
    ready = Event()

    def export(task, path):
        reading.set()
        assert ready.wait(5)
        return task["markdown"].encode() + b":" + path.read_bytes()

    monkeypatch.setattr(server, "task_exporter", lambda _: export)
    with ThreadPoolExecutor(max_workers=2) as pool:
        reader = pool.submit(server.build_task_export, TASK_ID, "searchable-pdf")
        assert reading.wait(5)
        writer = pool.submit(server._publish_task_source, TASK_ID, replacement)
        try:
            writer.result(timeout=0.2)
        except TimeoutError:
            pass
        finally:
            ready.set()
        assert reader.result(timeout=5)[0] == b"old:old"
        writer.result(timeout=5)
    assert source.read_bytes() == b"new"


def test_clear_history_keeps_unrelated_folders_and_unrecognised_metadata(store, tmp_path):
    server, client = store
    client.put(URL, json=document("normal")).raise_for_status()
    unrelated = tmp_path / "research_archives"
    unrelated.mkdir()
    (unrelated / "notes.txt").write_text("keep")
    other = tmp_path / "backup_2026"
    other.mkdir()
    server.write_json_file(other / "task.json", {"id": "elsewhere"})
    client.delete("/api/tasks").raise_for_status()
    assert (unrelated / "notes.txt").read_text() == "keep"
    assert (other / "task.json").is_file()
    assert not server.task_dir_path(TASK_ID).exists()


def test_failed_source_copy_never_publishes_a_partial_file(store, monkeypatch):
    server, _ = store
    source = server.task_source_path(TASK_ID)
    source.parent.mkdir(parents=True)
    source.write_bytes(b"document")

    def partial_copy(src, dest):
        Path(dest).write_bytes(b"doc")
        raise OSError("interrupted copy")

    with monkeypatch.context() as patch, pytest.raises(OSError):
        patch.setattr(server.shutil, "copy2", partial_copy)
        server.clone_task_source_file(TASK_ID, "task_target")
    assert not server.task_source_path("task_target").exists()
    assert not list(server.task_dir_path("task_target").iterdir())
    assert server.clone_task_source_file(TASK_ID, "task_target") == len(b"document")
