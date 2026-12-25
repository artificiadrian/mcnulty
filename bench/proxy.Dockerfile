# The model proxy. Built from the repository root, because it needs McNulty's provider records.
# Only the built environment reaches the final image.
FROM python:3.15-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.15 /uv /bin/uv
# The environment links to this image's Python, which the final image shares.
ENV UV_PYTHON_DOWNLOADS=never
WORKDIR /opt/proxy
COPY bench/pyproject.toml bench/uv.lock ./
RUN uv sync --frozen --only-group proxy
# Install only the pure Python packages from the allowlisted context.
COPY bench/src/bench /tmp/packages/bench
COPY mcnulty/src/mcnulty /tmp/packages/mcnulty
RUN cp -R /tmp/packages/. "$(.venv/bin/python -I -c 'import sysconfig; print(sysconfig.get_path("purelib"))')/" \
    && .venv/bin/python -I -c 'import bench.proxy.server'

FROM python:3.15-slim
COPY --from=build /opt/proxy/.venv /opt/proxy/.venv
# The base image leaves this out, and each new container would compile it again.
RUN python -m compileall -q /usr/local/lib/python3.15
USER 65534
ENTRYPOINT ["/opt/proxy/.venv/bin/python", "-I", "-u", "-m", "bench.proxy.server"]
