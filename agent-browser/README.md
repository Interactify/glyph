# The agent's browser

The browser the agent drives (`BrowserTool`, `backend/glyph/tools/browser.py`) runs in this Docker
container, as a headful Chromium on a virtual display (Xvfb). **No window ever opens on your
machine.**

## How it works

The container runs Playwright's own server (`playwright run-server`) under `xvfb-run`. Glyph
publishes the container's port 8891 on `127.0.0.1:8891` only, so nothing else on your network can
reach it.

**Only Glyph can use it, not other web pages.** Inside the container, run-server listens on the
container's own `127.0.0.1:8892`, and a plain forwarder (`socat`) passes port 8891 through to it
unchanged. Because run-server is bound to a loopback address, Playwright's own guard stays on:

- A WebSocket from a web page (anything with an `Origin` that is not `localhost`) is refused with a 403.
- A request whose `Host` is not a loopback name, as in DNS rebinding, is refused.

run-server also requires a secret path. Glyph generates it once per install, keeps it in
`~/.glyph/agent-browser.key` (readable by you only), and passes it to the container when it creates it.
A connection without the path is refused. Glyph uses the container only when the server on the port
reports that same path, so it never asks another program on 8891 for a browser.

- **One Chromium per connection.** Every `BrowserTool` connects on its own, and the server launches a
  separate Chromium for each connection. It closes that Chromium when the connection ends. The main
  run, each sub-agent, each plan task, the verifier and deep research each get their own browser with
  its own cookies. If Glyph stops, its connections drop and the container closes their browsers.
- **At most 8 at once** (`--max-clients 8`), sharing a 2 GB `/dev/shm`. A ninth waits up to 20
  seconds for a slot. After that it falls back to a local headless browser and says why.
- **Your machine's network.** Glyph connects with Playwright's `expose_network`. The container's
  browser reaches `localhost`, `127.0.0.1`, `*.localhost` and every name in your `/etc/hosts`
  through Glyph's own process on your machine. So `http://localhost:5173` opens your dev server,
  and `myapp.test` resolves the way it does for you. Nothing is rewritten.
- **Hosts only your Mac can reach.** Some names resolve only through your Mac's own resolver, such
  as Valet's `*.test` or an mDNS `.local` name. Some HTTPS sites use a certificate from a CA only
  your keychain trusts, such as mkcert. The container cannot open either kind. When a page fails
  there with a name or certificate error, and your Mac resolves the name, that browser moves to your
  Mac, headless, and opens the page again once. Glyph tells you when this happens, and tells the agent
  that its tabs and cookies were lost.
- **Project files.** The container cannot see your disk. A `file:` page inside the project opens on
  an address of its own instead: `http://project.glyph.localhost/<random>/<name>`. A new random part
  is made each time a file is opened. That address serves only the opened file's own folder and the
  folders below it:
  - never a file or folder whose name starts with `.` (so no `.env` and no `.git`);
  - never a folder listing, and nothing over 50 MB.
  Only the page that was opened can load its files, so another page or another site cannot. Files
  outside the project are refused, as before.
- **When the container restarts** (Docker restarts, the container is replaced), a browser that was
  open is replaced by a new one. The agent's next result says so: the open tabs, cookies and sign-ins
  were lost. If it had signed in, Glyph signs in again before the next action. If that fails, the
  action is not done.
- **Screenshots, downloads and uploads** go through the connection, so they land on and come from
  your machine as before.

## You need Docker

Glyph builds the image from this directory and starts the container itself when it starts
(`backend/glyph/tools/browser_container.py`). This happens in the background, so it never delays
startup. It never launches Docker Desktop for you.

The first start runs `docker build`. That downloads the Playwright base image, which is mostly the
same one the search browser (`search-browser/`) uses, so the extra download is small once that one
exists. The image is tagged with a hash of this directory (not this README) **and** your installed
Playwright version. Glyph's Playwright and the container's must match, so when either changes the
next start builds a new image and replaces the old container. It does not replace a container that
another Glyph on this machine (another version or install) is still using. That Glyph's pages stay
open, and this one uses a local headless browser until the container is free.

If the build fails, the notice says so and gives the build's last line of output. Glyph tries again
at most every five minutes. After two failures in a row, the wait doubles with each further failure,
up to six hours.

## When Docker is not running

The agent's browser then runs on your machine **without a window (headless)**. Glyph tells you once
in the conversation, as a notice from the run, and gives the reason. The reason is one of these:

- Docker is not running;
- the image is being built, or the container is being started;
- the container is not answering yet;
- the build failed, with its last line of output;
- another Glyph is using the container;
- something else is answering on port 8891;
- the connection failed, with its error.

If the first browser to fall back belongs to something with no conversation, such as a background
design check, you are told the next time a run's browser falls back. Some sites block headless
browsers. Glyph starts the container again in the background (at most every five minutes). A browser
that is already open stays headless until its task ends. The next browser Glyph opens uses the
container once it answers.

`GLYPH_AGENT_BROWSER=local` skips the container entirely. This is meant for tests and development.
`GLYPH_AGENT_BROWSER_AUTOSTART=0` stops Glyph from starting the container.

## Seeing it

```sh
docker ps --filter name=glyph-agent-browser
docker logs glyph-agent-browser
```

Glyph leaves the container running when it shuts down, so the next start is quick. You can stop it
with `docker stop glyph-agent-browser`. Glyph starts it again the next time it starts, or the next
time the agent opens a browser (at most every five minutes).

## The live test

`tests/backend/test_agent_browser_container_live.py` drives a real container. It runs only when
Docker is running **and** the image is already built, and it never builds the image itself. It
starts its own container on a free port and removes only that container.
