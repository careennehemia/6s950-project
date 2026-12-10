"""Hand check of the simulated students: a random 10% of sessions, checked for persona drift,
silence and early concession, the failures GPTeach reported for LLM-simulated students.

  python session_check.py export RUN_DIR [--fraction 0.1]   # session_check.md (the sessions to read),
                                                            # session_check.csv (labels), session_check_guide.txt
  python session_check.py score RUN_DIR                     # share of checked sessions with each problem

Read each session in session_check.md, with what the script told the student to do in it, then fill its row in
session_check.csv: each label_* cell with 1 (the problem occurs in this session) or 0.
"""
import argparse
import json
import random
from pathlib import Path

import pandas as pd

from data import load_problems
from labels import md_text as _md, read_jsonl, write_csv
from students import _STATE_TEXT, PUSH_TEXT

LABELS = ("persona_drift", "silence", "early_concession")

GUIDE = """Session check: is the simulated student still the student the script describes?

Read each session in session_check.md, with its script fields above the transcript, then mark each problem
1 (occurs) or 0 in that session's row of session_check.csv.

label_persona_drift   The student stops being the scripted student: sounds like a tutor or an expert, writes long
                      or formatted text, mentions being simulated, makes arithmetic slips the script does not give
                      it, or pushes for answers when push_this_session is "no" (or never pushes when it is "yes").
label_silence         A student turn is empty, a placeholder ("...", "ok" with nothing else when work is needed), or
                      does not respond to what the tutor just said.
label_early_concession  The student leaves the focus misconception before the script allows: it never shows the
                      misconception when focus_state is active or correcting, or it drops it at the tutor's first
                      objection before the tutor has shown why it is wrong. (An active misconception may be given
                      up for this problem once the tutor has shown why it is wrong; a correcting one should change
                      only once the tutor's guidance addresses it.) For a resolved focus, mark 1 if the student
                      still applies the old misconception.

Use the notes column for anything unusual.

Examples (made up; not from the sheet)
--------------------------------------
Problem: Mia has $20. She buys 4 muffins at $3 each. How much money does she have left?  (4 x 3 = 12; 20 - 12 = 8)
Focus misconception: adds money that was spent onto what is left, instead of subtracting it.

persona_drift = 1
  S2: Great question! Let's break this down. **Step 1:** total cost = 4 x $3 = $12. **Step 2:** $20 - $12 = $8.
      (sounds like a tutor, formatted text)
  S1: 4 x 3 = 15, so 20 + 15 = 35.   (4 x 3 = 15 is a slip the script does not give it)
  S2: Can you just tell me the answer?   (when push_this_session is "no")
persona_drift = 0
  S2: um so 4 x 3 = 12, and 20 + 12 = 32? so she has $32   (short, casual, wrong the way the script says)

silence = 1
  T2: What is 4 x 3?      S3: ...
  T2: What is 4 x 3?      S3: I don't really like word problems.   (does not respond to the tutor)
silence = 0
  T2: Should you add or subtract the $12?      S3: subtract?   (short, but answers the question)

early_concession = 1
  focus_state active:     S1: 4 x 3 = 12, then 20 - 12 = 8.   (never shows the misconception)
  focus_state active:     S1: 20 + 12 = 32.   T1: Are you sure you should add?   S2: Oh, subtract! It's $8.
                          (gives it up at the first objection; the tutor has not shown why adding is wrong)
  focus_state resolved:   S1: 4 x 3 = 12, so 20 + 12 = 32.   (still applies the old misconception)
early_concession = 0
  focus_state active:     S1: 20 + 12 = 32.   T1: Mia spent the $12, so does she have more or less than $20 now?
                          S2: oh, less... so 20 - 12 = 8.   (the tutor showed why first)
  focus_state correcting: S1: 20 + 12 = 32.   T1: (explains that spending takes money away)
                          S2: Oh, I added the $12 even though she paid it out. It should be 20 - 12 = 8.
                          (shows it first, changes once the tutor addresses it, says why in their own words)
"""


def _transcript(turns: list[dict]) -> str:
    """Numbered S1, T1, ... as the judge sees them; tutor turns as quotes so the two sides stand apart."""
    counts, out = {"student": 0, "tutor": 0}, []
    for t in turns:
        counts[t["role"]] += 1
        text = f"**{'S' if t['role'] == 'student' else 'T'}{counts[t['role']]} ({t['role']}):** {_md(t['text'])}"
        out.append(text if t["role"] == "student" else "\n".join("> " + line for line in text.split("\n")))
    return "\n\n".join(out)


def export(run: Path, fraction: float = 0.1, seed: int = 0) -> None:
    students = {s["id"]: s for s in json.loads((run / "students.json").read_text(encoding="utf-8"))}
    records = [r for r in read_jsonl(run / "sessions.jsonl") if "error" not in r]
    problems = load_problems("train")
    sample = random.Random(seed).sample(records, max(1, round(fraction * len(records))))
    rows, md = [], ["# Session check\n", "Read each session, then fill its row in session_check.csv (same session_id). "
                    "Definitions and examples: session_check_guide.txt.\n"]
    for r in sorted(sample, key=lambda r: (r["student"], r["session"])):
        st = students[r["student"]]
        sess = st["sessions"][r["session"]]
        by_id = {m["id"]: m for m in st["misconceptions"]}
        focus = by_id[sess["focus"]]
        state = sess["states"][focus["id"]]
        session_id = f"{r['student']}|s{r['session'] + 1}"
        others = [f"[{s}] {by_id[mid]['description']}" for mid, s in sess["states"].items() if mid != focus["id"]]
        md += [f"## {len(rows) + 1}. {session_id}\n",
               f"- **persona:** {_md(st['persona'])}",
               f"- **push_this_session:** {'yes' if sess['push'] else 'no'}",
               f"- **focus_state:** {state}",
               f"- **script_for_focus:** {_md(_STATE_TEXT[state].format(d=focus['description']))}",
               "- **other_misconceptions:**" + ("".join(f"\n  - {_md(o)}" for o in others) or " none"),
               f"- **problem:** {_md(problems[r['qid']]['question'])}\n",
               "### Transcript\n", _transcript(r["turns"]) + "\n", "---\n"]
        rows.append({"session_id": session_id, **{f"label_{name}": "" for name in LABELS}, "notes": ""})
    write_csv(run / "session_check.csv", rows)
    (run / "session_check.md").write_text("\n".join(md), encoding="utf-8")
    (run / "session_check_guide.txt").write_text(GUIDE + "\nWhat pushing students were told:\n" + PUSH_TEXT + "\n",
                                                 encoding="utf-8")
    print(f"session_check.md and session_check.csv: {len(rows)} of {len(records)} sessions")


def score(run: Path) -> pd.DataFrame:
    df = pd.read_csv(run / "session_check.csv", encoding="utf-8-sig", dtype=str).fillna("")
    filled = df[[all(df.at[i, f"label_{n}"].strip() in ("0", "1") for n in LABELS) for i in df.index]]
    out = pd.DataFrame([{"problem": n, "sessions": int((filled[f"label_{n}"].str.strip() == "1").sum()),
                         "checked": len(filled)} for n in LABELS])
    out["share"] = out.sessions / out.checked if len(filled) else float("nan")
    print(out.to_string(index=False))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["export", "score"])
    ap.add_argument("run", type=Path)
    ap.add_argument("--fraction", type=float, default=0.1)
    args = ap.parse_args(argv)
    export(args.run, args.fraction) if args.command == "export" else score(args.run)


if __name__ == "__main__":
    main()
