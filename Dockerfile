# syntax=docker/dockerfile:1
# Invoice audit service: multi-stage build, non-root runtime, healthcheck = scripts/healthcheck.sh
#   docker build -t payaudit .
#   docker run --rm -v audit-output:/app/output payaudit audit     # one run
#   docker run --rm -v audit-output:/app/output payaudit health    # healthcheck

# ---------- builder: resolve and install dependencies into a virtualenv ----------
FROM python:3.12-slim AS builder
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
COPY requirements-runtime.txt .
RUN python -m venv /opt/venv \
 && /opt/venv/bin/python -m pip install --upgrade pip \
 && /opt/venv/bin/python -m pip install -r requirements-runtime.txt

# ---------- runtime: only the virtualenv and the application code ----------
FROM python:3.12-slim AS runtime
ARG GIT_COMMIT=unknown
LABEL org.opencontainers.image.title="payments-invoice-audit" \
      org.opencontainers.image.description="Invoice audit and dispute workflow (synthetic data)" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.revision="${GIT_COMMIT}"
ENV PATH=/opt/venv/bin:$PATH \
    PYTHON=/opt/venv/bin/python \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    GIT_COMMIT=${GIT_COMMIT} \
    DISABLE_LLM=1

RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --home-dir /app --shell /usr/sbin/nologin app

WORKDIR /app
COPY --from=builder /opt/venv /opt/venv
COPY src/ src/
COPY payaudit/ payaudit/
COPY scripts/ scripts/
COPY sql/ sql/
COPY config.yaml audit_rules.yaml generate_data.py ./
RUN chmod 0755 scripts/*.sh \
 && mkdir -p data output logs \
 && chown -R app:app data output logs

USER app
VOLUME ["/app/data", "/app/output", "/app/logs"]

HEALTHCHECK --interval=5m --timeout=30s --start-period=5m --retries=3 CMD ["scripts/healthcheck.sh"]
ENTRYPOINT ["scripts/entrypoint.sh"]
CMD ["scheduler"]
