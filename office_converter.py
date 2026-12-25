import os

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import Response

from office_conversion import convert_upload, find_soffice, office_extension
from upload_io import upload_chunks

MAX_REQUEST_BYTES = int(float(os.getenv("PANDOCR_MAX_UPLOAD_MB", "512")) * 1024 * 1024)

app = FastAPI(title="PaddleOCR Office Converter", docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/health")
async def health():
    return {"status": "ok", "soffice": bool(find_soffice())}


@app.post("/convert")
async def convert(file: UploadFile = File(...)):
    extension = office_extension(file.filename)
    if not find_soffice():
        raise HTTPException(status_code=503, detail="LibreOffice is unavailable")
    pdf = await convert_upload(upload_chunks(file, MAX_REQUEST_BYTES), extension)
    return Response(content=pdf, media_type="application/pdf")
