"""The local and isolated Office paths must observe the same PDF contract."""

import asyncio
import io
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException, UploadFile

import office_converter
import server


def upload(extension="docx"):
    return UploadFile(file=io.BytesIO(b"sample"), filename=f"文档 A.{extension}")


@pytest.mark.parametrize("convert", [server.convert_to_pdf, office_converter.convert])
def test_per_conversion_profile_and_pdf_signature(convert, monkeypatch):
    profiles = []
    monkeypatch.setattr(server, "OFFICE_CONVERTER_URL", "")
    monkeypatch.setattr(server.shutil, "which", lambda _: "soffice")
    output = b"%PDF-1.7\nexample"

    def run(command, **kwargs):
        profile = [value for value in command if value.startswith("-env:UserInstallation=")]
        source = Path(command[-1])
        assert source.read_bytes() == b"sample"
        assert "--headless" in command and kwargs["timeout"] > 0
        profiles.append((profile, source.parent.resolve()))
        source.with_suffix(".pdf").write_bytes(output)
        return subprocess.CompletedProcess(command, 0, b"", b"")

    monkeypatch.setattr(subprocess, "run", run)

    async def concurrent():
        return await asyncio.gather(*(convert(upload(kind)) for kind in ("docx", "pptx", "doc", "ppt")))

    responses = asyncio.run(concurrent())
    assert all(r.body == output and r.media_type == "application/pdf" for r in responses)
    assert len(profiles) == len({directory for _, directory in profiles}) == 4
    for args, directory in profiles:
        assert args == ["-env:UserInstallation=" + (directory / "profile").as_uri()]
        assert not directory.exists()
    output = b"<html>conversion error</html>"
    with pytest.raises(HTTPException) as exc:
        asyncio.run(convert(upload()))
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
