# syntax=docker/dockerfile:1
FROM python:3.12-slim-bookworm AS base

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

FROM base AS runtime-dependencies
COPY requirements.lock ./
RUN --mount=type=secret,id=build_ca \
    if [ -f /run/secrets/build_ca ]; then \
      cat /etc/ssl/certs/ca-certificates.crt /run/secrets/build_ca > /tmp/build-certs.pem; \
      export PIP_CERT=/tmp/build-certs.pem; \
    fi && \
    python -m pip install --no-cache-dir --require-hashes -r requirements.lock && \
    python -m pip check && rm -f /tmp/build-certs.pem

FROM base AS test
COPY requirements-dev.lock ./
RUN --mount=type=secret,id=build_ca \
    if [ -f /run/secrets/build_ca ]; then \
      cat /etc/ssl/certs/ca-certificates.crt /run/secrets/build_ca > /tmp/build-certs.pem; \
      export PIP_CERT=/tmp/build-certs.pem; \
    fi && \
    python -m pip install --no-cache-dir --require-hashes -r requirements-dev.lock && \
    python -m pip check && rm -f /tmp/build-certs.pem
RUN groupadd --system migrationguard && useradd --system --gid migrationguard migrationguard \
    && chown migrationguard:migrationguard /app
COPY --chown=migrationguard:migrationguard . .
USER migrationguard
CMD ["python", "-m", "pytest", "-p", "no:cacheprovider"]

FROM base AS runtime
RUN groupadd --system migrationguard && useradd --system --gid migrationguard migrationguard
COPY --from=runtime-dependencies /opt/venv /opt/venv
COPY app ./app
COPY alembic ./alembic
COPY alembic.ini ./
USER migrationguard
EXPOSE 8000
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--no-access-log"]
