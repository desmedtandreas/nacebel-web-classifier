#!/usr/bin/env bash
# One-time setup of a fresh Ubuntu 24.04 VM for the network steps of the pipeline
# (load-kbo, population, link, extract). Run it from anywhere:
#
#   curl -fsSL https://raw.githubusercontent.com/desmedtandreas/nacebel-web-classifier/main/scripts/vm_setup.sh | bash
#
# or, inside a clone of the repository:  bash scripts/vm_setup.sh
set -euo pipefail

REPO_URL="https://github.com/desmedtandreas/nacebel-web-classifier.git"
TARGET="${NACEBEL_DIR:-$HOME/nacebel-web-classifier}"

echo "== system packages"
sudo apt-get update -qq
sudo apt-get install -y -qq curl git tmux sqlite3 unzip

echo "== uv"
if ! command -v uv >/dev/null 2>&1 && [ ! -x "$HOME/.local/bin/uv" ]; then
    curl -LsSf https://astral.sh/uv/install.sh | sh
fi
export PATH="$HOME/.local/bin:$PATH"

echo "== code"
if git -C "$(pwd)" rev-parse --show-toplevel >/dev/null 2>&1 && [ -f pyproject.toml ]; then
    TARGET="$(git rev-parse --show-toplevel)"
elif [ ! -d "$TARGET/.git" ]; then
    # The folder may already exist, e.g. when the KBO zip was copied to data/ first:
    # check the code out in place instead of cloning into a fresh folder.
    mkdir -p "$TARGET"
    git -C "$TARGET" init -q -b main
    git -C "$TARGET" remote add origin "$REPO_URL"
    git -C "$TARGET" fetch -q origin main
    git -C "$TARGET" checkout -q -f -B main --track origin/main
fi
cd "$TARGET"
git pull --ff-only || true

echo "== python environment from uv.lock (network steps only, no PyTorch)"
# --frozen: install exactly the versions in uv.lock; uv picks or downloads Python >= 3.11.
uv sync --frozen --quiet

echo "== headless Chromium for the extraction fallback"
uv run --frozen playwright install --with-deps chromium

mkdir -p data/logs
echo
echo "Ready in $TARGET."
echo "Next: copy the KBO Open Data zip to $TARGET/data/, then"
echo "  tmux new -s nacebel"
echo "  bash scripts/vm_run.sh data/<KboOpenData_...>.zip"
