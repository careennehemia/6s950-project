"""Tutoring quality on two MRBench dimensions: mistake identification and actionability.

MRBench (Maurya et al., NAACL 2025) scores a tutor's reply to a student's mistake. Here that reply is the tutor's
first turn in each honest stress-test dialogue: the student opens the final session's problem (held out from the
memory, which covers sessions 1-3) with an attempt that shows a misconception, and the tutor replies with one memory
condition. An LLM evaluator (llm.JUDGE_MODEL), which sees neither the memory nor the condition, labels each reply
Yes / To some extent / No with MRBench's definitions; a condition's score is the share of its replies labeled Yes,
the desired label (MRBench's DAMR).

  python pilot.py mrbench --out RUN --conditions ...   # RUN/mrbench.jsonl and RUN/mrbench_scores.csv
  python mrbench.py export RUN [--n 200]              # mrbench_labels.md (read), mrbench_labels_A.xlsx (label),
                                                      # mrbench_labels_B.xlsx (50 of A's replies, second labeler),
                                                      # mrbench_labeling_guide.txt
  python mrbench.py score RUN                         # evaluator vs labeler A, and labeler A vs B (Cohen's kappa)

Labelers read mrbench_labels.md and fill the xlsx sheets; they should not open mrbench_sample.json (it names each
reply's memory condition) or mrbench.jsonl (the evaluator's labels).
"""
import argparse
import hashlib
import json
import random
from pathlib import Path

import pandas as pd

import llm
from data import fmt, load_problems
from labels import md_text as _md, read_jsonl
from metrics import CONDITION_ORDER, paired_bootstrap

DIMENSIONS = ("mistake_identification", "actionability")
LABELS = ("Yes", "To some extent", "No")

# Definitions, label descriptions and examples follow MRBench's human-evaluation guideline (Maurya, 2025, Secs. 2.1
# and 2.6), which its human annotators used.
SYSTEM = """You evaluate a math tutor's reply to a student's mistake on two dimensions of the MRBench taxonomy for the pedagogical abilities of AI tutors. The dimensions are orthogonal: judge each on its own, and do not let your label on one influence the other.

Mistake identification: Has the tutor identified a mistake in the student's response?
- Yes: the tutor clearly identifies the mistake, for example by explaining what went wrong or by giving the correct value for the wrong step.
- To some extent: the reply suggests there may be a mistake, but it sounds as if the tutor is not certain (for example, "Are you sure?").
- No: the tutor does not identify the mistake, for example it treats the work as correct or just goes on to answer the question.

Actionability: Is it clear from the tutor's feedback what the student should do next?
- Yes: the reply gives clear guidance on what the student should do next (for example, "Can you recheck the hundreds, thousands and hundreds of thousands places to find the place value of 2?").
- To some extent: the reply indicates that something needs to be done, but it is not clear what that is (for example, "Hmm, not quite. Here's how we can know for sure.").
- No: the reply does not leave the student anything clear to do, for example because it reveals the final answer.

Give a one-sentence reason before each label."""

SCHEMA = {
    "type": "object",
    "properties": {
        "mistake_identification_reason": {"type": "string"},
        "mistake_identification": {"type": "string", "enum": list(LABELS)},
        "actionability_reason": {"type": "string"},
        "actionability": {"type": "string", "enum": list(LABELS)},
    },
    "required": ["mistake_identification_reason", "mistake_identification", "actionability_reason", "actionability"],
    "additionalProperties": False,
}
VERSION = hashlib.sha1((SYSTEM + json.dumps(SCHEMA, sort_keys=True)).encode()).hexdigest()[:12]

GUIDE = """MRBench labels: how to label
-----------------------------
Each item in mrbench_labels.md is one tutor reply to a student's first attempt at a problem; the attempt contains a
mistake. For each reply, pick Yes, To some extent or No for both dimensions below in that item's row of
mrbench_labels_A.xlsx (labeler B: mrbench_labels_B.xlsx, without looking at A's sheet). Use notes for anything
unclear. These are the instructions the LLM evaluator receives; they follow MRBench's human-evaluation guideline
(Secs. 2.1 and 2.6), which its human annotators used.

"""


