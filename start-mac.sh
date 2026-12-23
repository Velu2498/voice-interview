#!/bin/bash
# Sets up the mock interview on a Mac the first time, then starts it. Safe to run again.
set -euo pipefail
cd "$(dirname "$0")/server"

stop() { printf '\n%s\n' "$1"; exit 1; }

[ "$(uname -m)" = arm64 ] || stop "This needs a Mac with Apple silicon."
[ "$(sw_vers -productVersion | cut -d. -f1)" -ge 14 ] || stop "This needs macOS 14 or later. Update macOS, then run this again."

# --- Python: use an installed one, or put a private copy in this folder ---
PYTHON_URL="https://github.com/astral-sh/python-build-standalone/releases/download/20260718/cpython-3.12.13%2B20260718-aarch64-apple-darwin-install_only_stripped.tar.gz"
PYTHON_SHA256="9a1e9e06175c10efd8378b904b07fa21bd791ab3345d7cdffeb4a76c9ff55903"
PYTHON=""
for version in 3.12 3.13 3.11; do
  for candidate in "python$version" "/Library/Frameworks/Python.framework/Versions/$version/bin/python$version" "/opt/homebrew/bin/python$version"; do
    if command -v "$candidate" >/dev/null 2>&1; then PYTHON="$candidate"; break 2; fi
  done
done
if [ -z "$PYTHON" ]; then
  PYTHON="$PWD/.python/bin/python3.12"
  if [ ! -x "$PYTHON" ]; then
    ARCHIVE=python-mac.tar.gz
    intact() { [ -f "$ARCHIVE" ] && [ "$(shasum -a 256 "$ARCHIVE" | cut -d' ' -f1)" = "$PYTHON_SHA256" ]; }
    if ! intact; then
      echo "Downloading Python 3.12 into this project's folder"
      curl -fL --connect-timeout 20 --speed-limit 1000 --speed-time 30 --retry 2 -o "$ARCHIVE" "$PYTHON_URL" ||
        stop "Couldn't download Python from GitHub. Check your internet connection, or install Python 3.12 from python.org, then run this script again."
      intact || { rm -f "$ARCHIVE"; stop "The Python download was damaged. Run this script again."; }
    fi
    echo "Unpacking Python 3.12"
    rm -rf .python && mkdir .python
    tar -xzf "$ARCHIVE" -C .python --strip-components=1
  fi
fi
"$PYTHON" --version

# --- Ollama ---
OLLAMA=""
for candidate in ollama /Applications/Ollama.app/Contents/Resources/ollama "$HOME/Applications/Ollama.app/Contents/Resources/ollama"; do
  if command -v "$candidate" >/dev/null 2>&1; then OLLAMA="$candidate"; break; fi
done

if [ -z "$OLLAMA" ]; then
  open "https://ollama.com/download"
  stop "One thing left: install Ollama from the page that just opened. Move it to Applications, open it once, then run this script again."
fi

# --- Set up ---
[ -f .env ] || printf 'LLM_MODEL=llama3.2:3b\nSTT_MODEL=base.en\n' > .env
MODEL="$(sed -n 's/^LLM_MODEL=//p' .env | tail -1)"
MODEL="${MODEL:-llama3.1:8b}"

[ -x .venv/bin/python ] || "$PYTHON" -m venv .venv
if ! cmp -s requirements.txt .venv/installed.txt; then
  echo "Installing Python packages (first time only)"
  .venv/bin/python -m pip install --disable-pip-version-check -r requirements.txt
  cp requirements.txt .venv/installed.txt
fi

ollama_up() { curl -sf -m 2 http://localhost:11434/api/tags >/dev/null; }
if ! ollama_up; then
  echo "Starting Ollama"
  open -a Ollama || true
  for _ in $(seq 45); do ollama_up && break; sleep 1; done
  ollama_up || stop "Ollama didn't start. Open the Ollama app, then run this script again."
fi
"$OLLAMA" show "$MODEL" >/dev/null 2>&1 || "$OLLAMA" pull "$MODEL"

# --- Start ---
echo "Starting. The first time, this downloads the speech models and takes a few minutes."
echo "Your browser opens when it is ready. Press Control+C here to stop."
(
  until curl -sf -m 5 http://localhost:7860/api/status >/dev/null; do sleep 1; done
  open http://localhost:7860
) &
OPENER=$!
trap 'kill $OPENER 2>/dev/null || true' EXIT
.venv/bin/python main.py
