"""The local and isolated Office paths must observe the same PDF contract."""

import asyncio
import errno
import io
import os
import sys
import time
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import HTTPException, UploadFile

import office_conversion
import office_converter
import server


def document(files=1, size=10):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for index in range(files):
            archive.writestr(f"part{index}.xml", b"0" * size)
    return buffer.getvalue()


def upload(extension="docx", content=None):
    content = document() if content is None else content
    return UploadFile(file=io.BytesIO(content), filename=f"文档 A.{extension}")


@pytest.mark.parametrize("convert", [server.convert_to_pdf, office_converter.convert])
def test_per_conversion_profile_and_pdf_signature(convert, monkeypatch):
    profiles = []
    monkeypatch.setattr(server, "OFFICE_CONVERTER_URL", "")
    monkeypatch.setattr(office_conversion.shutil, "which", lambda _: "soffice")
    output = b"%PDF-1.7\nexample"
    # The archive holds the time of its creation, so all uploads have to be the same one.
    original = document()
    active, busiest = 0, 0

    def run(command, _log):
        nonlocal active, busiest
        active += 1
        busiest = max(busiest, active)
        profile = [value for value in command if value.startswith("-env:UserInstallation=")]
        source = Path(command[-1])
        assert source.read_bytes() == original
        assert command[0] == "soffice" and "--headless" in command
        settings = (source.parent / "profile/user/registrymodifications.xcu").read_text(encoding="utf-8")
        assert "BlockUntrustedRefererLinks" in settings and "DisableMacrosExecution" in settings
        # It would remove every formula. scripts/smoke-cpu.py checks that with LibreOffice.
        assert "DisableActiveContent" not in settings
        profiles.append((profile, source.parent.resolve()))
        time.sleep(0.05)
        source.with_suffix(".pdf").write_bytes(output)
        active -= 1
        return 0

    monkeypatch.setattr(office_conversion, "_run_soffice", run)

    async def concurrent():
        return await asyncio.gather(*(convert(upload(kind, original)) for kind in ("docx", "pptx", "doc", "ppt")))

    responses = asyncio.run(concurrent())
    assert all(r.body == output and r.media_type == "application/pdf" for r in responses)
    assert len(profiles) == len({directory for _, directory in profiles}) == 4
    assert busiest <= office_conversion.MAX_CONVERSIONS
    for args, directory in profiles:
        assert args == ["-env:UserInstallation=" + (directory / "profile").as_uri()]
        assert not directory.exists()
    output = b"<html>conversion error</html>"
    with pytest.raises(HTTPException) as exc:
        asyncio.run(convert(upload("docx", original)))
    assert exc.value.status_code == 502


@pytest.mark.parametrize(
    "response,status",
    [
        (httpx.Response(200, content=b"not PDF"), 502),
        (httpx.Response(502, text="private converter data"), 502),
        (httpx.Response(302, headers={"Location": "/login"}), 502),
        (httpx.Response(413, json={"detail": "private converter data"}), 413),
        (httpx.ConnectError("private converter data"), 503),
        (httpx.ReadTimeout("private converter data"), 504),
    ],
)
def test_proxy_rejects_invalid_files_and_does_not_forward_internal_errors(monkeypatch, response, status):
    monkeypatch.setattr(server, "OFFICE_CONVERTER_URL", "http://converter/convert")
    post = AsyncMock(side_effect=[response])
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    with pytest.raises(HTTPException) as error:
        asyncio.run(server.convert_to_pdf(upload()))
    assert error.value.status_code == status
    assert "private converter data" not in error.value.detail
    with pytest.raises(HTTPException) as error:
        asyncio.run(server.convert_to_pdf(upload("txt")))
    assert error.value.status_code == 400
    assert post.await_count == 1


def test_stuck_conversion_stops_the_launcher_and_its_child(monkeypatch, tmp_path):
    marker = tmp_path / "alive"
    child = f"import time,pathlib\nwhile True: pathlib.Path({str(marker)!r}).write_text(str(time.time())); time.sleep(0.05)"
    launcher = f"import subprocess,sys; subprocess.Popen([sys.executable, '-c', {child!r}]).wait()"
    monkeypatch.setattr(office_conversion, "CONVERSION_TIMEOUT", 1.5)
    started = time.monotonic()
    with pytest.raises(HTTPException) as error:
        office_conversion._run_soffice([sys.executable, "-c", launcher], tmp_path / "log")
    assert error.value.status_code == 504 and time.monotonic() - started < 15
    time.sleep(0.3)
    last = marker.read_text()
    time.sleep(0.3)
    assert marker.read_text() == last


@pytest.mark.parametrize(("content", "status"), [
    (b"\xd0\xcf\x11\xe0 encrypted package", 422),
    (document(files=3), 413),
], ids=["encrypted", "exploding"])
def test_protected_damaged_and_exploding_files_never_reach_libreoffice(monkeypatch, content, status):
    monkeypatch.setattr(server, "OFFICE_CONVERTER_URL", "")
    monkeypatch.setattr(office_conversion.shutil, "which", lambda _: "soffice")
    monkeypatch.setattr(office_conversion, "MAX_UNPACKED_BYTES", 25)
    monkeypatch.setattr(office_conversion, "_run_soffice", lambda *_: pytest.fail("must not start"))
    with pytest.raises(HTTPException) as error:
        asyncio.run(server.convert_to_pdf(upload(content=content)))
    assert error.value.status_code == status


