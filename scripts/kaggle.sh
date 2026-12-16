#!/usr/bin/env bash
# Run the summarisation step on a free Kaggle GPU (see kaggle/summarize_kernel.py).
#
#   bash scripts/kaggle.sh dataset          export the input from data/kbo.db and upload it
#                                           (with any results already downloaded, so a new
#                                           run skips those companies)
#   bash scripts/kaggle.sh run [LIMIT]      start the kernel; LIMIT = companies, for a trial
#   bash scripts/kaggle.sh status           state of the last run
#   bash scripts/kaggle.sh output           download results and log to data/kaggle/output/
#
# Needs a Kaggle account with a verified phone number (internet in the kernel) and an
# API token in ~/.kaggle/ (access_token or kaggle.json). The kernel uses the code of the commit you have checked out,
# so push it first. Everything is private.
set -euo pipefail
cd "$(dirname "$0")/.."

KAGGLE="uvx --quiet --python 3.12 --with six kaggle"   # the CLI misses its six dependency
WORK=data/kaggle
DATASET_SLUG=nacebel-summarize-input
KERNEL_SLUG=nacebel-summarize

user="${KAGGLE_USERNAME:-$($KAGGLE config view | sed -n 's/^- username: //p')}"
[ -n "$user" ] || { echo "no Kaggle username: add an API token to ~/.kaggle/"; exit 1; }

case "${1:-}" in
  dataset)
    mkdir -p "$WORK/dataset"
    rm -f "$WORK"/dataset/*.jsonl "$WORK"/dataset/*.jsonl.gz
    uv run --frozen nacebel summarize-export "$WORK/dataset/summarize_input.jsonl.gz"
    cp "$WORK"/output/summaries_*.jsonl "$WORK/dataset/" 2>/dev/null || true
    cat > "$WORK/dataset/dataset-metadata.json" <<EOF
{"title": "nacebel summarize input", "id": "$user/$DATASET_SLUG", "licenses": [{"name": "other"}]}
EOF
    if $KAGGLE datasets status "$user/$DATASET_SLUG" >/dev/null 2>&1; then
      $KAGGLE datasets version -p "$WORK/dataset" -m "update $(date +%F)"
    else
      $KAGGLE datasets create -p "$WORK/dataset"
    fi
    ;;
  run)
    limit="${2:-None}"
    commit=$(git rev-parse HEAD)
    git fetch -q origin main
    git merge-base --is-ancestor "$commit" origin/main || { echo "push commit $commit first"; exit 1; }
    mkdir -p "$WORK/kernel"
    sed -e "s/^COMMIT = \"main\"/COMMIT = \"$commit\"/" -e "s/^LIMIT = None/LIMIT = $limit/" \
      kaggle/summarize_kernel.py > "$WORK/kernel/summarize_kernel.py"
    cat > "$WORK/kernel/kernel-metadata.json" <<EOF
{"id": "$user/$KERNEL_SLUG", "title": "nacebel summarize", "code_file": "summarize_kernel.py",
 "language": "python", "kernel_type": "script", "is_private": true,
 "enable_gpu": true, "enable_internet": true,
 "dataset_sources": ["$user/$DATASET_SLUG"], "competition_sources": [], "kernel_sources": []}
EOF
    $KAGGLE kernels push -p "$WORK/kernel"
    ;;
  status)
    $KAGGLE kernels status "$user/$KERNEL_SLUG"
    ;;
  output)
    mkdir -p "$WORK/output"
    $KAGGLE kernels output "$user/$KERNEL_SLUG" -p "$WORK/output"
    ls -l "$WORK/output"
    ;;
  *)
    sed -n '2,13p' "$0"; exit 1
    ;;
esac
