# The model proxy. Built from the repository root, because it needs the shared catalog package.
# Only the built environment reaches the final image, not the catalog's source.
FROM python:3.15-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.15 /uv /bin/uv
# The environment links to this image's Python, which the final image shares.
ENV UV_PYTHON_DOWNLOADS=never
WORKDIR /opt/catalog
COPY catalog/pyproject.toml catalog/uv.lock catalog/README.md ./
COPY catalog/src src
RUN uv sync --locked --no-dev --no-editable

FROM python:3.15-slim
COPY --from=build /opt/catalog/.venv /opt/catalog/.venv
COPY bench/src/bench/proxy.py /proxy.py
ENTRYPOINT ["/opt/catalog/.venv/bin/python", "-I", "-u", "/proxy.py"]
