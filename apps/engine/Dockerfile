# dogear-engine service image.
#
# PageIndex OSS (MIT) ships no packaging metadata, so we clone it and put it on
# PYTHONPATH rather than pip-installing it. Its own requirements (litellm,
# pymupdf, ...) are installed from its requirements.txt.
FROM python:3.11-slim

# Pin the PageIndex revision for reproducible builds; override with
#   docker build --build-arg PAGEINDEX_REF=<sha> .
ARG PAGEINDEX_REF=main

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/opt/pageindex

WORKDIR /app

# System packages:
# - git: clone PageIndex OSS (no PyPI package).
# - libreoffice-writer: headless Word (.docx) -> PDF conversion (Writer only,
#   to keep the image smaller than full libreoffice).
# - ocrmypdf + tesseract-ocr + ghostscript: add a searchable text layer to
#   scanned/image-only PDFs.
# - poppler-utils: pdftotext, used to detect an existing text layer so text
#   PDFs skip OCR.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        git \
        libreoffice-writer \
        ocrmypdf \
        tesseract-ocr \
        ghostscript \
        poppler-utils \
    && rm -rf /var/lib/apt/lists/*

# Vendor PageIndex OSS and install its dependencies.
RUN git clone https://github.com/VectifyAI/PageIndex.git /opt/pageindex \
    && cd /opt/pageindex \
    && git checkout "${PAGEINDEX_REF}" \
    && pip install -r requirements.txt

# Install service dependencies.
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app

EXPOSE 8000

# OpenAI credential is provided at runtime, never baked in:
#   docker run -e OPENAI_API_KEY=... -e DOGEAR_MODEL=gpt-5-mini ...
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
