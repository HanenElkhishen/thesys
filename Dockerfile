# The System — app + worker image (finding 18).
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOST=0.0.0.0 \
    PORT=3000 \
    OPPORTUNITIES_DB=/data/opportunities.db \
    OBJECT_STORAGE_DIR=/data/objects

WORKDIR /app

# postgresql-client provides pg_dump/pg_restore for scripts/backup.py.
RUN apt-get update \
 && apt-get install -y --no-install-recommends postgresql-client curl \
 && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
# cryptography/psycopg/boto3 are infra deps the parent adds to
# requirements.txt; installing them here keeps the image working either way.
RUN pip install --no-cache-dir -r requirements.txt \
      "cryptography>=42" "psycopg[binary]>=3.1" "boto3>=1.34"

COPY . .

RUN useradd --create-home --uid 10001 thesystem \
 && mkdir -p /data/objects \
 && chown -R thesystem:thesystem /app /data
USER thesystem
VOLUME ["/data"]
EXPOSE 3000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD curl -fsS "http://127.0.0.1:${PORT}/" || exit 1

CMD ["python", "app.py"]
