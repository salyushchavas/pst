# Office website mode in a container. Build: docker build -t pst-viewer .   Run: docker compose up -d
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PSTV_WORK_DIR=/data/work \
    PSTV_DOWNLOADS_DIR=/data/downloads

RUN useradd --system --uid 10001 --no-create-home pstv
WORKDIR /app
COPY pyproject.toml README.md ./
COPY pstviewer ./pstviewer
RUN pip install --no-cache-dir . \
 && mkdir -p /data/work /data/downloads \
 && chown -R pstv /data/work

USER pstv
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request,sys; sys.exit(urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=4).status != 200)"
CMD ["pst-viewer", "--server", "--host", "0.0.0.0", "--port", "8080"]
