FROM python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14

WORKDIR /app

# The image serves the restricted Web/API process and the isolated model
# controller. Office conversion lives in its own image.
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

COPY requirements-bootstrap.txt ./
RUN python -m pip install --no-cache-dir --require-hashes -r requirements-bootstrap.txt
COPY requirements-web.lock ./
RUN python -m pip install --no-cache-dir --require-hashes --only-binary :all: -r requirements-web.lock \
    && python -m pip check

COPY server.py .
COPY ocr_engines.py .
COPY ocr_assets.py .
COPY ocr_pages.py .
COPY office_conversion.py .
COPY upload_io.py .
COPY ocr_text_layer.py .
COPY exporters.py .
COPY controller.py .
COPY unlimited_ocr_adapter.py .
COPY ovisocr2_adapter.py .
COPY ovisocr3_config.py .
COPY ovisocr3_document.py .
COPY ovisocr3_pdf.py ovisocr3_pdf_order.py ovisocr3_tasks.py ovisocr3_inference.py ovisocr3_crosspage.py ovisocr3_reference.py requirements-ovisocr3-render.txt ./
COPY ovisocr3_assets ./ovisocr3_assets/
COPY ovisocr3_prompts ./ovisocr3_prompts/
COPY hpd_parsing_adapter.py .
COPY navidc_ocr_adapter.py .
COPY Dockerfile.ocr Dockerfile.unlimited-ocr Dockerfile.unlimited-ocr-sglang ./
COPY Dockerfile.ovisocr3 ./
COPY Dockerfile.ovisocr3-transformers ./
COPY Dockerfile.hpd-parsing-adapter ./
COPY Dockerfile.navidc-ocr ./
COPY requirements-hpd-adapter.lock start-hpd-parsing.sh ./
COPY static/ ./static/

# Embed non-secret build provenance so comparison reports can identify the
# exact application image. Runtime environment variables may override these.
ARG PANDOCR_APP_VERSION=0.2.0
ARG PANDOCR_GIT_COMMIT=
ENV PANDOCR_APP_VERSION=${PANDOCR_APP_VERSION} \
    PANDOCR_GIT_COMMIT=${PANDOCR_GIT_COMMIT} \
    PANDOCR_DOCX_FORMULA_MODE=native

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD curl -fsS http://localhost:8000/healthz || exit 1

CMD ["python", "server.py"]
