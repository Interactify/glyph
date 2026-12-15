#!/usr/bin/env bash
# One-command setup for Glyph (macOS and Linux).
# Usage:
#   ./scripts/setup.sh                  # backend, web UI, and Glyph.app / desktop shortcut
#   ./scripts/setup.sh --no-app         # skip installing Glyph.app / .desktop shortcut
#   ./scripts/setup.sh --with-electron  # also install the optional Electron wrapper
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
INSTALL_APP=1
WITH_ELECTRON=0
for arg in "$@"; do
  case "$arg" in
    --no-app) INSTALL_APP=0 ;;
    --with-electron) WITH_ELECTRON=1 ;;
    --no-electron) WITH_ELECTRON=0 ;;
    -h|--help)
      echo "Usage: ./scripts/setup.sh [--no-app] [--with-electron]"
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 1
      ;;
  esac
done

need() {
  if ! command -v "$1" >/dev/null 2>&1; then
    echo "Error: '$1' is required but was not found on PATH." >&2
    exit 1
  fi
}

need git
need node
need npm

if ! command -v tmux >/dev/null 2>&1; then
  echo "Note: 'tmux' was not found. Glyph still works, but project dev-server sessions use tmux."
fi
if ! command -v docker >/dev/null 2>&1; then
  echo "Note: 'docker' was not found. Glyph will fall back to a local headless browser."
fi

echo "==> Setting up Python backend (backend/.venv)"
cd "$ROOT/backend"
if command -v uv >/dev/null 2>&1; then
  uv venv --python 3.11 .venv 2>/dev/null || uv venv .venv
  uv pip install -e ".[dev]"
else
  need python3
  python3 -c 'import sys; assert sys.version_info >= (3, 11), f"Python 3.11+ required, found {sys.version}"'
  python3 -m venv .venv
  .venv/bin/python -m pip install --upgrade pip
  .venv/bin/pip install -e ".[dev]"
fi

echo "==> Installing Playwright Chromium"
.venv/bin/python -m playwright install chromium

echo "==> Building web UI (frontend/)"
cd "$ROOT/frontend"
npm install
npm run build

if [ "$INSTALL_APP" -eq 1 ]; then
  echo "==> Installing Glyph app shortcut"
  "$ROOT/glyph" install-app
fi

if [ "$WITH_ELECTRON" -eq 1 ]; then
  echo "==> Installing optional Electron desktop shell (electron/)"
  cd "$ROOT/electron"
  npm install
fi

cat <<'EOF'

Glyph is ready!

1. Make sure a local model server is running (Ollama, LM Studio, vLLM, llama.cpp,
   or any OpenAI-compatible /v1 endpoint).
2. Open Glyph:
   - App shortcut:  Open "Glyph" from Spotlight / Applications (or your app menu)
   - Terminal:      ./glyph app
   - Inline CLI:    ./glyph

To close Glyph cleanly, click "Quit" in the top bar (or press Ctrl+C / run ./glyph stop).
On first launch, Glyph automatically detects local model servers and lets you pick a model.
EOF
