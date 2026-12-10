---
name: check-memory-updates
description: Use this after the tutor's memory has been built, or after I change how memory is written or shown, to check that what the tutor sees matches what happened in the sessions.
---

# Check the memory updates

## When to use this

Use this after `python src/pilot.py memory` has built the memories, after the DKVMN estimates are added, or after I change how any memory is written or shown to the tutor. Do it before I run the matcher, and again whenever a result looks surprising.


## Steps

1. Open `memory.md` in the run folder, if it is there. For every student and session, it shows what the script says about each misconception next to all the notes, including fixed ones with the turns they point to, and the summary. If it is missing, build the same view from `memory.json` and `students.json`.
2. Pick a student whose misconception gets fixed, and print every memory after each session, side by side, exactly as the tutor sees it. Use `memory.render` for this, not the raw notes. Read them the way the tutor would.
3. Ask whether the rendered text could mislead. Check the "seen in session" lists, which notes are shown, and whether a fixed misconception still reads as current.
4. Check the budget. Count the tokens of each rendered memory with `memory.count_tokens`, and compare combined with notes alone to see which notes got cut.
5. After the matcher has run, run `python rq1_analysis.py RUN`. It splits the cases where notes and combined disagree by whether the budget cut a note. It also sorts the open misconceptions that combined missed into three groups: no note, a note marked fixed too early, and a note cut by the budget.
6. Check the `dropped` list in `memory.json`. It records any note change the code skipped. If it isn't empty, show me why each one was skipped.

## What to tell me

Tell me which students you looked at. Tell me anything in the rendered memories that could mislead the tutor, and quote the exact line. Tell me what the budget cut, and whether any of it was about a misconception the student still has. If something needs fixing, tell me which memories the fix would change, so I know what to rerun.

## What to watch out for

Don't check only the stored notes. The bug was in what the tutor sees, not in the notes themselves.

Before I say one memory beats another, check whether the difference comes from the budget. A memory can look better just because something got cut.

If a fix changes some memories, rerun only those, in a copy of the run. The resume-model-runs skill says how.
