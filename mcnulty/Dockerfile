# Builds the controller's environment. Only that environment reaches the final image, not the source.
FROM python:3.15-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.15 /uv /bin/uv
# The environment links to this image's Python, which the final image shares. A downloaded Python would
# stay behind in this stage.
ENV UV_PYTHON_DOWNLOADS=never \
    UV_COMPILE_BYTECODE=1
WORKDIR /opt/mcnulty
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --all-extras --no-editable --no-install-project
COPY README.md ./
COPY src src
RUN uv sync --locked --no-dev --all-extras --no-editable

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
        binutils file netcat-openbsd \
    && pip install playwright==1.66.0 requests==2.34.2 httpx==0.29.0 websockets==17.4 \
        websocket-client==1.9.2 boto3==1.45.5 beautifulsoup4==4.15.0 cryptography==51.0.1 \
        PyJWT==2.15.1 \
    && playwright install --with-deps --no-shell firefox chromium \
    && install -d /usr/share/seclists/Discovery/Web-Content \
    && for f in common raft-small-directories raft-small-files raft-small-words \
         raft-medium-directories raft-medium-files raft-medium-words; do \
         curl -fsSL "https://raw.githubusercontent.com/danielmiessler/SecLists/${SECLISTS_REF}/Discovery/Web-Content/$f.txt" \
           -o "/usr/share/seclists/Discovery/Web-Content/$f.txt" || exit 1; \
       done \
    && rm -rf /var/lib/apt/lists/*
# Firefox's built-in list forces HTTPS on whole domains such as .app, and so on hosts named `app` or `web`,
# which are common names for a plain HTTP target.
RUN echo 'pref("network.stricttransportsecurity.preloadlist", false);' \
        > "$(dirname "$(find /ms-playwright -type f -name firefox)")/defaults/pref/plain-http.js"
# Chromium has the same list, and only a policy exempts names from it, each by its exact spelling. These are
# all names without a dot in Chromium's net/http/transport_security_state_static.json.
COPY <<EOF /etc/opt/chrome_for_testing/policies/managed/plain-http.json
{"HSTSPolicyBypassList": [
"amazon", "android", "app", "audible", "azure", "bank", "bing", "boo", "channel", "chrome", "dad",
"day", "dev", "eat", "esq", "fire", "fly", "foo", "fujitsu", "gle", "gmail", "google", "hangout",
"here", "hotmail", "imdb", "ing", "insurance", "kindle", "meet", "meme", "microsoft", "mov", "new",
"nexus", "office", "page", "phd", "play", "prime", "prof", "rsvp", "search", "silk", "skype", "web",
"windows", "xbox", "xn--cckwcxetd", "xn--jlq480n2rg", "youtube", "zappos", "zip"
]}
EOF
# Playwright's `launch()` looks for a smaller headless build, which ignores policies. A link there makes it
# start the full one, and the marker keeps `playwright install` from replacing it.
RUN chrome="$(find /ms-playwright -type f -name chrome)" \
    && shell="$(dirname "$chrome" \
        | sed -e 's|/chromium-|/chromium_headless_shell-|' -e 's|/chrome-linux|/chrome-headless-shell-linux|')" \
    && mkdir -p "$shell" \
    && ln -s "$chrome" "$shell/chrome-headless-shell" \
    && touch "$(dirname "$shell")/INSTALLATION_COMPLETE"
# The base image leaves the standard library uncompiled, so each new container would compile it again.
RUN python -m compileall -q /usr/local/lib/python3.15

# For the agent: the machine offers uv for its own installs.
COPY --from=build /bin/uv /bin/uv
# The controller has its own environment off PATH, so packages the agent installs cannot break it.
WORKDIR /opt/mcnulty
COPY --from=build /opt/mcnulty/.venv .venv
# The controller runs through a link whose name holds no "python", so a model's `pkill -f python` misses it.
RUN ln -s python /opt/mcnulty/.venv/bin/mcnulty-controller \
    && install -d /out
# tini reaps the browsers and tools model code leaves behind; -s keeps it quiet beside docker's --init.
ENTRYPOINT ["tini", "-s", "--", "/opt/mcnulty/.venv/bin/mcnulty-controller", "-P", "-m", "mcnulty"]
