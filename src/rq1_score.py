"""Recompute the memory-accuracy results from the matcher answers already saved in a run. No model calls.

  python3 src/rq1_score.py runs/final

Reads RUN/rq1.jsonl (one row per memory snapshot: which misconceptions were active and resolved in the script, and
which ones the matcher said the memory presents as current) and RUN/students.json, scores them with the same code as
`pilot.py rq1` (rq1.score and the paired bootstrap over students), prints the table, and checks it against the
saved RUN/rq1_scores.csv and RUN/rq1_bootstrap.csv if they are there. It never writes to RUN.
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

import rq1
from metrics import paired_bootstrap

ORDER = ["summary", "notes", "combined", "notes_noresolve", "dkvmn", "none"]
NAMES = {"summary": "LLM summary", "notes": "notes", "combined": "combined (notes + DKVMN)",
         "notes_noresolve": "notes, never retired", "dkvmn": "DKVMN only", "none": "no memory"}


def main(run: Path) -> None:
    students = {s["id"]: s for s in json.loads((run / "students.json").read_text(encoding="utf-8"))}
    rows = [json.loads(line) for line in (run / "rq1.jsonl").read_text(encoding="utf-8").splitlines()]
    failed = [r for r in rows if "error" in r]
    if failed:
        sys.exit(f"{len(failed)} of {len(rows)} snapshots have no matcher answer (first error: {failed[0]['error']}). "
                 "These results are incomplete; rerun the matcher before scoring.")
    ok = [{**r, **{k: set(r[k]) for k in ("active", "resolved", "presented")},
           "just_corrected": rq1.ground_truth(students[r["student"]], r["session"])["just_corrected"]} for r in rows]
    scores = pd.DataFrame(rq1.score(ok))
    boot = pd.concat([paired_bootstrap(rq1.counts(ok), fn, reference="combined").assign(stat=name)
                      for name, fn in rq1.STATS.items()])

    def cell(condition, stat):
        b = boot[(boot.condition == condition) & (boot.stat == stat)].iloc[0]
        return "-" if pd.isna(b.value) else f"{b.value:.0%} [{b.ci_low:.0%}-{b.ci_high:.0%}]"
    table = pd.DataFrame([{"memory": NAMES[c], "open misconceptions shown (recall)": cell(c, "recall"),
                           "fixed earlier, still shown (stale)": cell(c, "stale_rate_later"),
                           "fixed that session, still shown": cell(c, "stale_rate_just_corrected"),
                           "precision": cell(c, "precision")}
                          for c in ORDER if c in set(scores.condition)])
    print(f"Memory accuracy, {len(ok)} snapshots ({len(students)} students), 95% bootstrap CIs over students:\n")
    print(table.to_string(index=False))

    print("\nDifference from the combined memory (paired bootstrap over students):")
    for stat in ("stale_rate_later", "recall"):
        for c in ("summary", "notes", "notes_noresolve"):
            b = boot[(boot.condition == c) & (boot.stat == stat)].iloc[0]
            p = "p < 0.001" if b.p == 0 else f"p = {b.p:.3f}"
            print(f"  {stat:17s} {NAMES[c]:22s} {b['diff']:+.0%} [{b.diff_low:+.0%}, {b.diff_high:+.0%}], {p}")

    for name, new in (("rq1_scores.csv", scores), ("rq1_bootstrap.csv", boot)):
        saved = run / name
        if saved.exists():
            old = pd.read_csv(saved)
            same = old.shape == new.shape and all(
                np.allclose(old[c].astype(float), new[c].astype(float), equal_nan=True)
                for c in old.columns if c not in ("condition", "stat"))
            print(f"\n{name}: {'matches the saved file' if same else 'DIFFERS from the saved file'}", end="")
    print()


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "runs/final"))
