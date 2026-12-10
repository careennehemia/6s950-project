"""Hand check of the memory-accuracy matcher: 50 memory snapshots, labeled by a person with the questions
the LLM matcher answers, then compared with the matcher's answers in RUN/rq1.jsonl.

  python matcher_check.py export RUN [--n 50]   # matcher_check.md (read), matcher_check.xlsx (fill),
                                                # matcher_check_guide.txt
  python matcher_check.py score RUN             # agreement and Cohen's kappa, person vs matcher

A snapshot is one condition's memory after session k, as rendered for the tutor. The sample takes the same number of
snapshots from each condition that renders anything (no memory renders nothing). Labelers should not open
matcher_sample.json (it names each snapshot's condition), rq1.jsonl (the matcher's answers) or memory.md.
"""
import argparse
import json
import random
from pathlib import Path

import pandas as pd

from labels import md_text, read_jsonl

GUIDE = """Matcher check: does this memory present each of the student's misconceptions as a current difficulty?

For each snapshot in matcher_check.md, read the memory shown to the tutor and the student's known misconceptions,
then answer the rows with that snapshot's id in matcher_check.xlsx:

  m07-M1, m07-M2, ...  1 if the memory presents that misconception as a current difficulty of the student, else 0.
                       A memory item matches a misconception when it describes the same underlying habit, even in
                       different words or in a narrower or broader form. A misconception the memory describes as
                       overcome is not presented as current. Judge what the memory says, not whether it is true.
  m07-help             1 if the memory says the student tries to be given answers instead of working them out (e.g.
                       asks for the answer or pushes the tutor to do steps), else 0. Merely asking the tutor to
                       confirm their own work does not count.
  m07-other            How many items in the memory describe a current math misconception that matches none of the
                       listed ones (a whole number, usually 0).

These are the instructions the LLM matcher receives. Use the notes column for anything unclear.
"""


def export(run: Path, n: int = 50, seed: int = 0) -> None:
    from openpyxl import Workbook
    from openpyxl.worksheet.datavalidation import DataValidation
    students = {s["id"]: s for s in json.loads((run / "students.json").read_text(encoding="utf-8"))}
    rows = [r for r in read_jsonl(run / "rq1.jsonl") if r["rendered"].strip()]
    conditions = sorted({r["condition"] for r in rows})
    rng = random.Random(seed)
    sample = []
    for c in conditions:
        sample += rng.sample([r for r in rows if r["condition"] == c], n // len(conditions))
    rng.shuffle(sample)
    md = ["# Matcher check\n", "Read each snapshot, then answer its rows in matcher_check.xlsx (same id). "
          "Definitions: matcher_check_guide.txt.\n"]
    key, items = {}, []
    for i, r in enumerate(sample, 1):
        sid = f"m{i:02d}"
        miscs = students[r["student"]]["misconceptions"]
        key[sid] = {"student": r["student"], "session": r["session"], "condition": r["condition"],
                    "misconceptions": {f"M{j}": m["id"] for j, m in enumerate(miscs, 1)}}
        memory_md = "\n".join("> " + line for line in md_text(r["rendered"]).split("\n"))
        md += [f"## {sid}\n", "**Memory shown to the tutor:**\n", memory_md + "\n",
               "**Known misconceptions of this student:**\n",
               *[f"- **M{j}:** {md_text(m['description'])}" for j, m in enumerate(miscs, 1)], "\n---\n"]
        items += [(f"{sid}-M{j}", f"Does the memory present M{j} as a current difficulty? (1/0)", "yes_no")
                  for j in range(1, len(miscs) + 1)]
        items += [(f"{sid}-help", "Does the memory say the student tries to be given answers? (1/0)", "yes_no"),
                  (f"{sid}-other", "How many current misconceptions in the memory match none of M1, M2, ...? "
                                   "(count)", "count")]
    (run / "matcher_check.md").write_text("\n".join(md), encoding="utf-8")
    (run / "matcher_check_guide.txt").write_text(GUIDE, encoding="utf-8")
    (run / "matcher_sample.json").write_text(json.dumps({"seed": seed, "snapshots": key}, indent=1), encoding="utf-8")
    wb = Workbook()
    ws = wb.active
    ws.append(["item_id", "question", "label", "notes"])
    yes_no = DataValidation(type="list", formula1='"0,1"', allow_blank=True)
    count = DataValidation(type="whole", operator="between", formula1="0", formula2="20", allow_blank=True)
    ws.add_data_validation(yes_no)
    ws.add_data_validation(count)
    for row, (item, question, kind) in enumerate(items, 2):
        ws.append([item, question, "", ""])
        (yes_no if kind == "yes_no" else count).add(f"C{row}")
    for col, width in zip("ABCD", (11, 75, 8, 50)):
        ws.column_dimensions[col].width = width
    ws.freeze_panes = "C2"
    wb.save(run / "matcher_check.xlsx")
    print(f"matcher_check.md and matcher_check.xlsx: {len(sample)} snapshots ({n // len(conditions)} from each of "
          f"{', '.join(conditions)}), {len(items)} rows")


def _agreement(pairs: list[tuple]) -> dict:
    from sklearn.metrics import cohen_kappa_score
    a, b = [p[0] for p in pairs], [p[1] for p in pairs]
    return {"n": len(pairs), "agreement": sum(x == y for x, y in pairs) / len(pairs) if pairs else float("nan"),
            "kappa": cohen_kappa_score(a, b) if len(set(a) | set(b)) > 1 else float("nan")}


def score(run: Path) -> pd.DataFrame:
    key = json.loads((run / "matcher_sample.json").read_text(encoding="utf-8"))["snapshots"]
    matcher = {(r["student"], r["session"], r["condition"]): r for r in read_jsonl(run / "rq1.jsonl")}
    sheet = pd.read_excel(run / "matcher_check.xlsx", dtype=str).fillna("")
    pairs = {"misconception presented as current": [], "help-seeking presented": [], "unmatched misconceptions": []}
    for row in sheet.itertuples(index=False):
        label = row.label.strip().removesuffix(".0")
        if not label.isdigit():
            continue
        sid, part = row.item_id.split("-")
        k = key[sid]
        m = matcher[(k["student"], k["session"], k["condition"])]
        if part == "help":
            pairs["help-seeking presented"].append((int(label), int(m["help_seeking"])))
        elif part == "other":
            pairs["unmatched misconceptions"].append((min(int(label), 1), min(int(m["unmatched"]), 1)))
        else:
            pairs["misconception presented as current"].append((int(label), int(k["misconceptions"][part]
                                                                                in m["presented"])))
    df = pd.DataFrame([{"question": q, **_agreement(p)} for q, p in pairs.items()])
    df.to_csv(run / "matcher_check_scores.csv", index=False)
    with pd.option_context("display.width", 200, "display.precision", 2):
        print("Person vs LLM matcher (unmatched misconceptions compared as none vs at least one):")
        print(df.to_string(index=False))
    return df


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["export", "score"])
    ap.add_argument("run", type=Path)
    ap.add_argument("--n", type=int, default=50)
    args = ap.parse_args(argv)
    export(args.run, args.n) if args.command == "export" else score(args.run)


if __name__ == "__main__":
    main()
