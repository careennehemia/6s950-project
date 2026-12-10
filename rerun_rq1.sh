#!/usr/bin/env bash
# Rerun the memory-accuracy matcher from scratch, then score it.
#
#   bash rerun_rq1.sh
#
# Works in a copy (runs/rerun by default) and never touches runs/final. It copies the final run's students and
# memories, asks the LLM matcher (Claude Opus 5.5) about every memory snapshot again, which is about 1,200 calls
# through Claude Code (`claude` must be installed and logged in), and then prints the results with rq1_score.py.
# If it stops partway, run it again: --resume keeps the finished calls. The matcher is not fully deterministic, so a
# few answers, and the percentages, can differ slightly from runs/final.
set -euo pipefail
cd "$(dirname "$0")"
OUT=${OUT:-runs/rerun}
if [ "$(cd "$(dirname "$OUT")" 2>/dev/null && pwd)/$(basename "$OUT")" = "$(pwd)/runs/final" ]; then
  echo "Refusing to write into runs/final; set OUT to a new folder." >&2
  exit 1
fi
mkdir -p "$OUT"
cp runs/final/students.json runs/final/memory.json "$OUT"/
LLM_BACKEND=claude-code LLM_JUDGE_MODEL=claude-opus-5-5 DISABLE_AUTOUPDATER=1 PYTHONIOENCODING=utf-8 \
  "${PY:-python3}" src/pilot.py rq1 --out "$OUT" --conditions none summary dkvmn notes combined notes_noresolve \
  --workers "${WORKERS:-8}" --resume
"${PY:-python3}" src/rq1_score.py "$OUT"