def test_failed_conversions_are_explained_to_the_user_and_logged_for_the_operator(monkeypatch, caplog):
    monkeypatch.setattr(office_conversion.shutil, "which", lambda _: "soffice")

    def run(_command, log):
        log.write_text("Error: source file could not be loaded", encoding="utf-8")
        return 0

    monkeypatch.setattr(office_conversion, "_run_soffice", run)
    with pytest.raises(HTTPException) as error:
        asyncio.run(office_converter.convert(upload("doc", b"old format")))
    assert error.value.status_code == 422 and "password" in error.value.detail
    assert "could not be loaded" in caplog.text and "could not be loaded" not in error.value.detail


def test_a_full_queue_answers_at_once_and_failed_uploads_free_their_place(monkeypatch, tmp_path):
    monkeypatch.setattr(office_conversion.shutil, "which", lambda _: "soffice")
    monkeypatch.setattr(office_conversion.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(office_converter, "MAX_REQUEST_BYTES", 5)
    with pytest.raises(HTTPException) as error:
        asyncio.run(office_converter.convert(upload()))
    assert error.value.status_code == 413
    assert office_conversion._waiting == 0 and not any(tmp_path.iterdir())
    monkeypatch.setattr(office_conversion, "MAX_WAITING", -office_conversion.MAX_CONVERSIONS)
    with pytest.raises(HTTPException) as error:
        asyncio.run(office_converter.convert(upload()))
    assert error.value.status_code == 503 and error.value.headers["Retry-After"]


def test_a_full_disk_is_reported_as_such(monkeypatch):
    monkeypatch.setattr(office_conversion.shutil, "which", lambda _: "soffice")

    def full(**_):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(office_conversion.tempfile, "mkdtemp", full)
    with pytest.raises(HTTPException) as error:
        asyncio.run(office_converter.convert(upload()))
    assert error.value.status_code == 507 and office_conversion._waiting == 0


def test_libreoffice_is_found_where_its_installers_put_it(monkeypatch, tmp_path):
    monkeypatch.setattr(office_conversion.shutil, "which", lambda _: None)
    monkeypatch.delenv("PANDOCR_SOFFICE_PATH", raising=False)
    program = tmp_path / "LibreOffice/program/soffice.exe"
    program.parent.mkdir(parents=True)
    program.touch()
    for name in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setattr(office_conversion.sys, "platform", "win32")
    assert office_conversion.find_soffice() == str(program)
    monkeypatch.setattr(office_conversion.sys, "platform", "darwin")
    monkeypatch.setattr(office_conversion.Path, "home", lambda: tmp_path)
    app = tmp_path / "Applications/LibreOffice.app/Contents/MacOS/soffice"
    app.parent.mkdir(parents=True)
    app.touch()
    if not os.path.exists("/Applications/LibreOffice.app"):
        assert office_conversion.find_soffice() == str(app)
    monkeypatch.setattr(office_conversion.sys, "platform", "linux")
    monkeypatch.setattr(office_conversion.Path, "is_file", lambda path: path.as_posix().startswith("/opt/"))
    assert Path(office_conversion.find_soffice()).as_posix() == "/opt/libreoffice/program/soffice"
    monkeypatch.undo()
    monkeypatch.setenv("PANDOCR_SOFFICE_PATH", str(program))
    assert office_conversion.find_soffice() == str(program)
    monkeypatch.setenv("PANDOCR_SOFFICE_PATH", str(tmp_path / "missing"))
    assert office_conversion.find_soffice() is None


def test_tiff_scans_are_converted_without_libreoffice(monkeypatch):
    from PIL import Image

    import fitz

    monkeypatch.setattr(office_conversion, "find_soffice", lambda: None)
    pages = [Image.new("1", (200, 100), 1) for _ in range(3)]
    buffer = io.BytesIO()
    pages[0].save(buffer, "TIFF", save_all=True, append_images=pages[1:])
    response = asyncio.run(server.convert_to_pdf(upload("TIFF", buffer.getvalue())))
    with fitz.open(stream=response.body) as doc:
        assert len(doc) == 3


@pytest.mark.parametrize("platform", ["win32", "linux", "already gone"])
def test_a_conversion_is_stopped_with_its_children(monkeypatch, platform):
    process = Mock(pid=42)
    stopped = []

    def killpg(pid, _signal):
        if platform == "already gone":
            raise ProcessLookupError
        stopped.append(pid)

    monkeypatch.setattr(office_conversion.sys, "platform", platform)
    monkeypatch.setattr(office_conversion.os, "killpg", killpg, raising=False)
    monkeypatch.setattr(office_conversion.signal, "SIGKILL", 9, raising=False)
    monkeypatch.setattr(office_conversion.subprocess, "run", lambda command, **_: stopped.append(int(command[-1])))
    office_conversion._stop_process_tree(process)
    assert stopped == ([] if platform == "already gone" else [42])
    process.kill.assert_called_once()
    process.wait.assert_called_once()


@pytest.mark.parametrize("number, status", [(errno.ENOSPC, 507), (errno.EIO, None)])
def test_a_full_disk_is_named(monkeypatch, number, status):
    monkeypatch.setattr(office_conversion.tempfile, "mkdtemp", Mock(side_effect=OSError(number, "disk")))
    monkeypatch.setattr(office_conversion.tempfile, "TemporaryDirectory", Mock(side_effect=OSError(number, "disk")))

    async def chunks():
        yield document()

    with pytest.raises(HTTPException if status else OSError) as error:
        asyncio.run(office_conversion.convert_upload(chunks(), "docx"))
    assert getattr(error.value, "status_code", None) == status
