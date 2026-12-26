FROM python:3.12-slim

# libpq for psycopg; tesseract (+Hindi) for OCR word boxes / no-LLM fallback
RUN apt-get update && apt-get install -y --no-install-recommends \
        libpq5 tesseract-ocr tesseract-ocr-eng tesseract-ocr-hin \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY evals ./evals
COPY scripts ./scripts

RUN useradd -m starr && chown -R starr /app
USER starr
ENV PYTHONUNBUFFERED=1 PORT=8000
EXPOSE 8000
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips='*'"]
