# Stage 1: Build the React + Tailwind Web UI into static assets.
FROM node:22-alpine AS ui-builder
WORKDIR /ui
COPY ui/package.json ui/tsconfig.json ui/vite.config.ts ui/index.html ./
RUN npm install --no-audit --no-fund
COPY ui/src ./src
RUN npm run build

# Stage 2: Lean runtime image (no bundled Radarr, Sonarr, or nginx needed).
FROM ubuntu:26.04

ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
        intel-media-va-driver-non-free \
        mesa-libgallium \
        vainfo \
        ffmpeg \
        tesseract-ocr \
        tesseract-ocr-eng \
        tesseract-ocr-spa \
        tesseract-ocr-deu \
        tesseract-ocr-fra \
        tesseract-ocr-ita \
        tesseract-ocr-por \
        python3 \
        python3-pip \
        libgl1 \
        libglib2.0-0t64 \
        libvpl2 \
        libmfx-gen1.2 \
        tzdata \
        gosu \
        curl \
        tini \
    && rm -rf /var/lib/apt/lists/*

# Dedicated service user retargeted to PUID/PGID at runtime by entrypoint.sh.
RUN userdel -r ubuntu 2>/dev/null || true \
    && groupdel ubuntu 2>/dev/null || true \
    && groupadd abc \
    && useradd -M -s /usr/sbin/nologin -g abc abc

COPY requirements.txt /tmp/requirements.txt
RUN pip install --break-system-packages --no-cache-dir -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt

WORKDIR /app
COPY app/ /app/
COPY assets/abridgerr-icon.svg assets/abridgerr-icon-dark-bg.svg assets/abridgerr-logo-dark-bg.svg /app/assets/
COPY --from=ui-builder /ui/dist /app/static/

RUN mkdir -p /config && chown abc:abc /config

COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -fsS "http://127.0.0.1:${ABRIDGERR_PORT:-5656}/api/health" >/dev/null || exit 1

ENTRYPOINT ["/usr/bin/tini", "--", "/entrypoint.sh"]
CMD ["python3", "/app/server.py"]
