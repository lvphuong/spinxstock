# syntax=docker/dockerfile:1
# Built from the repository root (the contracts package lives outside server/):
#   docker build -f server/Dockerfile -t spinx-server .
# deploy/docker-compose.yml does this for you.

FROM python:3.13-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
# The venv is built at the path it runs from: its scripts hard-code that path.
WORKDIR /app
COPY packages/spinx-contracts /packages/spinx-contracts
COPY server/pyproject.toml server/uv.lock server/README.md /app/
RUN uv sync --frozen --no-dev --no-editable --no-install-project
COPY server/src /app/src
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.13-slim
RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin spinx \
 && mkdir -p /data/blobs && chown spinx:spinx /data/blobs
# A new named volume mounted on /data/blobs takes this directory's owner (see docker-compose.yml).
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER spinx
EXPOSE 8000
# The client address comes from nginx's X-Forwarded-For (spinx_server/proxy.py, not uvicorn's).
CMD ["uvicorn", "spinx_server.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", \
     "--no-proxy-headers", "--no-server-header"]
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]
