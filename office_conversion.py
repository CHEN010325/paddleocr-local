"""Shared LibreOffice contract for the native Web app and converter container."""

import subprocess
from pathlib import Path

from fastapi import HTTPException


def office_extension(filename: str | None) -> str:
    extension = Path(filename or "").suffix.lower()
    if extension not in {".ppt", ".pptx", ".doc", ".docx"}:
        raise HTTPException(400, "Only .ppt, .pptx, .doc, and .docx files are supported.")
    return extension


def checked_pdf(content: bytes) -> bytes:
    if not content.startswith(b"%PDF-"):
        raise HTTPException(502, "Office conversion did not return a PDF")
    return content


def convert_document(source: Path) -> bytes:
    """Run in a worker thread. The caller owns a private temporary directory."""
    source = source.resolve()
    # LibreOffice forwards work to processes using the same profile. Sharing
    # one between requests can lose output or target an interactive session.
    profile = (source.parent / "profile").as_uri()
    command = [
        "soffice",
        f"-env:UserInstallation={profile}",
        "--headless",
        "--norestore",
        "--convert-to",
        "pdf",
        "--outdir",
        str(source.parent),
        str(source),
    ]
    try:
        result = subprocess.run(command, capture_output=True, timeout=180)
    except subprocess.TimeoutExpired as error:
        raise HTTPException(504, "File conversion timed out") from error
    if result.returncode:
        raise HTTPException(500, "Office conversion failed")
    pdf = source.with_suffix(".pdf")
    if not pdf.is_file():
        raise HTTPException(500, "PDF file not generated")
    return checked_pdf(pdf.read_bytes())
