FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=7860 \
    OUTPUT_DIR=/app/outputs \
    QUOTA_DB_PATH=/app/outputs/quota.sqlite3

RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg fonts-dejavu-core espeak-ng libass9 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN mkdir -p /app/outputs
EXPOSE 7860
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT}"]
