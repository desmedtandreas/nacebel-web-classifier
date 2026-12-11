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
sudo apt-get install -y -qq python3 python3-venv python3-pip git tmux sqlite3 unzip

if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
    echo "Python 3.11 or newer is required, found $(python3 --version). Use Ubuntu 24.04." >&2
    exit 1
fi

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

echo "== python environment (network steps only, no PyTorch)"
python3 -m venv .venv
# shellcheck disable=SC1091
source .venv/bin/activate
pip install -q --upgrade pip
pip install -q -e .

echo "== headless Chromium for the extraction fallback"
playwright install --with-deps chromium

mkdir -p data/logs
echo
echo "Ready in $TARGET."
echo "Next: copy the KBO Open Data zip to $TARGET/data/, then"
echo "  tmux new -s nacebel"
echo "  bash scripts/vm_run.sh data/<KboOpenData_...>.zip"
