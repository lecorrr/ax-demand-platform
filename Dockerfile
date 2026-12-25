# Base images by digest, so a release is built on what was tested; Dependabot proposes newer ones.
FROM ghcr.io/astral-sh/uv:0.11.32@sha256:df4cae8f3a96d175e2e5f992e597550000edbe78fdc2594d5cd8de1a217f504c AS uv

FROM python:3.13-slim-trixie@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_DEFAULT_GROUPS=1 \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /app
# Dependencies first, so a source change does not reinstall them.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-install-project --group web
COPY . .
# The project stays a checkout under /app, with the dbt project beside it, as on a laptop.
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --group web

FROM python:3.13-slim-trixie@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f
# libgomp for LightGBM; the others are what Microsoft's driver inside mssql-python loads.
RUN apt-get update \
    && apt-get install --yes --no-install-recommends libgomp1 libltdl7 libkrb5-3 libgssapi-krb5-2 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app \
    && mkdir /data && chown 10001:10001 /data
COPY --from=build /app /app
# Which commit this is: docker build --build-arg COMMIT="$(git rev-parse --short HEAD)" .
# Every published file names it.
ARG COMMIT=""
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    AXD_COMMIT=$COMMIT \
    AXD_DATA_DIR=/data
WORKDIR /app
USER 10001:10001
ENTRYPOINT ["axd"]
CMD ["--help"]
