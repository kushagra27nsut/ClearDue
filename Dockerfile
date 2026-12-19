# ClearDue - Render Free / Docker deployment
# Build context: repository root (D:\Projects\ClearDue)

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Install Python dependencies first for better layer caching.
COPY backend/requirements.txt /app/backend/requirements.txt
RUN python -m pip install --upgrade pip && \
    python -m pip install -r /app/backend/requirements.txt

# Copy only application source/assets needed at runtime.
COPY backend/app /app/backend/app
COPY backend/scripts /app/backend/scripts
COPY sample_documents /app/sample_documents
COPY README.md /app/README.md
COPY .env.example /app/.env.example

# Non-secret default; Render injects PORT and production env vars.
ENV APP_ENV=production \
    STORAGE_BACKEND=local \
    UPLOAD_DIR=/tmp/uploads

WORKDIR /app/backend
EXPOSE 8010

# Single worker for Render Free / small memory footprint.
# Render provides PORT. Proxy headers are enabled; restrict trusted proxy IPs via
# FORWARDED_ALLOW_IPS env var in real deployments if needed. Default is loopback-only.
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8010} --workers 1 --proxy-headers --forwarded-allow-ips=${FORWARDED_ALLOW_IPS:-127.0.0.1}"]
