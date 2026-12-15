# The search browser

Glyph's default web search (`search_provider = "browser"` in Settings). It is a small service
(`service.py`) that answers `POST /search` by reading DuckDuckGo lite in **one real Chromium**. That
Chromium runs **inside a Docker container**, in a virtual display (Xvfb). No window ever opens on your
machine, and no search API or key is involved.

Why a real browser: search engines block a scraper's *fingerprint*, not your address, and headless
browsers are exactly what they detect. Measured from one machine, a headless Chromium got 0 results
on 9 of 9 queries and a headful one got 10. So Chromium runs headful here, but only on the
container's virtual display.

It does **not** solve CAPTCHAs or disguise itself. If DuckDuckGo challenges it, or shows any page the
service does not recognise as a results page, the answer is `challenged: true` with no results. Glyph
then asks its next search provider (SearXNG, then Brave if you gave it a key) instead of pretending
the web had nothing.

## You need Docker

Docker must be installed and running. Nothing else is needed: **Glyph builds and starts the container
itself** when it starts (`backend/glyph/search/container.py`), in the background, so it never delays
Glyph's startup. If Docker is not running, Glyph says so in its log and search uses the other
providers. Start Docker and restart Glyph, and it comes up.

Choosing it in Settings starts it right away, without restarting Glyph. When you choose another
search provider, Glyph does not start it.

### The first start builds an image

The first time, Glyph runs `docker build` on this directory. That is a **one-time download of about
1 GB**, the Playwright base image with its bundled browsers, including Chromium. It takes up roughly
**2 GB on disk**. Depending on your connection it takes a few minutes. Searches use the other
providers until it is ready. Later starts reuse the image and start in seconds.

The image is tagged with a hash of this directory's files (not this README). When Glyph is updated
and the service changed, the next start builds the new image and replaces the old container on its
own. Docker's layer cache keeps that rebuild small.

### What Glyph runs

```bash
docker build -t glyph-search-browser:<hash> search-browser
docker run -d --name glyph-search-browser --init --restart unless-stopped \
  -p 127.0.0.1:8890:8890 --shm-size=1g glyph-search-browser:<hash>
```

The port is published on **127.0.0.1 only**. Nothing else on your network can reach it. Glyph's
setting `search_browser_url` defaults to `http://localhost:8890`. Inside the container Chromium runs
as the image's unprivileged `pwuser`, and `--shm-size=1g` gives it the shared memory it needs.

## Stopping it

```bash
docker stop glyph-search-browser            # stop it (stays stopped until Glyph's next start)
docker rm -f glyph-search-browser           # remove the container
docker image ls glyph-search-browser        # list the images it was built from
docker image rm glyph-search-browser:<tag>  # free the disk space
```

To keep Glyph from starting it at all, choose SearXNG or Brave as the search provider in Settings,
or set `GLYPH_SEARCH_BROWSER_AUTOSTART=0` in Glyph's environment.

## How it behaves

- **One browser.** ONE Chromium and ONE page are kept alive and reused across queries. A browser
  that crashed is replaced, and the query is tried once more on the new one.
- **One query at a time.** Every request to DuckDuckGo is at least 1.5 s after the previous one.
  At most 8 queries wait; one more is answered 503 at once. A query that waited over 18 s is
  dropped with a 503, because its client gave up at 20 s.
- **Paging.** A later `page` is reached by submitting lite's own "Next Page >" form `page - 1`
  times, the way a person pages (at most page 5). The form is a POST that carries the offset `s`
  together with hidden values DuckDuckGo fills in itself, so the service clicks it instead of
  building an `s=` URL and guessing those values. When you ask for the page after the one the
  browser already shows, it clicks on from there.
- **The contract.** `POST /search {"query", "n", "page"}` returns
  `{"results": [{title, url, content, engine}], "challenged": bool}`. It returns 503 if the browser
  cannot start. `GET /health` is a liveness check.

### The base image tag

`mcr.microsoft.com/playwright/python:v1.60.0-jammy`. The backend's `pyproject.toml` asks for
`playwright>=1.48`, and its environment resolves that to **1.60.0**. The image pins the same release,
so the Python package and the Chromium build are the ones Glyph is developed against. `jammy` (Ubuntu
22.04, Python 3.10) is the family the image's `pip install` step and pinned `fastapi`/`uvicorn`
versions (`requirements.txt`, with every dependency pinned in `constraints.txt`) are written for.

The service's DuckDuckGo-reading code is a copy of `backend/glyph/search/ddg.py`, because the image
is built from this directory alone. A backend test keeps the two identical.
