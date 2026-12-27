FROM python:3.12-slim-trixie

ARG NODE_VERSION=22.19.0
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=7860 \
    OUTPUT_DIR=/app/outputs \
    QUOTA_DB_PATH=/app/outputs/quota.sqlite3 \
    PRINCE_MODEL_DIR=/data/models \
    PIPER_VOICE=hi_IN-rohan-medium \
    WHISPER_MODEL=tiny \
    WHISPER_CPU_THREADS=2 \
    OMP_NUM_THREADS=2 \
    CT2_USE_EXPERIMENTAL_PACKED_GEMM=0 \
    VIDEO_PIPELINE=opensource \
    HYPERFRAMES_CACHE_DIR=/data/.cache/hyperframes \
    PRODUCER_LOW_MEMORY_MODE=1 \
    HYPERFRAMES_NO_TELEMETRY=1 \
    HYPERFRAMES_NO_UPDATE_CHECK=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl xz-utils ffmpeg fonts-dejavu-core fonts-noto-core espeak-ng libass9 \
    libnss3 libatk1.0-0t64 libatk-bridge2.0-0t64 libx11-xcb1 libxcb1 libxcomposite1 \
    libxdamage1 libxext6 libxfixes3 libxrandr2 libgbm1 libgtk-3-0t64 libasound2t64 \
    libpangocairo-1.0-0 libcups2t64 libdrm2 libxshmfence1 libglib2.0-0t64 \
    && rm -rf /var/lib/apt/lists/*

# Pin Node to a known Hyperframes-compatible release (>=22.19).
RUN set -eux; \
    case "$(dpkg --print-architecture)" in \
      amd64) NODE_ARCH=x64 ;; \
      arm64) NODE_ARCH=arm64 ;; \
      *) echo "Unsupported Node architecture" >&2; exit 1 ;; \
    esac; \
    curl -fsSLO "https://nodejs.org/dist/v${NODE_VERSION}/node-v${NODE_VERSION}-linux-${NODE_ARCH}.tar.xz"; \
    tar -xJf "node-v${NODE_VERSION}-linux-${NODE_ARCH}.tar.xz" -C /usr/local --strip-components=1; \
    rm "node-v${NODE_VERSION}-linux-${NODE_ARCH}.tar.xz"; \
    node --version; npm --version

WORKDIR /app
COPY requirements.txt requirements-open-pipeline.txt ./
RUN pip install --no-cache-dir -r requirements.txt -r requirements-open-pipeline.txt

COPY package.json ./
RUN npm install --omit=dev --no-audit --no-fund

COPY . .
RUN mkdir -p /app/outputs /data/models
EXPOSE 7860
CMD ["python", "app.py"]
