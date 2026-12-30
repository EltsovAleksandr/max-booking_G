# syntax=docker/dockerfile:1
# Closed MVP only; official multi-architecture digest checked 2026-12-30.
FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_DISABLE_PIP_VERSION_CHECK=1
ARG BOOKING_BUILD_SHA=local-test
LABEL org.opencontainers.image.revision=$BOOKING_BUILD_SHA
WORKDIR /app
COPY docker/staging/requirements.lock /tmp/requirements.lock
RUN python -m pip install --no-cache-dir --require-hashes --only-binary=:all: -r /tmp/requirements.lock \
    && groupadd --gid 10001 booking && useradd --uid 10001 --gid 10001 --no-create-home booking \
    && mkdir -p /data /backups && chown 10001:10001 /data /backups
COPY backend/__init__.py backend/auth.py backend/database.py backend/main.py backend/models.py backend/schema.py backend/schema.sql backend/staging.py /app/backend/
COPY bot/ /app/bot/
COPY miniapp/ /app/miniapp/
COPY scripts/staging_sqlite.py /app/scripts/staging_sqlite.py
USER 10001:10001
EXPOSE 8000
CMD ["python", "-m", "backend.staging", "serve"]
