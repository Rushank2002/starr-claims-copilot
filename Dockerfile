# Single-container build for hosting (Render): the API serves the React workbench from the same origin.
# Local multi-container install stays in docker-compose.yml.

# --- stage 1: build the React app ---
FROM node:22-alpine AS web
WORKDIR /web
COPY Frontend/package.json Frontend/package-lock.json ./
RUN npm ci
COPY Frontend/ ./
# empty = call the API on the same origin
ENV VITE_API_URL=
RUN npm run build

# --- stage 2: API + worker + OCR ---
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
        libpq5 tesseract-ocr tesseract-ocr-eng tesseract-ocr-hin \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/app ./app
COPY backend/evals ./evals
COPY backend/scripts ./scripts
COPY --from=web /web/dist ./frontend

RUN useradd -m starr && chown -R starr /app
USER starr
ENV PYTHONUNBUFFERED=1 PORT=8000 FRONTEND_DIST=/app/frontend
EXPOSE 8000
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips='*'"]
