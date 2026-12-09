# Office website mode in a container. Build: docker build -t pst-viewer .   Run: docker compose up -d
# Also runs as is on Railway and similar hosts (see README, "Deploy on Railway").
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PSTV_WORK_DIR=/data/work \
    PSTV_DOWNLOADS_DIR=/data/downloads

# setpriv (util-linux, already in the base image) lets the entrypoint drop from root to this user.
RUN groupadd --system --gid 10001 pstv \
 && useradd --system --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin pstv \
 && command -v setpriv
WORKDIR /app
COPY pyproject.toml README.md ./
COPY pstviewer ./pstviewer
COPY deploy/docker-entrypoint.sh /usr/local/bin/pstv-entrypoint
RUN pip install --no-cache-dir . \
 && chmod 755 /usr/local/bin/pstv-entrypoint \
 && mkdir -p /data/work /data/downloads \
 && chown pstv:pstv /data/work && chmod 700 /data/work

# The entrypoint starts as root only to prepare the work folder on a mounted volume, then runs as pstv (10001).
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import os,urllib.request,sys; sys.exit(urllib.request.urlopen('http://127.0.0.1:%s/healthz' % (os.environ.get('PSTV_PORT') or os.environ.get('PORT') or '8080'), timeout=4).status != 200)"
ENTRYPOINT ["/usr/local/bin/pstv-entrypoint"]
# Listens on PSTV_PORT, else the platform's PORT, else 8080.
CMD ["pst-viewer", "--server", "--host", "0.0.0.0"]
