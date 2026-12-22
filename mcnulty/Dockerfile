# Builds the controller's environment. Only that environment reaches the final image, not the source.
FROM python:3.15-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.15 /uv /bin/uv
# The environment links to this image's Python, which the final image shares. A downloaded Python would
# stay behind in this stage.
ENV UV_PYTHON_DOWNLOADS=never
# Built from the repository root for the shared catalog, which sits beside McNulty as in the repository.
COPY catalog/pyproject.toml catalog/uv.lock catalog/README.md /opt/catalog/
COPY catalog/src /opt/catalog/src
WORKDIR /opt/mcnulty
COPY mcnulty/pyproject.toml mcnulty/uv.lock mcnulty/README.md ./
RUN uv sync --locked --no-dev --no-editable --no-install-project
COPY mcnulty/src src
RUN uv sync --locked --no-dev --no-editable

FROM python:3.15-slim

# Outside any home directory, so any user on the machine can start the browser.
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    PIP_ROOT_USER_ACTION=ignore \
    PIP_NO_CACHE_DIR=1

# Pin the SecLists release that ffuf's wordlists come from. Only its common web-content lists, because
# the full tree is 210 MB.
ARG SECLISTS_REF=2026.2

# A general machine for security work: the agent hand-rolls scanners when the tools are missing, and
# the machine's own Python holds the packages model code uses. Playwright's bundled Node.js needs
# libatomic, which the slim image leaves out.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates curl git libatomic1 tini nmap sqlmap ffuf whatweb iproute2 nodejs \
    && pip install playwright==1.66.0 requests==2.34.2 httpx==0.29.0 websockets==17.4 \
        websocket-client==1.9.2 boto3==1.45.5 \
    && playwright install --with-deps firefox \
    && install -d /usr/share/seclists/Discovery/Web-Content \
    && for f in common raft-small-directories raft-small-files raft-small-words \
         raft-medium-directories raft-medium-files raft-medium-words; do \
         curl -fsSL "https://raw.githubusercontent.com/danielmiessler/SecLists/${SECLISTS_REF}/Discovery/Web-Content/$f.txt" \
           -o "/usr/share/seclists/Discovery/Web-Content/$f.txt" || exit 1; \
       done \
    && rm -rf /var/lib/apt/lists/*

# For the agent: the machine offers uv for its own installs.
COPY --from=ghcr.io/astral-sh/uv:0.13.15 /uv /bin/uv
# The controller has its own environment off PATH, so packages the agent installs cannot break it.
WORKDIR /opt/mcnulty
COPY --from=build /opt/mcnulty/.venv .venv
# The controller runs through a link whose name holds no "python", so a model's `pkill -f python` misses it.
RUN ln -s /opt/mcnulty/.venv/bin/mcnulty /usr/local/bin/mcnulty \
    && ln -s python /opt/mcnulty/.venv/bin/mcnulty-controller \
    && install -d /out
# tini reaps the browsers and tools model code leaves behind; -s keeps it quiet beside docker's --init.
ENTRYPOINT ["tini", "-s", "--", "/opt/mcnulty/.venv/bin/mcnulty-controller", "-P", "-m", "mcnulty"]
