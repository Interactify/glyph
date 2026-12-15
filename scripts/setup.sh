#!/usr/bin/env bash
# One-command setup for Glyph (macOS and Linux).
# Usage:
#   ./scripts/setup.sh                # full setup: backend, web UI, desktop app
#   ./scripts/setup.sh --no-electron  # headless / web + CLI only (skips Electron)
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SKIP_ELECTRON=0
for arg in "$@"; do
  case "$arg" in
    --no-electron) SKIP_ELECTRON=1 ;;
    -h|--help)
      echo "Usage: ./scripts/setup.sh [--no-electron]"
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

if [ "$SKIP_ELECTRON" -eq 0 ]; then
  echo "==> Installing desktop shell (electron/)"
  cd "$ROOT/electron"
  npm install
fi

cat <<'EOF'

Glyph is ready!

1. Make sure a local model server is running (Ollama, LM Studio, vLLM, llama.cpp,
   or any OpenAI-compatible /v1 endpoint).
2. Start Glyph:
   - Desktop app:  cd electron && npm start
   - Web + CLI:    ./glyph serve   (then open http://127.0.0.1:8765 or run ./glyph)

On first launch, Glyph automatically detects local model servers and lets you pick a model.
EOF
