FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=Asia/Singapore

WORKDIR /app

# Install tzdata for IANA timezone support and ffmpeg for opus audio encoding
RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata ffmpeg \
    && rm -rf /var/lib/apt/lists/*

ARG PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/

COPY requirements.txt ./
RUN pip install --no-cache-dir -i "${PIP_INDEX_URL}" -r requirements.txt

COPY app ./app
COPY scripts ./scripts
# Keep canonical 320-poem seed outside /app/data so host volume mounts do not hide it
COPY data/poems.json ./seed/poems.json
COPY deploy/docker/entrypoint.sh ./entrypoint.sh

RUN mkdir -p /app/data /app/logs /app/backups \
    && chmod +x /app/entrypoint.sh

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python scripts/health_check.py --url http://127.0.0.1:8000/api/v1/health || exit 1

ENTRYPOINT ["/app/entrypoint.sh"]
