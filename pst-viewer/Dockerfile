# Office website mode in a container. Build: docker build -t pst-viewer .   Run: docker compose up -d
# Also runs as is on Railway and similar hosts (see README, "Deploy on Railway").

# Stage 1: the desktop app downloads (Windows, Mac and Linux) that the website offers on its home page.
# Needs internet access. To leave them out: docker build --build-arg DOWNLOADS=0 .
# The steps are ordered so a code change rebuilds only what it must: the slow step (Python and the libraries for
# each system, a few minutes) depends only on packaging/ and is reused from the build cache until that changes.
FROM python:3.12-slim AS downloads
ARG DOWNLOADS=1
ARG UV_VERSION=0.11.24
WORKDIR /src
COPY packaging ./packaging
RUN mkdir -p /out /prepared \
 && if [ "$DOWNLOADS" = "1" ]; then \
      pip install --no-cache-dir "uv==${UV_VERSION}" \
      && python packaging/build_bundles.py --prepare /prepared --cache /tmp/pstv-build-cache \
      && rm -rf /tmp/pstv-build-cache /root/.cache; \
    fi
# The quick step: add the viewer's code and pack the downloads.
COPY pstviewer ./pstviewer
RUN if [ "$DOWNLOADS" = "1" ]; then python packaging/build_bundles.py --prepared /prepared --out /out; fi

# Stage 2: the website.
FROM python:3.12-slim

# The downloads live in the image, outside /data, so a volume mounted at /data does not hide them.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PSTV_WORK_DIR=/data/work \
    PSTV_DOWNLOADS_DIR=/opt/pst-viewer/downloads

# tesseract reads the text of scanned pictures (attached images, scans) for Ask; PSTV_OCR=0 turns it off.
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng \
 && rm -rf /var/lib/apt/lists/* \
 && tesseract --version

# setpriv (util-linux, already in the base image) lets the entrypoint drop from root to this user.
RUN groupadd --system --gid 10001 pstv \
 && useradd --system --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin pstv \
 && command -v setpriv
WORKDIR /app
# The libraries first, from pyproject.toml alone, so a code change reuses this step from the build cache.
COPY pyproject.toml ./
RUN python -c "import tomllib; print('\\n'.join(tomllib.load(open('pyproject.toml', 'rb'))['project']['dependencies']))" > /tmp/requirements.txt \
 && pip install --no-cache-dir -r /tmp/requirements.txt \
 && rm /tmp/requirements.txt \
 && mkdir -p /data/work \
 && chown pstv:pstv /data/work && chmod 700 /data/work
COPY deploy/docker-entrypoint.sh /usr/local/bin/pstv-entrypoint
COPY README.md ./
COPY pstviewer ./pstviewer
RUN pip install --no-cache-dir --no-deps . \
 && chmod 755 /usr/local/bin/pstv-entrypoint
COPY --from=downloads /out /opt/pst-viewer/downloads

# The entrypoint starts as root only to prepare the work folder on a mounted volume, then runs as pstv (10001).
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import os,urllib.request,sys; sys.exit(urllib.request.urlopen('http://127.0.0.1:%s/healthz' % (os.environ.get('PSTV_PORT') or os.environ.get('PORT') or '8080'), timeout=4).status != 200)"
ENTRYPOINT ["/usr/local/bin/pstv-entrypoint"]
# Listens on PSTV_PORT, else the platform's PORT, else 8080.
CMD ["pst-viewer", "--server", "--host", "0.0.0.0"]
