import os
import shutil
import tempfile
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response

from office_conversion import convert_document, office_extension
from upload_io import write_upload_to_path

MAX_REQUEST_BYTES = int(float(os.getenv("PANDOCR_MAX_UPLOAD_MB", "512")) * 1024 * 1024)

app = FastAPI(title="PaddleOCR Office Converter", docs_url=None, redoc_url=None, openapi_url=None)


async def write_upload(file: UploadFile, target: Path) -> None:
    await write_upload_to_path(file, target, MAX_REQUEST_BYTES)


@app.get("/health")
async def health():
    return {"status": "ok", "soffice": bool(shutil.which("soffice"))}


@app.post("/convert")
async def convert(file: UploadFile = File(...)):
    extension = office_extension(file.filename)
    if not shutil.which("soffice"):
        raise HTTPException(status_code=503, detail="LibreOffice is unavailable")
    with tempfile.TemporaryDirectory() as temp_dir:
        input_path = Path(temp_dir) / ("document" + extension)
        await write_upload(file, input_path)
        pdf = await run_in_threadpool(convert_document, input_path)
        return Response(content=pdf, media_type="application/pdf")
