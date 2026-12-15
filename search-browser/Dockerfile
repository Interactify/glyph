# Glyph's search browser: one headful Chromium in a virtual display, answering POST /search.
# Built and started by Glyph itself (backend/glyph/search/container.py) — see README.md.
#
# The tag matches the Playwright the backend is installed with (backend/pyproject.toml asks for
# playwright>=1.48; the backend venv resolves it to 1.60.0), so the image's Python package and its
# bundled Chromium are the same release Glyph is developed and tested against.
FROM mcr.microsoft.com/playwright/python:v1.60.0-jammy

# A virtual display for the headful browser. The base image is made for headless runs; xvfb-run needs
# Xvfb and xauth.
RUN apt-get update \
    && apt-get install -y --no-install-recommends xvfb xauth \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt constraints.txt ./
RUN python3 -m pip install --no-cache-dir -r requirements.txt -c constraints.txt
COPY service.py .

# The image's unprivileged user: the browser visits pages from the open web.
USER pwuser
ENV PORT=8890 PYTHONUNBUFFERED=1
EXPOSE 8890

# Chromium is launched with headless=False inside this display; nothing is ever drawn on the host.
CMD ["xvfb-run", "-a", "--server-args=-screen 0 1280x800x24", "python3", "service.py"]
