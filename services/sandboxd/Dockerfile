# SPDX-License-Identifier: AGPL-3.0-or-later
# Virelo sandboxd: the only component allowed to create code sandboxes. FastAPI, non-root, read-only root.
#
#   docker build -t virelo/sandboxd:local services/sandboxd                 # runtime image
#   docker build --target test -t virelo/sandboxd-test:local services/sandboxd   # runtime + pytest + tests

FROM python:3.12.16-slim-trixie AS deps
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
COPY requirements.txt /tmp/requirements.txt
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-deps --require-hashes -r /tmp/requirements.txt

FROM python:3.12.16-slim-trixie AS runtime
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    HOME=/tmp
COPY --from=deps /opt/venv /opt/venv
# /projects is created here owned by 10001 so that a fresh named volume mounted there inherits the owner.
RUN groupadd -g 10001 sandboxd && useradd -u 10001 -g 10001 -M -d /tmp -s /usr/sbin/nologin sandboxd \
    && mkdir -p /projects && chown 10001:10001 /projects && chmod 0750 /projects
WORKDIR /srv
COPY app ./app
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=4 \
    CMD ["python", "-c", "import urllib.request,sys;sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health',timeout=4).status==200 else 1)"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", \
     "--no-server-header", "--no-proxy-headers", "--limit-concurrency", "128", "--timeout-graceful-shutdown", "10"]

FROM runtime AS test
USER 0
COPY requirements-test.txt /tmp/requirements-test.txt
RUN pip install --no-cache-dir --no-deps --require-hashes -r /tmp/requirements-test.txt \
    && rm /tmp/requirements-test.txt
COPY tests ./tests
COPY pytest.ini ./
USER 10001:10001
ENV SANDBOXD_NO_AUTOAPP=1
CMD ["python", "-m", "pytest", "-q", "tests", "--ignore=tests/live"]

# Default build target: the runtime image.
FROM runtime AS final