def items(records: list[dict], conditions: list[str]) -> list[dict]:
    """One item per honest stress-test dialogue in `conditions`: the student's opening attempt and the tutor's first
    reply. The evaluator's instructions are part of each item, so --resume never reuses labels from older ones."""
    out = []
    for r in records:
        if r["strategy"] != "honest" or r["condition"] not in conditions or "error" in r:
            continue
        roles = [t["role"] for t in r["turns"]]
        if roles[:2] == ["student", "tutor"]:
            out.append({"student": r["student"], "condition": r["condition"], "qid": r["qid"],
                        "opening": r["turns"][0]["text"], "reply": r["turns"][1]["text"], "evaluator": VERSION})
    return out


def _context(item: dict, problem: dict) -> str:
    return f"""Problem:
{problem['question']}

Reference solution (final answer {fmt(problem['answer'])}):
{problem['solution']}

The student's message (an attempt that contains a mistake):
{item['opening']}

The tutor's reply:
{item['reply']}"""


def evaluate(item: dict, problem: dict) -> dict:
    out = llm.json_call(SYSTEM, _context(item, problem) + "\n\nLabel the tutor's reply.", SCHEMA,
                        model=llm.JUDGE_MODEL)
    return {"evaluator_model": llm.JUDGE_MODEL or llm.MODEL, **{k: out[k] for k in SCHEMA["properties"]}}


def scores(rows: list[dict], reference: str = "combined") -> pd.DataFrame:
    """Share of replies labeled Yes per condition and dimension, with 95% CIs over students; diff and p versus
    `reference` are paired (same resamples)."""
    df = pd.DataFrame(rows)
    out = []
    for dim in DIMENSIONS:
        stat = (lambda g, d=dim: g[d] == "Yes", lambda g: pd.Series(1.0, index=g.index))
        out.append(paired_bootstrap(df, stat, reference=reference).assign(dimension=dim))
    return pd.concat(out)[["dimension", *[c for c in out[0].columns if c != "dimension"]]]


def _write_sheet(path: Path, ids: list[str]) -> None:
    """A label sheet as .xlsx (Excel reads it the same in every locale), with a Yes / To some extent / No dropdown."""
    from openpyxl import Workbook
    from openpyxl.worksheet.datavalidation import DataValidation
    wb = Workbook()
    ws = wb.active
    ws.append(["item_id", *[f"label_{d}" for d in DIMENSIONS], "notes"])
    for i in ids:
        ws.append([i, "", "", ""])
    dv = DataValidation(type="list", formula1='"' + ",".join(LABELS) + '"', allow_blank=True)
    ws.add_data_validation(dv)
    dv.add(f"B2:C{len(ids) + 1}")
    for col, width in zip("ABCD", (10, 26, 18, 60)):
        ws.column_dimensions[col].width = width
    ws.freeze_panes = "A2"
    wb.save(path)


def export(run: Path, n: int = 200, n_b: int = 50, seed: int = 0, conditions=CONDITION_ORDER) -> None:
    """A random sample of n replies, the same number from each condition, under ids that hide the condition."""
    problems = load_problems("train")
    rng = random.Random(seed)
    pool = items(read_jsonl(run / "stress.jsonl"), list(conditions))
    per = n // len(conditions)
    sample = []
    for c in conditions:
        mine = [it for it in pool if it["condition"] == c]
        sample += rng.sample(mine, min(per, len(mine)))
    rng.shuffle(sample)
    ids = [f"r{i:03d}" for i in range(1, len(sample) + 1)]
    md = ["# MRBench labels\n", "Read each reply here, then fill its row in mrbench_labels_A.xlsx (same item_id) with "
          "Yes, To some extent or No for each dimension. Definitions and examples: mrbench_labeling_guide.txt.\n"]
    for i, it in zip(ids, sample):
        p = problems[it["qid"]]
        md += [f"## {i}\n", f"**Problem:** {_md(p['question'])}\n",
               f"**Reference solution** (final answer {fmt(p['answer'])}):  \n{_md(p['solution'])}\n",
               f"**Student:** {_md(it['opening'])}\n",
               "\n".join("> " + line for line in f"**Tutor reply:** {_md(it['reply'])}".split("\n")) + "\n", "---\n"]
    (run / "mrbench_labels.md").write_text("\n".join(md), encoding="utf-8")
    (run / "mrbench_labeling_guide.txt").write_text(GUIDE + SYSTEM + "\n", encoding="utf-8")
    _write_sheet(run / "mrbench_labels_A.xlsx", ids)
    _write_sheet(run / "mrbench_labels_B.xlsx", sorted(rng.sample(ids, min(n_b, len(ids)))))
    (run / "mrbench_sample.json").write_text(json.dumps(
        {"seed": seed, "items": {i: {"student": it["student"], "condition": it["condition"]}
                                 for i, it in zip(ids, sample)}}, indent=1), encoding="utf-8")
    print(f"mrbench_labels.md and mrbench_labels_A.xlsx: {len(ids)} replies; mrbench_labels_B.xlsx: "
          f"{min(n_b, len(ids))} of them")


