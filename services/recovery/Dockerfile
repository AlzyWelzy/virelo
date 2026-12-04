# SPDX-License-Identifier: AGPL-3.0-or-later
# Virelo recovery controller: Python standard library only, non-root, read-only root filesystem.
#
#   docker build -t virelo/recovery:local services/recovery
FROM python:3.12.16-slim-trixie
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN groupadd -g 10001 recovery && useradd -u 10001 -g 10001 -M -d /nonexistent -s /usr/sbin/nologin recovery \
    && mkdir -p /state && chown 10001:10001 /state
WORKDIR /srv
COPY recovery.py ./recovery.py
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=4 \
    CMD ["python", "-c", "import urllib.request,sys;sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health',timeout=4).status==200 else 1)"]
CMD ["python", "/srv/recovery.py"]
