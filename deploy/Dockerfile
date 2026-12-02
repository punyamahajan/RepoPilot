# syntax=docker/dockerfile:1.7
# Production image for the CodeImpact dashboard and Watchdog worker.
# Build from the repository root:  docker build -f deploy/Dockerfile -t codeimpact .

# ---- Stage 1: build an isolated virtual environment -------------------------------
FROM python:3.12-slim AS builder
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH
COPY deploy/requirements-cloud.txt /tmp/requirements.txt
RUN pip install --upgrade pip && pip install -r /tmp/requirements.txt \
    && find /opt/venv -name '__pycache__' -prune -exec rm -rf {} + \
    && find /opt/venv -name '*.pyc' -delete

# ---- Stage 2: minimal runtime ----------------------------------------------------
FROM python:3.12-slim AS runtime
# git: Watchdog commit detection and cloning GitHub repositories. tini: correct signal
# handling so the worker shuts down gracefully and releases its lease.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates tini \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system --gid 10001 codeimpact \
    && useradd --system --uid 10001 --gid codeimpact --home-dir /app --shell /usr/sbin/nologin codeimpact

ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    CODEIMPACT_STATE_DIR=/app/.codeimpact \
    CODEIMPACT_KEY_DIR=/run/codeimpact-keys \
    CODEIMPACT_ASK_SEMANTIC=0
WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
# Application code only (see .dockerignore): no local state, credentials or virtualenvs.
COPY --chown=codeimpact:codeimpact codeimpact/ codeimpact/
COPY --chown=codeimpact:codeimpact dashboard/ dashboard/
COPY --chown=codeimpact:codeimpact evaluation/ evaluation/
COPY --chown=codeimpact:codeimpact reports/ reports/
COPY --chown=codeimpact:codeimpact data/ data/
# Volume mount points owned by the app user, so named volumes inherit the ownership.
RUN mkdir -p /app/.codeimpact /run/codeimpact-keys \
    && chown codeimpact:codeimpact /app/.codeimpact /run/codeimpact-keys \
    && git config --system --add safe.directory '*'

USER codeimpact
EXPOSE 5050
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:5050/ready', timeout=4).status == 200 else 1)"
ENTRYPOINT ["/usr/bin/tini", "--"]
# One process keeps in-memory job state consistent; threads handle concurrency.
CMD ["gunicorn", "--bind", "0.0.0.0:5050", "--workers", "1", "--threads", "8", \
     "--timeout", "600", "--graceful-timeout", "30", "--access-logfile", "-", "dashboard.app:app"]