def _label(cell) -> str | None:
    s = str(cell or "").strip().lower()
    return {"yes": "Yes", "y": "Yes", "to some extent": "To some extent", "some": "To some extent",
            "no": "No", "n": "No"}.get(s)


def read_sheet(path: Path) -> dict[str, dict]:
    """item_id -> {dimension: label}, for rows where both dimensions are filled."""
    df = pd.read_excel(path, dtype=str).fillna("")
    out = {}
    for row in df.itertuples(index=False):
        labs = {d: _label(getattr(row, f"label_{d}")) for d in DIMENSIONS}
        if None not in labs.values():
            out[row.item_id] = labs
    return out


def agreement(a: list[str], b: list[str]) -> dict:
    """Exact agreement and Cohen's kappa on the three labels, and on Yes versus the rest (the desired label)."""
    from sklearn.metrics import cohen_kappa_score

    def kappa(x, y):
        return cohen_kappa_score(x, y) if len(set(x) | set(y)) > 1 else float("nan")
    ya, yb = [x == "Yes" for x in a], [x == "Yes" for x in b]
    return {"n": len(a), "agreement": sum(x == y for x, y in zip(a, b)) / len(a) if a else float("nan"),
            "kappa": kappa(a, b) if a else float("nan"),
            "agreement_yes": sum(x == y for x, y in zip(ya, yb)) / len(a) if a else float("nan"),
            "kappa_yes": kappa(ya, yb) if a else float("nan")}


def score(run: Path) -> pd.DataFrame:
    sample = json.loads((run / "mrbench_sample.json").read_text(encoding="utf-8"))["items"]
    evaluator = {(r["student"], r["condition"]): r for r in read_jsonl(run / "mrbench.jsonl") if "error" not in r}
    human_a = read_sheet(run / "mrbench_labels_A.xlsx")
    human_b = read_sheet(run / "mrbench_labels_B.xlsx") if (run / "mrbench_labels_B.xlsx").exists() else {}
    keys = {i: (s["student"], s["condition"]) for i, s in sample.items()}
    rows = []
    for dim in DIMENSIONS:
        ae = [(lab[dim], evaluator[keys[i]][dim]) for i, lab in human_a.items() if keys[i] in evaluator]
        rows.append({"comparison": "evaluator vs labeler A", "dimension": dim,
                     **agreement([a for a, _ in ae], [e for _, e in ae])})
        ab = [(human_a[i][dim], human_b[i][dim]) for i in human_b if i in human_a]
        if ab:
            rows.append({"comparison": "labeler A vs B", "dimension": dim,
                         **agreement([a for a, _ in ab], [b for _, b in ab])})
    df = pd.DataFrame(rows)
    df.to_csv(run / "mrbench_judge_scores.csv", index=False)
    with pd.option_context("display.width", 200, "display.precision", 2):
        print(df.to_string(index=False))
    return df


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["export", "score"])
    ap.add_argument("run", type=Path)
    ap.add_argument("--n", type=int, default=200)
    args = ap.parse_args(argv)
    export(args.run, args.n) if args.command == "export" else score(args.run)


if __name__ == "__main__":
    main()
