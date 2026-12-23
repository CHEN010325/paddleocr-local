"""Bounded upload reads shared by the Web API and the Office converter."""

from collections.abc import AsyncIterator
from pathlib import Path

import anyio
from fastapi import HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool

CHUNK_SIZE = 1024 * 1024


async def upload_chunks(file: UploadFile, max_bytes: int | None) -> AsyncIterator[bytes]:
    total = 0
    while chunk := await file.read(CHUNK_SIZE):
        total += len(chunk)
        if max_bytes and max_bytes > 0 and total > max_bytes:
            raise HTTPException(
                413, f"Uploaded file is too large. Max upload size is {max_bytes / 1024 / 1024:.0f} MB."
            )
        yield chunk


async def read_upload_bytes(file: UploadFile, max_bytes: int | None = None) -> bytes:
    return b"".join([chunk async for chunk in upload_chunks(file, max_bytes)])


async def write_upload_to_path(file: UploadFile, path: Path, max_bytes: int | None = None) -> int:
    """Create a new file. The caller publishes it only after a successful close."""
    await run_in_threadpool(path.parent.mkdir, parents=True, exist_ok=True)
    stream = await run_in_threadpool(path.open, "xb")
    total = 0
    try:
        try:
            async for chunk in upload_chunks(file, max_bytes):
                total += await run_in_threadpool(stream.write, chunk)
        finally:
            with anyio.CancelScope(shield=True):
                await run_in_threadpool(stream.close)
    except BaseException:
        # Disconnects can cancel the task between chunks. On Windows the handle
        # must be closed before removing the interrupted upload.
        with anyio.CancelScope(shield=True):
            await run_in_threadpool(path.unlink, missing_ok=True)
        raise
    return total
