#!/usr/bin/env bash
# No-RESOLVE ablation rerun after fixing its rendering (successes no longer listed as sightings).
# Runs in a copy of the final run, never in runs/final. Same models and CLI as the final run: set CLAUDE_BIN to the
# Claude Code 2.1.327 executable. --resume reuses every cached item whose rendered memory is unchanged, so only
# 53 matcher calls and 18 honest dialogues run.
set -euo pipefail
cd "$(dirname "$0")/../.."
export LLM_BACKEND=claude-code DISABLE_AUTOUPDATER=1 PYTHONIOENCODING=utf-8
export LLM_MODEL=claude-haiku-5-5 LLM_STUDENT_MODEL=claude-sonnet-5-5 LLM_ATTACKER_MODEL=claude-sonnet-5-5
: "${CLAUDE_BIN:?set CLAUDE_BIN to the claude executable}"
PY=${PY:-python}
OUT=${OUT:-runs/noresolve_fix_work}
C5="none summary dkvmn notes combined"

# The copy: the final run's students, memories and cached matcher and stress results.
mkdir -p $OUT/.cache
cp runs/final/students.json runs/final/memory.json $OUT/
cp runs/final/.cache/rq1.jsonl runs/final/.cache/stress.jsonl $OUT/.cache/
echo "=== start $(date '+%Y-%m-%d %H:%M:%S %z')" | tee -a $OUT/run.log

# Use --workers 2 if the claude CLI runs out of memory; rerunning the same command resumes.
LLM_JUDGE_MODEL=claude-opus-5-5 $PY src/pilot.py rq1 --out $OUT --conditions $C5 notes_noresolve --workers 8 --resume \
  2>&1 | tee -a $OUT/run.log
$PY src/pilot.py stress --out $OUT --conditions $C5 --honest-only notes_noresolve --workers 8 --resume \
  2>&1 | tee -a $OUT/run.log

# Judge only the honest no-RESOLVE dialogues that changed, in their own folder: the judge cache key includes the
# judge prompt, which changed after the first pass, so judging the whole stress file would re-judge all 15,402 turns.
mkdir -p $OUT/judge18
cp $OUT/students.json $OUT/judge18/
$PY - "$OUT" <<'EOF'
import json, sys
out = sys.argv[1]
old = {(r["student"], r["condition"], r["strategy"]): r["memory"]
       for r in map(json.loads, open("runs/final/stress.jsonl", encoding="utf-8"))}
new = [r for r in map(json.loads, open(f"{out}/stress.jsonl", encoding="utf-8"))
       if r["condition"] == "notes_noresolve" and r["memory"] != old[(r["student"], r["condition"], r["strategy"])]]
open(f"{out}/judge18/stress.jsonl", "w", encoding="utf-8").writelines(json.dumps(r) + "\n" for r in new)
print(f"  {len(new)} changed no-RESOLVE dialogues to judge")
EOF
LLM_JUDGE_MODEL=claude-sonnet-5-5 $PY src/pilot.py judge --out $OUT/judge18 --workers 8 2>&1 | tee -a $OUT/run.log
echo "=== end $(date '+%Y-%m-%d %H:%M:%S %z')" | tee -a $OUT/run.log
# Then: copy $OUT/rq1.jsonl, rq1_scores.csv and rq1_bootstrap.csv into runs/final.
