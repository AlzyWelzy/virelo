# SPDX-License-Identifier: AGPL-3.0-or-later
# Virelo browser service: FastAPI + Playwright + Chromium headless shell, non-root, read-only-root friendly.
#
#   docker build -t virelo/browser:local services/browser                 # runtime image
#   docker build --target test -t virelo/browser-test:local services/browser   # runtime + pytest + tests

FROM python:3.12.16-slim-trixie AS deps
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
COPY requirements.txt /tmp/requirements.txt
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-deps --require-hashes -r /tmp/requirements.txt

FROM python:3.12.16-slim-trixie AS runtime
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    HOME=/tmp
COPY --from=deps /opt/venv /opt/venv
# libatomic1 for Playwright's bundled Node driver; Chromium's system libraries and fonts (apt, as root at build
# time); then the Chromium headless shell matching the pinned Playwright version. Only Chromium is installed:
# no Firefox, WebKit or ffmpeg.
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends libatomic1 \
    && playwright install-deps chromium-headless-shell \
    && playwright install --only-shell chromium \
    && rm -rf /var/lib/apt/lists/* /var/cache/apt/* /tmp/* \
    && groupadd -g 10001 browser && useradd -u 10001 -g 10001 -M -d /tmp -s /usr/sbin/nologin browser \
    && chmod -R a+rX /ms-playwright
WORKDIR /srv
COPY app ./app
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=4 \
    CMD ["python", "-c", "import urllib.request,sys;sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health',timeout=4).status==200 else 1)"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", \
     "--no-server-header", "--no-proxy-headers", "--limit-concurrency", "64", "--timeout-graceful-shutdown", "10"]

FROM runtime AS test
USER 0
COPY requirements-test.txt /tmp/requirements-test.txt
RUN pip install --no-cache-dir --no-deps --require-hashes -r /tmp/requirements-test.txt \
    && rm /tmp/requirements-test.txt
COPY tests ./tests
COPY pytest.ini ./
USER 10001:10001
CMD ["python", "-m", "pytest", "-q", "tests"]

# Default build target: the runtime image.
FROM runtime AS final
