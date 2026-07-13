#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="$ROOT/dist/lambda"
UV="${UV_BIN:-$(command -v uv || true)}"

if [[ -z "$UV" && -x "$HOME/.local/bin/uv" ]]; then
  UV="$HOME/.local/bin/uv"
fi
if [[ -z "$UV" ]]; then
  echo "uv was not found; install it or set UV_BIN" >&2
  exit 1
fi

rm -rf "$OUT"
mkdir -p "$OUT"
"$UV" pip install \
  --python-platform x86_64-manylinux2014 \
  --python-version 3.12 \
  --requirement "$ROOT/requirements.txt" \
  --target "$OUT" \
  --no-installer-metadata \
  --upgrade
cp -R "$ROOT/lambda_src/." "$OUT/"
