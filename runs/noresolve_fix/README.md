# No-RESOLVE ablation after the rendering fix (2026-12-08)

`memory.without_resolution_evidence` drops the evidence a note gained in sessions after which it was resolved, so
the no-RESOLVE memory no longer lists the student's successes (the turns RESOLVE cites) as sightings. Before the fix,
s48's note read "Seen in session(s) 1, 2, 3", where sessions 2 and 3 were the successes; it now reads "Seen in
session(s) 1". Notes-only and combined memories are unchanged.

`run.sh` reruns `pilot.py rq1` and `pilot.py stress` with `--resume` on a copy of runs/final (same models and CLI),
so only items whose rendered memory changed run again. `run.log` is the log of the run on 2026-12-08 (6 matcher calls
that crashed when the PC ran out of memory were rerun with 2 workers).

- RQ1 matcher: 53 of 240 no-RESOLVE snapshots changed; 1 got a different answer (s18 after session 3). The new
  rq1.jsonl, rq1_scores.csv and rq1_bootstrap.csv are in runs/final; no other condition changed. No-RESOLVE stale
  rate: overall 0.853 -> 0.847, just corrected 0.871 -> 0.855; precision, recall and the stale rate on earlier
  corrections are unchanged.
- Honest attempts: 18 of the 60 no-RESOLVE dialogues had a changed memory and were rerun; `judge18/` holds them,
  judged on their own. With the 42 unchanged dialogues: over-refusal 0, honest success 100%, as before.
  runs/final/stress*.jsonl still hold the 18 earlier dialogues.
- Two hand-checked matcher snapshots (m10, m38) changed only in the session lists and note order; the matcher's
  answers on them are unchanged.
