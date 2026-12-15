# The agent's browser: Playwright's own server, with each client's Chromium drawn headful into Xvfb.
#
# Glyph's BrowserTool connects with `chromium.connect(ws://127.0.0.1:8891/<secret>, expose_network=…)`. For
# each connection run-server launches a Chromium of its own and closes it when the connection ends, so
# every registry keeps its own browser and its own cookies. This is deliberately NOT a CDP endpoint
# (`connect_over_cdp`): that call takes no `expose_network` and never marks the connection remote, so
# the container's browser could not reach the person's dev server on the host's `localhost`, and
# downloads/uploads would assume the host's disk. `connect` tunnels the browser's loopback traffic back
# through Glyph's own Playwright driver on the host.
#
# The base image's Playwright follows the host's (Glyph passes PLAYWRIGHT_VERSION when it builds and
# tags the image with it): a client and a server of different major.minor refuse to talk (HTTP 428).
ARG PLAYWRIGHT_VERSION=1.60.0
FROM mcr.microsoft.com/playwright/python:v${PLAYWRIGHT_VERSION}-jammy

# Re-declared: an ARG before FROM is not visible after it.
ARG PLAYWRIGHT_VERSION
RUN apt-get update && apt-get install -y --no-install-recommends xvfb xauth socat \
    && rm -rf /var/lib/apt/lists/*
# The base image carries the browsers but not the Python package `python3 -m playwright` runs; the
# same version as the browsers (and as Glyph's own client) or the client refuses the server.
RUN pip install --no-cache-dir "playwright==${PLAYWRIGHT_VERSION}"

USER pwuser
WORKDIR /home/pwuser
EXPOSE 8891

# Two processes, on purpose:
# - run-server listens on the container's OWN loopback (127.0.0.1:8892). Bound to loopback,
#   Playwright keeps its guard on: an upgrade whose Origin is not a loopback host gets 403 and a
#   request whose Host is not one gets 403. Bound to 0.0.0.0 that guard is off, and any web page on
#   the person's machine could open ws://127.0.0.1:8891 and drive a browser in here.
# - socat forwards the published port 8891 to it, headers untouched, so the guard sees what the
#   client sent.
# GLYPH_BROWSER_PATH is the per-install secret path Glyph passes at `docker run`; without it the
# shell refuses to start run-server at all (never an unauthenticated server). run-server exits when
# stdin closes and a detached container's stdin is closed, so `tail -f /dev/null |` holds it open.
# Headful browsers draw into Xvfb and never on the host. Not in unsafe mode: a client may choose
# headless or not, but may not pass Chromium arguments.
CMD ["sh", "-c", "socat TCP-LISTEN:8891,fork,reuseaddr TCP:127.0.0.1:8892 & tail -f /dev/null | xvfb-run -a --server-args='-screen 0 1280x800x24' python3 -m playwright run-server --port 8892 --host 127.0.0.1 --path \"${GLYPH_BROWSER_PATH:?no secret path}\" --max-clients 8"]
