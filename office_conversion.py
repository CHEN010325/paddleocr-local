"""Shared LibreOffice contract for the native Web app and converter container."""

import asyncio
import errno
import logging
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import zipfile
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi import HTTPException

logger = logging.getLogger(__name__)

OFFICE_EXTENSIONS = {".ppt", ".pptx", ".doc", ".docx"}
CONVERSION_TIMEOUT = max(1.0, float(os.getenv("PANDOCR_OFFICE_TIMEOUT_SECONDS", "180") or 180))
MAX_CONVERSIONS = max(1, int(os.getenv("PANDOCR_OFFICE_CONCURRENCY", "2") or 2))
MAX_WAITING = 8
MAX_UNPACKED_BYTES = 2 * 1024**3
MAX_ARCHIVE_ENTRIES = 50_000

# Documents come from other people. Opening one must not contact the servers
# it links to, and must never run its macros. DisableActiveContent is left out
# on purpose: LibreOffice counts formulas as active content and leaves them out.
PRIVATE_PROFILE = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry">
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="BlockUntrustedRefererLinks" oor:op="fuse"><value>true</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop></item>
<item oor:path="/org.openoffice.Office.Writer/Content/Update"><prop oor:name="Link" oor:op="fuse"><value>0</value></prop></item>
</oor:items>
"""

# A pool of its own keeps slow conversions from using up the threads that
# serve task files, and limits how many LibreOffice processes run at once.
_pool = ThreadPoolExecutor(max_workers=MAX_CONVERSIONS, thread_name_prefix="office")
_waiting = 0
_waiting_lock = threading.Lock()


def office_extension(filename: str | None) -> str:
    extension = Path(filename or "").suffix.lower()
    if extension not in OFFICE_EXTENSIONS:
        raise HTTPException(400, "Only .ppt, .pptx, .doc, and .docx files are supported.")
    return extension


def find_soffice() -> str | None:
    """Look where the installers put LibreOffice. They do not extend PATH."""
    if configured := os.getenv("PANDOCR_SOFFICE_PATH", "").strip():
        return configured if Path(configured).is_file() else None
    if found := shutil.which("soffice"):
        return found
    if sys.platform == "win32":
        roots = (os.getenv(name) for name in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)"))
        places = [Path(root) / "LibreOffice/program/soffice.exe" for root in roots if root]
    elif sys.platform == "darwin":
        app = "LibreOffice.app/Contents/MacOS/soffice"
        places = [Path("/Applications") / app, Path.home() / "Applications" / app]
    else:
        places = [Path("/usr/lib/libreoffice/program/soffice"), Path("/opt/libreoffice/program/soffice")]
    return next((str(place) for place in places if place.is_file()), None)


def checked_pdf(content: bytes) -> bytes:
    if not content.startswith(b"%PDF-"):
        raise HTTPException(502, "Office conversion did not return a PDF")
    return content


def _check_archive(source: Path) -> None:
    if source.suffix not in (".docx", ".pptx"):
        return
    try:
        with zipfile.ZipFile(source) as archive:
            entries = archive.infolist()
    except (zipfile.BadZipFile, ValueError) as error:
        raise HTTPException(422, "The Office file is damaged or protected by a password") from error
    if len(entries) > MAX_ARCHIVE_ENTRIES or sum(entry.file_size for entry in entries) > MAX_UNPACKED_BYTES:
        raise HTTPException(413, "The Office file is too large once unpacked")


def _stop_process_tree(process: subprocess.Popen) -> None:
    """soffice is only a launcher. Its child does the work and must stop too."""
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True)
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    process.kill()
    process.wait(10)


def _run_soffice(command: list[str], log: Path) -> int:
    # Output goes to a file: a surviving grandchild would keep a pipe open
    # and make the wait endless.
    with log.open("wb") as output:
        process = subprocess.Popen(
            command, stdin=subprocess.DEVNULL, stdout=output, stderr=output,
            start_new_session=sys.platform != "win32",
        )
        try:
            return process.wait(CONVERSION_TIMEOUT)
        except subprocess.TimeoutExpired as error:
            raise HTTPException(504, "File conversion timed out") from error
        finally:
            if process.poll() is None:
                _stop_process_tree(process)


def convert_document(source: Path) -> bytes:
    """Run in a worker thread. The caller owns a private temporary directory."""
    soffice = find_soffice()
    if not soffice:
        raise HTTPException(503, "LibreOffice is unavailable")
    source = source.resolve()
    _check_archive(source)
    # LibreOffice forwards work to processes using the same profile. Sharing
    # one between requests can lose output or target an interactive session.
    profile = source.parent / "profile"
    (profile / "user").mkdir(parents=True)
    (profile / "user/registrymodifications.xcu").write_text(PRIVATE_PROFILE, encoding="utf-8")
    log = source.parent / "soffice.log"
    command = [
        soffice,
        f"-env:UserInstallation={profile.as_uri()}",
        "--headless",
        "--norestore",
        "--convert-to",
        "pdf",
        "--outdir",
        str(source.parent),
        str(source),
    ]
    code = _run_soffice(command, log)
    pdf = source.with_suffix(".pdf")
    if code or not pdf.is_file():
        # The reason is for the operator. It may quote the document.
        logger.warning(
            "LibreOffice exited with %s: %s", code, log.read_text("utf-8", "replace").strip()[-2000:]
        )
        raise HTTPException(422, "The Office file could not be opened. It may be damaged or protected by a password")
    return checked_pdf(pdf.read_bytes())


async def convert_upload(chunks: AsyncIterator[bytes], extension: str) -> bytes:
    """Store an upload once, then convert it as soon as a slot is free."""
    global _waiting
    with _waiting_lock:
        if _waiting >= MAX_CONVERSIONS + MAX_WAITING:
            raise HTTPException(503, "Too many conversions are waiting", {"Retry-After": "30"})
        _waiting += 1

    directory = None

    def finish(_=None):
        global _waiting
        if directory:
            shutil.rmtree(directory, ignore_errors=True)
        with _waiting_lock:
            _waiting -= 1

    job = None
    try:
        directory = Path(tempfile.mkdtemp(prefix="office-"))
        source = directory / f"document{extension}"
        with source.open("xb") as stream:
            async for chunk in chunks:
                await asyncio.to_thread(stream.write, chunk)
        job = _pool.submit(convert_document, source)
        # A client that leaves must not have its files removed while the
        # conversion still reads them.
        job.add_done_callback(finish)
        return await asyncio.wrap_future(job)
    except OSError as error:
        if error.errno == errno.ENOSPC:
            raise HTTPException(507, "Not enough temporary space to convert this file") from error
        raise
    finally:
        if job is None:
            finish()
