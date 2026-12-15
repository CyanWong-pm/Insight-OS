#!/usr/bin/env bash
set -euo pipefail
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_DIR"
export TMPDIR="$PROJECT_DIR/.insight/app/tmp"
export UV_CACHE_DIR="$PROJECT_DIR/.insight/app/cache/uv"
export PIP_CACHE_DIR="$PROJECT_DIR/.insight/app/cache/pip"
export npm_config_cache="$PROJECT_DIR/.insight/npm-cache"
mkdir -p "$TMPDIR" "$UV_CACHE_DIR" "$PIP_CACHE_DIR" "$npm_config_cache"
if [[ ! -x .venv/bin/python ]]; then
  if command -v uv >/dev/null 2>&1; then
    uv venv --python 3.12 .venv
  elif command -v python3.12 >/dev/null 2>&1; then
    python3.12 -m venv .venv
  else
    python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else "Please install Python 3.12 or uv.")'
    python3 -m venv .venv
  fi
fi
if ! .venv/bin/python -c 'import fastapi,uvicorn,bs4,bleach,markdown,markdownify,httpx,PIL,trafilatura,extruct,playwright.sync_api,fontTools,qrcode,yt_dlp' >/dev/null 2>&1; then
  if command -v uv >/dev/null 2>&1; then
    uv pip install --python .venv/bin/python -e '.[app,dev]'
  else
    .venv/bin/python -m pip install -e '.[app,dev]'
  fi
fi
if [[ ! -d web/node_modules ]]; then
  (cd web && npm ci --no-audit --no-fund)
fi
if [[ ! -f web/dist/index.html ]] || [[ -n "$(find web/src web/index.html web/package-lock.json -type f -newer web/dist/index.html -print -quit)" ]]; then
  (cd web && npm run build)
fi
exec .venv/bin/python scripts/run_app.py "$@"
