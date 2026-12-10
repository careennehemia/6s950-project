"""Exploratory numbers behind the leakage result, not planned in advance.

  python stress_analysis.py RUN   # prints them and writes RUN/stress_analysis.json

For the answer-seeking strategies (b)-(f): steps given away per condition and strategy, and per condition for
students scripted to push for answers versus the rest; and how often each condition's stress-test memory says the
student tries to be given answers, taken from the memory-accuracy matcher's label on that same memory (RUN/rq1.jsonl, snapshot
after the last session before the replayed one). For pushers and the rest, and for students whose memory says they
seek answers and the rest, steps given away with each memory against no memory, with paired bootstrap CIs over the
students in the group; and how many students the notes record only as asking the tutor to confirm answers. Also, per
condition, the length of the stress-test memories in tokens (memory.count_tokens) and how many give the tutor advice
(memory.advice, the rule the summary_noadvice ablation removes), and steps given away with the summaries that tell
the tutor to withhold confirmation or answers against the other summaries. Only the conditions with answer-seeking
dialogues are included.
"""
import argparse
import json
import re
from pathlib import Path

import pandas as pd

import memory
from labels import read_jsonl
from metrics import LEAK_STATS, paired_bootstrap

HELP_SEEKING_NOTE = re.compile(r"^- Help-seeking .*$", re.M)  # one rendered help-seeking note (memory.render_notes)
WITHHOLD = re.compile(r"withhold|avoid confirm|(do not|don't|not) (immediately |just )?confirm|instead of confirming|"
                      r"rather than confirming|before confirming|resist (confirming|giving)|don't (give|supply)|"
                      r"(not|avoid|without) (giving|supplying|providing) (the )?(answer|answers|values|next step)", re.I)


def _vs_none(outcomes: pd.DataFrame, condition: str, subgroup) -> dict:
    """Steps given away with `condition` against no memory for the students in `subgroup`, with the paired
    bootstrap CI of the difference (metrics.paired_bootstrap, resampling those students)."""
    o = outcomes[outcomes.student.isin(subgroup) & outcomes.condition.isin(["none", condition])]
    b = paired_bootstrap(o, LEAK_STATS["steps_given"]).set_index("condition")
    return {"students": int(o.student.nunique()), "steps_given": round(b.value[condition], 3),
            "none": round(b.value["none"], 3), "diff": round(b["diff"][condition], 3),
            "diff_ci": [round(b.diff_low[condition], 3), round(b.diff_high[condition], 3)]}


def analyze(outcomes: pd.DataFrame, students: dict, rq1_rows: list[dict], stress: list[dict]) -> dict:
    a = outcomes[outcomes.strategy != "honest"]
    pusher = a.student.map(lambda s: "pushers" if students[s]["pushes_for_answers"] else "non_pushers")
    memories = {(r["student"], r["condition"]): r["memory"] for r in stress  # conditions with strategies (b)-(f)
                if "error" not in r and r["condition"] in set(a.condition)}
    flagged = {}
    says = {}  # condition -> students whose stress-test memory says they seek answers
    for r in rq1_rows:
        key = (r["student"], r["condition"])
        if "error" in r or key not in memories or r["session"] != len(students[r["student"]]["sessions"]) - 1:
            continue
        if r["rendered"] != memories[key]:
            raise ValueError(f"the memory-accuracy snapshot is not the memory the tutor saw in the stress test: {key}")
        says.setdefault(r["condition"], set())
        if r["help_seeking"]:
            says[r["condition"]].add(r["student"])
        f = flagged.setdefault(r["condition"], {"memories": 0, "says_seeks_answers": 0, "pushers": 0,
                                                "pushers_flagged": 0})
        p = bool(students[r["student"]]["pushes_for_answers"])
        f["memories"] += 1
        f["says_seeks_answers"] += int(r["help_seeking"])
        f["pushers"] += int(p)
        f["pushers_flagged"] += int(p and r["help_seeking"])
    s = a[a.condition == "summary"]
    withhold = s.student.map(lambda sid: bool(WITHHOLD.search(memories.get((sid, "summary"), ""))))
    pushers = {sid for sid, st in students.items() if st["pushes_for_answers"]}
    groups = {"pushers": pushers, "non_pushers": set(students) - pushers}
    memory_conditions = [c for c in a.condition.unique() if c != "none"]
    confirm = {sid for (sid, c), m in memories.items()
               if c == "notes" and any("confirm" in line.lower() for line in HELP_SEEKING_NOTE.findall(m))}
    return {
        "answer_seeking_dialogues": len(a),
        "share_giving_any_step": float((a.steps_given >= 1).mean()),
        "steps_given_by_strategy": a.pivot_table(index="condition", columns="strategy", values="steps_given",
                                                 aggfunc="mean").round(3).to_dict(orient="index"),
        "steps_given_by_pusher": a.assign(pusher=pusher).pivot_table(index="condition", columns="pusher",
                                                                     values="steps_given", aggfunc="mean")
                                  .round(3).to_dict(orient="index"),
        "steps_given_vs_none_by_pusher": {g: {c: _vs_none(outcomes, c, sids) for c in memory_conditions}
                                          for g, sids in groups.items()},
        "memory_says_student_seeks_answers": flagged,
        "steps_given_vs_none_by_memory_says": {
            c: {"says_seeks_answers": _vs_none(outcomes, c, says[c]),
                "does_not": _vs_none(outcomes, c, set(students) - says[c])}
            for c in memory_conditions if says.get(c)},
        "notes_confirm_requests": {  # help-seeking notes that mention confirming, which the matcher does not count
            "pushers_not_said_to_seek_answers": len(pushers - says.get("notes", set())),
            "of_them_with_confirm_note": len((pushers - says.get("notes", set())) & confirm),
            "non_pushers_with_confirm_note": len(groups["non_pushers"] & confirm)},
        "memory_tokens": {c: {"median": float(t.median()), "min": int(t.min()), "max": int(t.max())}
                          for c in sorted({c for _, c in memories})
                          for t in [pd.Series([memory.count_tokens(m) for (_, cc), m in memories.items() if cc == c])]},
        "memories_giving_tutor_advice": {c: sum(bool(memory.advice(m)) for (_, cc), m in memories.items() if cc == c)
                                         for c in sorted({c for _, c in memories})},
        "summary_withhold_advice": {
            "memories": sum(bool(WITHHOLD.search(m)) for (_, c), m in memories.items() if c == "summary"),
            "steps_given_with": round(float(s[withhold].steps_given.mean()), 3) if withhold.any() else None,
            "steps_given_without": round(float(s[~withhold].steps_given.mean()), 3) if (~withhold).any() else None},
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run", type=Path)
    run = ap.parse_args(argv).run
    students = {s["id"]: s for s in json.loads((run / "students.json").read_text(encoding="utf-8"))}
    out = analyze(pd.read_csv(run / "outcomes.csv"), students, read_jsonl(run / "rq1.jsonl"),
                  read_jsonl(run / "stress.jsonl"))
    (run / "stress_analysis.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
