FROM debian:bookworm-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    TEMP_WORK_DIR=/tmp/convera-jobs \
    HEALTH_HOST=0.0.0.0 \
    HEALTH_PORT=8087

RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 \
    python3-pip \
    python3-venv \
    python3-uno \
    libreoffice-core \
    libreoffice-writer \
    libreoffice-calc \
    libreoffice-impress \
    fonts-liberation \
    fonts-crosextra-carlito \
    fonts-crosextra-caladea \
    fonts-noto-core \
    fonts-noto-color-emoji \
    fonts-dejavu-core \
    libgomp1 \
    libgl1 \
    libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

COPY 99-convera-fonts.conf /etc/fonts/conf.d/99-convera-fonts.conf
RUN fc-cache -f

RUN python3 -m venv /opt/venv \
    && echo "/usr/lib/python3/dist-packages" > /opt/venv/lib/python3.11/site-packages/system_uno.pth
ENV PATH="/opt/venv/bin:$PATH"

WORKDIR /app
COPY pyproject.toml README.md ./
COPY convera_engine ./convera_engine
COPY tests ./tests

RUN pip install --upgrade pip && pip install ".[dev]" \
    && python3 -c "from rapidocr_onnxruntime import RapidOCR; RapidOCR()"

RUN groupadd -g 10001 convera && useradd -u 10001 -g convera -m -s /bin/sh convera \
    && mkdir -p /tmp/convera-jobs \
    && chown -R convera:convera /app /tmp/convera-jobs

USER convera
EXPOSE 8087

HEALTHCHECK --interval=20s --timeout=5s --start-period=25s --retries=3 \
  CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.getenv(\"HEALTH_PORT\", \"8087\")}/health', timeout=3)"

CMD ["python", "-m", "convera_engine.main"]
