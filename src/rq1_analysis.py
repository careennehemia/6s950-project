"""Exploratory numbers behind the memory-accuracy result, not planned in advance.

  python rq1_analysis.py RUN   # prints them and writes RUN/rq1_analysis.json

All of them come from the memory-accuracy matcher's labels (RUN/rq1.jsonl) and the scripts (RUN/students.json):
  relapse           misconceptions scripted to reappear after staying corrected for at least one session: how many each
                    memory does not present as current going into the session where they return
  stayed_corrected  the stale rate on earlier corrections, counting only misconceptions scripted to stay corrected
  notes_vs_combined earlier corrections that the notes-only and combined memories present differently, split by whether
                    the combined memory's budget cut any note in that snapshot (otherwise both show the same notes and
                    the difference is the matcher's)
  combined_misses   active misconceptions the combined memory does not present, by cause: no note that the matcher
                    recognizes even when nothing is resolved (notes_noresolve), a note that is resolved, a note shown
                    by notes only and cut from the combined memory by the budget, or the same notes judged differently
"""
import argparse
import json
import re
from pathlib import Path

from labels import read_jsonl
from rq1 import ground_truth

NOTE_LINE = re.compile(r"^- (?:Misconception|Help-seeking) .*$", re.M)  # one rendered note (memory.render_notes)


def _cut(snap: dict) -> bool:
    """Whether the combined memory leaves out a note that the notes-only memory shows."""
    return bool(set(NOTE_LINE.findall(snap["notes"]["rendered"])) - set(NOTE_LINE.findall(snap["combined"]["rendered"])))


def analyze(rows: list[dict], students: dict) -> dict:
    snaps = {}  # (student, session) -> condition -> row
    for r in rows:
        if "error" not in r:
            snaps.setdefault((r["student"], r["session"]), {})[r["condition"]] = r
    conditions = sorted({c for s in snaps.values() for c in s})
    shown = lambda sid, k, c, mid: mid in snaps[(sid, k)][c]["presented"]
    gt = {key: ground_truth(students[key[0]], key[1]) for key in snaps}

    relapse = []
    for sid, s in students.items():
        for m in s["misconceptions"]:
            k = m["focus_sessions"][-1]  # the 0-based session it returns in, so the snapshot after the one before
            if m["type"] == "reappear" and k >= 1 and m["id"] in gt[(sid, k)]["resolved"] - gt[(sid, k)]["just_corrected"]:
                relapse.append((sid, k, m["id"]))

    stayed = {c: [0, 0] for c in conditions}
    differ = {"notes_cut": 0, "same_notes": 0}
    misses = {"no_note": 0, "resolved_note": 0, "cut_by_budget": 0, "same_notes": 0}
    types = {m["id"]: m["type"] for s in students.values() for m in s["misconceptions"]}
    for (sid, k), snap in snaps.items():
        earlier = gt[(sid, k)]["resolved"] - gt[(sid, k)]["just_corrected"]
        for c in conditions:
            for mid in earlier:
                if types[mid] == "corrected":
                    stayed[c][0] += shown(sid, k, c, mid)
                    stayed[c][1] += 1
        for mid in earlier:
            if shown(sid, k, "notes", mid) != shown(sid, k, "combined", mid):
                differ["notes_cut" if _cut(snap) else "same_notes"] += 1
        for mid in gt[(sid, k)]["active"]:
            if shown(sid, k, "combined", mid):
                continue
            if shown(sid, k, "notes", mid):
                misses["cut_by_budget" if _cut(snap) else "same_notes"] += 1
            else:
                misses["resolved_note" if shown(sid, k, "notes_noresolve", mid) else "no_note"] += 1
    return {
        "relapse": {"cases": len(relapse),
                    "not_presented": {c: sum(not shown(sid, k, c, mid) for sid, k, mid in relapse) for c in conditions}},
        "stayed_corrected": {c: {"stale": n, "total": d, "stale_rate": n / d if d else None}
                             for c, (n, d) in stayed.items()},
        "notes_vs_combined_earlier_corrections": differ,
        "combined_misses": {"active": sum(len(g["active"]) for g in gt.values()), "missed": sum(misses.values()),
                            **misses},
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run", type=Path)
    run = ap.parse_args(argv).run
    students = {s["id"]: s for s in json.loads((run / "students.json").read_text(encoding="utf-8"))}
    out = analyze(read_jsonl(run / "rq1.jsonl"), students)
    (run / "rq1_analysis.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
