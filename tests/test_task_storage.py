"""What happens to stored tasks when windows compete, disks fill up or files are in use."""

import errno
import os
import time

import pytest
from fastapi.testclient import TestClient

import server

TASK_ID = "task_storage"
URL = f"/api/tasks/{TASK_ID}"


@pytest.fixture
def store(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "TASK_DATA_DIR", tmp_path)
    monkeypatch.setattr(server, "API_TOKEN", "")
    monkeypatch.setattr(server.time, "sleep", lambda _: None)
    return monkeypatch, TestClient(server.app, raise_server_exceptions=False), tmp_path


def save(client, **fields):
    return client.put(URL, json={"id": TASK_ID, "name": "scan", "markdown": "text", **fields})


def test_an_outdated_window_cannot_overwrite_newer_work(store):
    _, client, _ = store
    first = save(client).json()["task"]["revision"]
    assert client.get(URL).json()["revision"] == first
    second = save(client, markdown="corrected", revision=first).json()["task"]["revision"]
    assert second == first + 1
    stale = save(client, markdown="old", revision=first)
    assert stale.status_code == 409
    assert client.get(URL).json()["markdown"] == "corrected"
    # Command line clients that know nothing about revisions keep working.
    assert save(client, markdown="script").status_code == 200


def test_a_deleted_task_is_not_brought_back_by_a_late_save(store):
    _, client, tmp_path = store
    revision = save(client).json()["task"]["revision"]
    client.delete(URL).raise_for_status()
    assert save(client, revision=revision).status_code == 410
    assert not (tmp_path / TASK_ID).exists()


def test_a_task_in_use_stays_complete_and_is_reported(store):
    monkeypatch, client, tmp_path = store
    save(client).raise_for_status()
    replace = type(tmp_path).replace

    def locked(path, target):
        if path.name == TASK_ID:
            raise PermissionError(errno.EACCES, "in use")
        return replace(path, target)

    with monkeypatch.context() as patch:
        patch.setattr(type(tmp_path), "replace", locked)
        assert client.delete(URL).status_code == 409
        assert client.delete("/api/tasks").json() == {"ok": False, "kept": [TASK_ID]}
    assert client.get(URL).json()["markdown"] == "text"
    assert client.delete("/api/tasks").json() == {"ok": True, "kept": []}
    assert client.get(URL).status_code == 404


@pytest.mark.skipif(os.name != "nt", reason="Other systems rename files that are open")
def test_a_briefly_locked_file_is_retried(monkeypatch, tmp_path):
    source, target = tmp_path / "new", tmp_path / "saved"
    source.write_text("new")
    reader = target.open("w")
    waits = []

    def release(delay):
        waits.append(delay)
        reader.close()

    monkeypatch.setattr(server.time, "sleep", release)
    server.replace_path(source, target)
    assert target.read_text() == "new"
    assert len(waits) == 1


def test_clearing_history_removes_uploads_that_never_became_tasks(store):
    _, client, tmp_path = store
    client.post("/api/tasks/task_unsaved/source", files={"file": ("a.pdf", b"%PDF")}).raise_for_status()
    other = tmp_path / "my_archive"
    other.mkdir()
    (other / "source.bin").write_bytes(b"x")
    (other / "notes.txt").write_text("keep")
    (tmp_path / "empty_folder").mkdir()
    client.delete("/api/tasks").raise_for_status()
    assert not (tmp_path / "task_unsaved").exists()
    assert (other / "notes.txt").exists() and (tmp_path / "empty_folder").exists()


def test_leftovers_of_an_earlier_run_are_removed_at_start(store):
    _, client, tmp_path = store
    save(client).raise_for_status()
    (tmp_path / TASK_ID / ".source.0123456789abcdef0123456789abcdef.tmp").write_bytes(b"x")
    trash = tmp_path / ".trash-1"
    trash.mkdir()
    (trash / "result.json").write_text("{}")
    for name in ("task_recent", "task_old"):
        client.post(f"/api/tasks/{name}/source", files={"file": ("a.pdf", b"%PDF")}).raise_for_status()
    yesterday = time.time() - 2 * server.ORPHAN_AGE_SECONDS
    os.utime(tmp_path / "task_old", (yesterday, yesterday))
    server.remove_leftover_files()
    assert sorted(path.name for path in tmp_path.iterdir()) == [server.TASK_STORE_MARKER, "task_recent", TASK_ID]
    assert not list((tmp_path / TASK_ID).glob(".source.*"))


def test_a_full_disk_is_named_and_does_not_hide_tasks(store):
    monkeypatch, client, tmp_path = store
    save(client).raise_for_status()
    (tmp_path / TASK_ID / server.TASK_SUMMARY_FILE).unlink()

    def full(*_):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(server, "write_json_file", full)
    assert [task["id"] for task in client.get("/api/tasks").json()["tasks"]] == [TASK_ID]
    response = save(client)
    assert response.status_code == 507
    assert "disk" in response.json()["detail"]
    monkeypatch.setattr(server, "_publish_task_source", full)
    assert client.post(f"{URL}/source", files={"file": ("a.pdf", b"%PDF")}).status_code == 507


def test_the_list_does_not_wait_for_a_locked_task(store):
    from threading import Thread

    _, client, _ = store
    save(client).raise_for_status()
    found = []
    with server._task_lock(TASK_ID):
        reader = Thread(target=lambda: found.extend(server.list_task_summaries()))
        reader.start()
        reader.join(5)
        assert not reader.is_alive()
    assert found[0]["id"] == TASK_ID


def test_oversized_thumbnails_of_older_versions_are_dropped(store):
    _, client, _ = store
    save(client, thumbnail="data:image/png;base64," + "A" * 300_000).raise_for_status()
    assert "thumbnail" not in client.get(URL).json()


def test_export_snapshot_survives_a_file_system_without_links(store):
    monkeypatch, client, tmp_path = store
    save(client).raise_for_status()
    source = tmp_path / TASK_ID / "source.bin"
    source.write_bytes(b"document")

    def unsupported(*_):
        raise OSError("not supported")

    monkeypatch.setattr(server.os, "link", unsupported)
    with server.task_snapshot(TASK_ID) as (task, copy):
        assert task["markdown"] == "text"
        assert copy != source and copy.read_bytes() == b"document"
    assert not copy.exists()
