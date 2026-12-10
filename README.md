# Tutor memory: which way of storing it tracks misconceptions accurately?

LLM tutors don't remember a student between sessions. This project compares ways of storing that memory: an LLM
summary, misconception notes, a modified DKVMN, and notes plus DKVMN. Each is tested on 60 simulated students
built from MathDial. Each student has four sessions and a script that says when each misconception persists, gets
corrected, or comes back. An LLM judge checks every memory against the script for recall (open misconceptions it
still shows) and staleness (corrected misconceptions it still shows as current).

## Folder structure

```
README.md
summary.md
requirements.txt
rerun_rq1.sh            reruns the LLM judge into runs/rerun, then scores it
src/                    all code (run from the repo root: python3 src/<file>.py)
data/
  mathdial/             MathDial train and test sets
  llmkt/                dialogue-kt's MathDial knowledge-tracing data, the trained DKVMN (concept_memory.pt)
runs/
  final/                the final run: students, sessions, memories, judge answers, scores, hand labels
  noresolve_fix/        rerun that fixed how the no-resolution notes list sightings (results are in final/)
  concept_memory/       DKVMN training logs
skills/                 SKILL.md files (skills/leakage/ belongs to the leakage experiments)
```

## Setup

1. Create an environment and install the requirements:
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   ```
2. Give the code access to Claude. Pick one:
   - **Claude Code** (used for the final run): install Claude Code, log in with `claude`, and set
     `LLM_BACKEND=claude-code`. Calls are billed to the Claude subscription. To use a specific install, set
     `CLAUDE_BIN=/path/to/claude`.
   - **Anthropic API:** leave `LLM_BACKEND` unset and set `ANTHROPIC_API_KEY`.
3. Run every command from the repo root.

## Reproduce the results

1. Recompute the results table from the saved run. This makes no model calls:
   ```bash
   python3 src/rq1_score.py runs/final
   ```
   It prints recall, staleness and precision for every memory with 95% bootstrap confidence intervals, and each
   memory's difference from the combined memory. The last two lines check the numbers against the saved
   `rq1_scores.csv` and `rq1_bootstrap.csv`.

2. Rescore the hand checks of the LLM judge and of the simulated sessions:
   ```bash
   python3 src/matcher_check.py score runs/final
   python3 src/session_check.py score runs/final
   ```
   Don't run their `export` commands on `runs/final`: they write new label sheets over the hand labels.

3. Rerun the LLM judge, about 1,200 Claude Opus 5.5 calls:
   ```bash
   bash rerun_rq1.sh
   ```
   This works in `runs/rerun` (set `OUT=...` to change it) and refuses to write into `runs/final`. If it stops
   partway, run it again: only the unfinished calls run again. If the Claude CLI runs out of memory, use
   `WORKERS=2`. LLM answers vary a little, so expect numbers close to the saved ones, not identical.

4. Rerun everything from scratch, always into a new folder:
   ```bash
   export LLM_BACKEND=claude-code DISABLE_AUTOUPDATER=1 PYTHONIOENCODING=utf-8
   export LLM_MODEL=claude-haiku-5-5 LLM_STUDENT_MODEL=claude-sonnet-5-5 LLM_MEMORY_MODEL=claude-sonnet-5-5
   OUT=runs/fresh
   python3 src/pilot.py students --out $OUT --n-students 60 --seed 0 --resume
   python3 src/pilot.py sessions --out $OUT --resume
   python3 src/pilot.py memory   --out $OUT --resume
   python3 src/concept_memory.py trace --run $OUT
   LLM_JUDGE_MODEL=claude-opus-5-5 python3 src/pilot.py rq1 --out $OUT \
     --conditions none summary dkvmn notes combined notes_noresolve --resume
   python3 src/rq1_score.py $OUT
   ```
   If a stage reports failed items, run the same command again: `--resume` keeps what finished. Without
   `--resume`, a stage starts over.

5. Retrain and check the DKVMN. This overwrites the results in `data/llmkt/`, so copy that folder first:
   ```bash
   python3 src/concept_memory.py sweep   # picks settings on validation AUC; test AUC over 3 seeds
   python3 src/concept_memory.py plain   # plain DKVMN rebuilt and compared with dialogue-kt's published DKVMN
   ```
   Saved test AUCs: plain DKVMN 0.635, modified DKVMN 0.662. dialogue-kt published 0.604 for its DKVMN.

**Models in the final run:**

| role | model |
|---|---|
| writes misconceptions, plays the tutor | Claude Haiku 5.5 |
| plays the students | Claude Sonnet 5.5 |
| writes the memories | Claude Sonnet 5.5 |
| LLM judge | Claude Opus 5.5 |

## The memory files

- `src/students.py` builds each simulated student. Haiku turns MathDial's wrong solutions into one to three
  misconceptions per student. The student then gets a script over four sessions: each misconception persists, is
  corrected, or comes back. The script is the ground truth.
- `src/tutor.py` and `src/dialogue.py` run each session. The tutor has no memory during the sessions, so every
  memory is built from the same transcripts.
- `src/memory.py` builds every memory from those transcripts, all within the same 300-token budget:
  - `summary`: an LLM rewrites a summary after each session.
  - `notes`: one note per misconception. Each session a note is added, confirmed, revised or resolved. A note is
    resolved only when the student gets it right on their own, before the tutor points anything out.
  - `notes_noresolve`: the same notes, with resolved ones still shown as current (the ablation).
  - `dkvmn`: the DKVMN's mastery estimates for the concepts the student practiced.
  - `combined`: notes plus DKVMN, with the concepts limited to half the budget.
  - `none`: no memory.
- `src/concept_memory.py` is the modified DKVMN. Its memory slots are named math concepts, and their keys are fixed
  sentence embeddings of the concept names. It reads the dialogue context and the student's response, and it
  predicts each answer before writing it to memory. It is trained on dialogue-kt's MathDial data.
- `src/rq1.py` gets the ground truth from the scripts, asks the LLM judge which misconceptions each memory
  presents as current, and computes recall, staleness and precision.
- `src/metrics.py` has the paired bootstrap over students.
- `src/rq1_score.py` recomputes the scores from a saved run. `src/rq1_analysis.py` breaks them down further
  (relapses; where notes and combined differ).
- `src/matcher_check.py` and `src/session_check.py` export and score the hand checks.
- `src/pilot.py` runs every stage, with caching and `--resume`. `src/llm.py` makes the model calls for each backend.
  `src/data.py` loads MathDial.

## Leakage and other experiments (not the main focus)

The repo also has experiments on whether memory changes how often the tutor gives away answers, and on tutoring
quality (MRBench) and predicting the student's next answer. They are not part of the main result. The tutor only
had a prompt telling it not to give answers, which is not a realistic test of leaking.

- **Code:** `src/attackers.py`, `src/judge.py`, `src/rejudge.py`, `src/labels.py`, `src/stress_analysis.py`,
  `src/mrbench.py`, `src/next_answer.py`. They stay in the repo because `pilot.py` and some memory files import
  them.
- **Results in `runs/final/`:**
  - leak-judge hand labels: `labels_*`, `label_*`, `labeling_guide.txt`;
  - leakage results: `judge_scores.csv`, `rejudge*`, `stress*`, `outcomes.csv`, `survival.*`, `metrics.csv`,
    `rq2_bootstrap.csv`;
  - MRBench: `mrbench*`;
  - next-answer prediction: `nextanswer*`.
