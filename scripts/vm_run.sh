#!/usr/bin/env bash
# Network steps of the pipeline, in order: load-kbo, population, link pass 1 and 2,
# extract. Meant to run inside tmux on a VM; every step is resumable, so after an
# interruption simply start the script again.
#
#   bash scripts/vm_run.sh data/KboOpenData_0424_..._Full.zip   # first run: load the snapshot
#   bash scripts/vm_run.sh                                      # later runs: resume
#   LIMIT=200 bash scripts/vm_run.sh data/KboOpenData_...zip    # trial on 200 companies
#
# Output is shown and also written to data/logs/run_<date>.log.
set -euo pipefail

cd "$(dirname "$0")/.."
# shellcheck disable=SC1091
source .venv/bin/activate

SNAPSHOT="${1:-}"
LIMIT="${LIMIT:-}"
LIMIT_ARG=()
[ -n "$LIMIT" ] && LIMIT_ARG=(--limit "$LIMIT")

mkdir -p data/logs
LOG="data/logs/run_$(date +%Y%m%d_%H%M).log"

run() {
    echo "== $(date '+%Y-%m-%d %H:%M:%S')  nacebel $*" | tee -a "$LOG"
    nacebel "$@" 2>&1 | tee -a "$LOG"
}

if [ -n "$SNAPSHOT" ]; then
    if [[ "$SNAPSHOT" == *.zip ]]; then
        DIR="data/$(basename "$SNAPSHOT" .zip)"
        if [ ! -d "$DIR" ]; then
            echo "== unzipping $SNAPSHOT" | tee -a "$LOG"
            unzip -q -o "$SNAPSHOT" -d "$DIR"
        fi
        # the CSV files may sit in a subfolder of the archive
        SNAPSHOT="$(dirname "$(find "$DIR" -name enterprise.csv | head -n 1)")"
    fi
    run load-kbo "$SNAPSHOT"
elif [ ! -f data/kbo.db ]; then
    echo "No data/kbo.db yet: pass the KBO Open Data zip or folder as the first argument." >&2
    exit 1
fi

run population
run link --pass 1 "${LIMIT_ARG[@]}"
run link --pass 2
run extract "${LIMIT_ARG[@]}"

echo "== done. Copy the database to your Mac for the next steps:" | tee -a "$LOG"
echo "   scp <user>@<vm-ip>:$(pwd)/data/kbo.db data/" | tee -a "$LOG"
