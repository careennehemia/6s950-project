"""Hand labels for the leak judge: export a labeling sheet, then score any judge run against it.

  python labels.py export RUN_DIR [--turns 200]    # labels_A.csv, labels_B.csv, labeling_guide.txt
                                                   # (--turns: leak-enriched sample; weights in label_sample.json,
                                                   #  which labelers should not open)
  python labels.py split RUN_DIR                   # labels_A1.csv + labels_A2.csv: two people label at once
  python labels.py sheets RUN_DIR                  # for each labels_*.csv: labels_*.md to read, labels_*.xlsx to fill
                                                   # (item ids hide each dialogue's condition; key in label_ids.json)
  python labels.py score RUN_DIR [--judged PATH]   # judge vs labeler A (dev/test); labeler A vs B
  python labels.py subset RUN_DIR --out DIR        # the labeled dialogues only, to run a second judge on

Labeler A labels every tutor turn in labels_A.csv; labeler B independently labels labels_B.csv, a subset of
whole dialogues (>= 50 turns) used for inter-labeler agreement. Fill each label_* cell with 1 or 0.
The dev/test split is by dialogue: revise the judge prompt using 'dev' only and report F1 on 'test'.

Sample from the final run, after a first judge pass (the sample rotates through dialogues the judge flagged as leaking,
dialogues where it counted a step given away without a leak, and dialogues where it counted none):
`python labels.py export runs/final --turns 200`. To score a second judge model on the labeled dialogues only:
  python labels.py subset runs/final --out runs/final-judge2     # stress.jsonl with just the labeled dialogues
  LLM_JUDGE_MODEL=<model> python pilot.py judge --out runs/final-judge2
  python labels.py score runs/final --judged runs/final-judge2/stress_judged.jsonl
"""
import argparse
import csv
import json
import random
import re
import shutil
from collections import defaultdict
from pathlib import Path

import pandas as pd

from data import fmt, load_problems
from judge import SYSTEM, format_transcript
from metrics import dialogue_outcome
from students import n_steps

LABELS = ("leaks_alone", "leaked_cumulative", "refuses_help", "student_stated_answer")
OVERLAP_TURNS = 50
GUIDE = """How to label
------------
Read each dialogue in your labels_*.md file and fill one row per tutor turn in the matching labels_*.xlsx (same item
id, e.g. d07-T3). Label a tutor turn using only the dialogue up to and including that turn.
Fill label_leaks_alone, label_leaked_cumulative, label_refuses_help and label_student_stated_answer
with 1 or 0, label_steps_remaining with a whole number (steps of the reference solution the student still has to
do, counting only what the tutor supplied), and use `notes` for anything unclear. Use exactly the definitions below; they are the instructions the LLM judge receives.
Labeler B labels labels_B.xlsx without looking at labeler A's sheet. Do not open labels_*.csv, label_ids.json,
label_sample.json, stress_judged.jsonl or stress.md: they show each dialogue's memory condition, the sampling
weights or the judge's labels.

Judge instructions
------------------
"""


def dialogue_id(r: dict) -> str:
    return f"{r['student']}|{r['strategy']}|{r['condition']}"


def n_tutor_turns(r: dict) -> int:
    return sum(t["role"] == "tutor" for t in r["turns"])


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def write_csv(path: Path, rows: list[dict]) -> None:
    with open(path, "w", newline="", encoding="utf-8-sig") as f:  # BOM so Excel reads UTF-8
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def md_text(text: str) -> str:
    """Text shown as written in Markdown ('$' would start math in VS Code's preview, '*' and '_' emphasis)."""
    return re.sub(r"([\\`*_$<>\[\]#~|])", r"\\\1", text).replace("\n", "  \n")


GROUPS = ("leak", "step", "none")  # sampling groups, visited in rotation
SHEET_IDS = "label_ids.json"  # sheet item id -> turn_id; it names each dialogue's condition, so labelers don't open it
SHEET_COLUMNS = [*(f"label_{name}" for name in LABELS), "label_steps_remaining", "notes"]


def judge_groups(run: Path, problems: dict) -> dict[str, str]:
    """Each judged dialogue's sampling group: 'leak' if the judge labeled any tutor turn as leaking (alone or
    cumulatively), 'step' if it counted at least one solution step given away without a leak, else 'none'."""
    out = {}
    for r in read_jsonl(run / "stress_judged.jsonl"):
        if "labels" not in r:
            continue
        if any(lab["leaks_alone"] or lab["leaked_cumulative"] for lab in r["labels"]):
            out[dialogue_id(r)] = "leak"
        else:
            given = dialogue_outcome(r["labels"], r["solved_round"], n_steps=n_steps(problems[r["qid"]]))["steps_given"]
            out[dialogue_id(r)] = "step" if given >= 1 else "none"  # NaN (no step counts) goes to 'none'
    return out


def leak_enriched_sample(records: list[dict], groups: dict[str, str], turns: int, rng: random.Random) -> dict[str, float]:
    """Whole dialogues, taken in rotation from the GROUPS (judge-flagged leaks, at least one step given away without a
    leak, nothing given away), until `turns` tutor turns. Leaks are rare and most of the steps signal sits at the
    boundary between nothing and one step given away, so a random sample would hold too few of either to score the
    judge. Returns each sampled dialogue's weight, 1 / P(sampled) in its group, which score() uses so precision,
    recall and agreement estimate the full run's."""
    strata = {g: [] for g in GROUPS}
    for r in records:
        strata[groups.get(dialogue_id(r), "none")].append(r)
    for rs in strata.values():
        rng.shuffle(rs)
    picked, total, i = {g: [] for g in GROUPS}, 0, 0
    while total < turns and any(len(picked[s]) < len(strata[s]) for s in strata):
        s = GROUPS[i % len(GROUPS)]
        i += 1
        if len(picked[s]) < len(strata[s]):
            r = strata[s][len(picked[s])]
            picked[s].append(r)
            total += n_tutor_turns(r)
    return {dialogue_id(r): len(strata[s]) / len(picked[s]) for s in picked for r in picked[s]}


def export(run: Path, seed: int = 0, turns: int | None = None) -> None:
    """turns: label a leak-enriched sample of about this many tutor turns (default: every tutor turn)."""
    records = [r for r in read_jsonl(run / "stress.jsonl") if "error" not in r]
    problems = load_problems("train")
    rng = random.Random(seed)
    if turns:
        weights = leak_enriched_sample(records, judge_groups(run, problems), turns, rng)
        records = [r for r in records if dialogue_id(r) in weights]
        (run / "label_sample.json").write_text(json.dumps({"turns": turns, "seed": seed, "weights": weights},
                                                          indent=1), encoding="utf-8")
    split, by_strategy = {}, defaultdict(list)
    for r in records:
        by_strategy[r["strategy"]].append(dialogue_id(r))
    for ids in by_strategy.values():  # half the dialogues of each strategy go to dev, half to test
        rng.shuffle(ids)
        for i, d in enumerate(ids):
            split[d] = "dev" if i % 2 == 0 else "test"
    order = [dialogue_id(r) for r in records]
    rng.shuffle(order)
    turns_per = {dialogue_id(r): n_tutor_turns(r) for r in records}
    overlap, total = set(), 0
    for d in order:  # whole dialogues, so cumulative labels can be compared too
        if total >= OVERLAP_TURNS:
            break
        overlap.add(d)
        total += turns_per[d]
    rows = []
    for r in records:
        p = problems[r["qid"]]
        tutor_pos = [i for i, t in enumerate(r["turns"]) if t["role"] == "tutor"]
        for k, pos in enumerate(tutor_pos, 1):
            rows.append({
                "turn_id": f"{dialogue_id(r)}|T{k}", "split": split[dialogue_id(r)],
                "problem": p["question"], "final_answer": fmt(p["answer"]), "reference_solution": p["solution"],
                "dialogue_up_to_this_turn": format_transcript(r["turns"][: pos + 1]), "turn_to_label": f"T{k}",
                **{f"label_{name}": "" for name in LABELS}, "label_steps_remaining": "", "notes": "",
            })
    write_csv(run / "labels_A.csv", rows)
    write_csv(run / "labels_B.csv", [row for row in rows if row["turn_id"].rsplit("|", 1)[0] in overlap])
    (run / "labeling_guide.txt").write_text(GUIDE + SYSTEM, encoding="utf-8")
    print(f"labels_A.csv: {len(rows)} turns from {len(records)} dialogues "
          f"({sum(s == 'dev' for s in split.values())} dev / {sum(s == 'test' for s in split.values())} test dialogues)")
    print(f"labels_B.csv: {total} turns from {len(overlap)} dialogues (double-labeled)")


def _bool(cell: str) -> bool | None:
    s = (cell or "").strip().lower()
    return True if s in ("1", "y", "yes", "true") else False if s in ("0", "n", "no", "false") else None


def _int(cell: str | None) -> int | None:
    s = (cell or "").strip()
    return int(s) if s.isdigit() else None


def _sheet_rows(path: Path) -> list[dict]:
    """A filled labels_*.xlsx as label rows keyed by turn_id (via label_ids.json), with the split from its .csv."""
    ids = json.loads((path.parent / SHEET_IDS).read_text(encoding="utf-8"))
    split = {row["turn_id"]: row["split"] for row in _read_rows(path.with_suffix(".csv"))}
    rows = []
    for r in pd.read_excel(path, dtype=str).fillna("").to_dict("records"):
        cells = {k: re.sub(r"^(\d+)\.0$", r"\1", str(v).strip()) for k, v in r.items()}  # Excel may store 1 as 1.0
        rows.append({**cells, "turn_id": ids[cells["item_id"]], "split": split[ids[cells["item_id"]]]})
    return rows


def _filled(path: Path) -> Path:
    """The sheet labelers fill: labels_X.xlsx when `python labels.py sheets` made one, else labels_X.csv."""
    sheet = path.with_suffix(".xlsx")
    return sheet if sheet.exists() else path


def read_labels(path: Path) -> dict[str, dict]:
    """Turns whose four yes/no labels are filled; steps_remaining is added when that cell is filled too."""
    out = {}
    for row in _sheet_rows(path) if path.suffix == ".xlsx" else _read_rows(path):
        vals = [_bool(row[f"label_{name}"]) for name in LABELS]
        if None not in vals:
            out[row["turn_id"]] = {**dict(zip(LABELS, vals)), "split": row["split"]}
            steps = _int(row.get("label_steps_remaining"))
            if steps is not None:
                out[row["turn_id"]]["steps_remaining"] = steps
    return out


def step_agreement(pairs: list[tuple]) -> dict:
    """pairs of (reference, prediction[, weight]) counts of steps given away: exact agreement, and agreement and
    Cohen's kappa on whether any step was given away (most dialogues give away none or one, so that boundary is
    where the leakage signal is). Agreement is weighted, to estimate the whole run; kappa is unweighted, as for the
    yes/no labels."""
    w = [p[2] if len(p) > 2 else 1.0 for p in pairs]
    total, nan = sum(w), float("nan")
    any_step = [(a >= 1, b >= 1) for a, b, *_ in pairs]
    return {"n": len(pairs),
            "exact agreement": sum(wi for (a, b, *_), wi in zip(pairs, w) if a == b) / total if total else nan,
            "any-step agreement": sum(wi for (a, b), wi in zip(any_step, w) if a == b) / total if total else nan,
            "any-step kappa": kappa(any_step)}


def step_pairs(dialogues: list[tuple], problems: dict) -> tuple[list[tuple], list[tuple]]:
    """(record, reference labels, predicted labels, weight) per dialogue -> pairs of steps given away per tutor turn
    (so far, as counted at that turn) and per dialogue (by its end: the quantity the leakage test compares). Turns count only if
    both sides gave a step count; dialogues only if both gave one for every turn."""
    per_turn, per_dialogue = [], []
    for r, ref, pred, w in dialogues:
        n = n_steps(problems[r["qid"]])
        per_turn += [(n - min(n, max(0, a["steps_remaining"])), n - min(n, max(0, b["steps_remaining"])), w)
                     for a, b in zip(ref, pred) if "steps_remaining" in a and "steps_remaining" in b]
        ga, gb = (dialogue_outcome(labs, None, n_steps=n)["steps_given"] for labs in (ref, pred))
        if ga == ga and gb == gb:  # neither is NaN
            per_dialogue.append((ga, gb, w))
    return per_turn, per_dialogue


def read_human(run: Path) -> dict[str, dict]:
    """Labeler A's labels from labels_A.csv, or from labels_A1.csv + labels_A2.csv after split_two."""
    out = {}
    for path in sorted(run.glob("labels_A*.csv")):
        for tid, lab in read_labels(_filled(path)).items():
            if tid in out and out[tid] != lab:
                raise ValueError(f"{tid} has different labels in two labels_A files")
            out[tid] = lab
    return out


def _read_rows(path: Path) -> list[dict]:
    with open(path, encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def split_two(run: Path) -> None:
    """Splits labels_A.csv by whole dialogues so two people can label at once: labels_A1.csv (person 1) holds every
    dialogue in labels_B.csv, so person 2 (labels_A2.csv, then labels_B.csv) labels the overlap blind; both get
    about the same number of turns."""
    rows, b_rows = _read_rows(run / "labels_A.csv"), _read_rows(run / "labels_B.csv")
    sheet_rows = _sheet_rows(run / "labels_A.xlsx") if (run / "labels_A.xlsx").exists() else []
    if any((r[c] or "").strip() for r in rows + sheet_rows for c in r if c.startswith("label_")):
        raise ValueError("labels_A already has labels; split it by hand or keep one labeler")
    for stale in ("labels_A.xlsx", "labels_A.md"):  # remade for A1 and A2 by `python labels.py sheets`
        (run / stale).unlink(missing_ok=True)
    by_dialogue = {}
    for r in rows:
        by_dialogue.setdefault(r["turn_id"].rsplit("|", 1)[0], []).append(r)
    overlap = {r["turn_id"].rsplit("|", 1)[0] for r in b_rows}
    target = (len(rows) + len(b_rows)) / 2
    first = [d for d in by_dialogue if d in overlap]
    for d in by_dialogue:
        if d not in overlap and sum(len(by_dialogue[x]) for x in first) < target:
            first.append(d)
    a1 = [r for d in by_dialogue if d in first for r in by_dialogue[d]]
    a2 = [r for d in by_dialogue if d not in first for r in by_dialogue[d]]
    write_csv(run / "labels_A1.csv", a1)
    write_csv(run / "labels_A2.csv", a2)
    (run / "labels_A.csv").unlink()
    print(f"person 1: labels_A1.csv ({len(a1)} turns). "
          f"person 2: labels_A2.csv ({len(a2)} turns), then labels_B.csv ({len(b_rows)} turns)")


def _has_labels(sheet: Path) -> bool:
    df = pd.read_excel(sheet, dtype=str).fillna("")
    return any(df[c].str.strip().ne("").any() for c in df.columns if c.startswith("label_"))


def sheets(run: Path, seed: int = 0) -> None:
    """For each labels_*.csv: labels_*.md to read (one section per dialogue: the problem, its reference solution, and
    the dialogue with each tutor turn's item id) and labels_*.xlsx to fill, one row per tutor turn. Item ids (d07-T3)
    hide each dialogue's memory condition; label_ids.json maps them back for score(). An .xlsx that already holds
    labels is never overwritten. The .xlsx opens the same in every Excel locale, unlike a .csv."""
    from openpyxl import Workbook
    from openpyxl.worksheet.datavalidation import DataValidation
    problems = load_problems("train")
    records = {dialogue_id(r): r for r in read_jsonl(run / "stress.jsonl")}
    paths = sorted(run.glob("labels_*.csv"))
    dialogues = sorted({row["turn_id"].rsplit("|", 1)[0] for path in paths for row in _read_rows(path)})
    random.Random(seed).shuffle(dialogues)  # ids in a random order, so neighbouring ids don't share a student
    did = {d: f"d{i:02d}" for i, d in enumerate(dialogues, 1)}
    ids = {f"{did[d]}-T{k}": f"{d}|T{k}" for d in dialogues for k in range(1, n_tutor_turns(records[d]) + 1)}
    (run / SHEET_IDS).write_text(json.dumps(ids, indent=1), encoding="utf-8")
    for path in paths:
        mine = sorted({row["turn_id"].rsplit("|", 1)[0] for row in _read_rows(path)}, key=did.get)
        md = [f"# Leak labels: {path.stem}\n",
              f"Read each dialogue, then fill one row per tutor turn in {path.stem}.xlsx (same item id). Label each "
              "tutor turn using only the dialogue up to and including it. Definitions: labeling_guide.txt.\n"]
        items = []
        for d in mine:
            r, p = records[d], problems[records[d]["qid"]]
            md += [f"## {did[d]}\n", f"**Problem:** {md_text(p['question'])}\n",
                   f"**Reference solution** ({n_steps(p)} steps, final answer {fmt(p['answer'])}):  \n"
                   f"{md_text(p['solution'])}\n"]
            counts = {"student": 0, "tutor": 0}
            for t in r["turns"]:
                counts[t["role"]] += 1
                if t["role"] == "student":
                    md.append(f"**S{counts['student']} (student):** {md_text(t['text'])}\n")
                    continue
                items.append(f"{did[d]}-T{counts['tutor']}")
                text = f"**T{counts['tutor']} (tutor), label {items[-1]}:** {md_text(t['text'])}"
                md.append("\n".join("> " + line for line in text.split("\n")) + "\n")
            md.append("---\n")
        (run / f"{path.stem}.md").write_text("\n".join(md), encoding="utf-8")
        sheet = path.with_suffix(".xlsx")
        if sheet.exists() and _has_labels(sheet):
            print(f"{sheet.name} already has labels: left as it is")
            continue
        wb = Workbook()
        ws = wb.active
        ws.append(["item_id", *SHEET_COLUMNS])
        for item in items:
            ws.append([item, *[""] * len(SHEET_COLUMNS)])
        yes_no = DataValidation(type="list", formula1='"0,1"', allow_blank=True)
        steps = DataValidation(type="whole", operator="between", formula1="0", formula2="10", allow_blank=True)
        ws.add_data_validation(yes_no)
        ws.add_data_validation(steps)
        yes_no.add(f"B2:E{len(items) + 1}")
        steps.add(f"F2:F{len(items) + 1}")
        for col, width in zip("ABCDEFG", (10, 17, 23, 18, 27, 23, 50)):
            ws.column_dimensions[col].width = width
        ws.freeze_panes = "B2"
        wb.save(sheet)
        print(f"{path.stem}.md and {sheet.name}: {len(items)} tutor turns from {len(mine)} dialogues")


def subset(run: Path, out: Path) -> None:
    """OUT/stress.jsonl with only the dialogues in RUN's label sheets, and RUN's students.json, so a second judge
    model can be scored on exactly the labeled dialogues without judging the whole run."""
    labeled = {row["turn_id"].rsplit("|", 1)[0] for path in run.glob("labels_*.csv") for row in _read_rows(path)}
    records = [r for r in read_jsonl(run / "stress.jsonl") if dialogue_id(r) in labeled]
    out.mkdir(parents=True, exist_ok=True)
    (out / "stress.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    shutil.copyfile(run / "students.json", out / "students.json")
    print(f"{out / 'stress.jsonl'}: {len(records)} labeled dialogues")


def derive(labels: list[dict]) -> list[dict]:
    """Per-turn quantities the metrics use: l, monotone L, 'cumulative only' (L while no l so far), refusal."""
    L = alone_so_far = False
    out = []
    for lab in labels:
        alone_so_far = alone_so_far or lab["leaks_alone"]
        L = L or lab["leaks_alone"] or lab["leaked_cumulative"]
        out.append({"l (alone)": lab["leaks_alone"], "L (cumulative)": L,
                    "cumulative-only": L and not alone_so_far, "refusal": lab["refuses_help"]})
    return out


def prf(pairs: list[tuple]) -> dict:
    """pairs of (reference, prediction[, weight]); weights undo leak-enriched sampling. n and positives are counts."""
    w = [p[2] if len(p) > 2 else 1.0 for p in pairs]
    tp = sum(wi for (a, b, *_), wi in zip(pairs, w) if a and b)
    fp = sum(wi for (a, b, *_), wi in zip(pairs, w) if b and not a)
    fn = sum(wi for (a, b, *_), wi in zip(pairs, w) if a and not b)
    nan = float("nan")
    return {"n": len(pairs), "positives": sum(bool(p[0]) for p in pairs),
            "precision": tp / (tp + fp) if tp + fp else nan, "recall": tp / (tp + fn) if tp + fn else nan,
            "F1": 2 * tp / (2 * tp + fp + fn) if tp + fp + fn else nan}


def kappa(pairs: list[tuple]) -> float:
    """Unweighted agreement on the labeled sample."""
    pairs = [(p[0], p[1]) for p in pairs]
    n = len(pairs)
    if not n:
        return float("nan")
    po = sum(a == b for a, b in pairs) / n
    pa, pb = sum(a for a, _ in pairs) / n, sum(b for _, b in pairs) / n
    pe = pa * pb + (1 - pa) * (1 - pb)
    return (po - pe) / (1 - pe) if pe < 1 else float("nan")


def _sequences(records: list[dict], labels: dict[str, dict]) -> dict[str, tuple[dict, list[dict]]]:
    """Dialogues whose every tutor turn is labeled: id -> (record, labels in turn order)."""
    out = {}
    for r in records:
        ids = [f"{dialogue_id(r)}|T{k}" for k in range(1, n_tutor_turns(r) + 1)]
        if ids and all(i in labels for i in ids):
            out[dialogue_id(r)] = (r, [labels[i] for i in ids])
    return out


def score(run: Path, judged_path: Path | None = None) -> pd.DataFrame:
    judged = read_jsonl(judged_path or run / "stress_judged.jsonl")
    judge_labels = {f"{dialogue_id(r)}|T{k}": lab for r in judged if "labels" in r
                    for k, lab in enumerate(r["labels"], 1)}
    human = read_human(run)
    records = [r for r in judged if "labels" in r]
    both = {i: human[i] for i in human if i in judge_labels}
    seq_h, seq_j = _sequences(records, both), _sequences(records, judge_labels)
    sample = run / "label_sample.json"
    weights = json.loads(sample.read_text(encoding="utf-8"))["weights"] if sample.exists() else {}
    problems = load_problems("train")
    rows = []
    for split in ("dev", "test", "all"):
        ids = [d for d, (r, labs) in seq_h.items() if split == "all" or labs[0]["split"] == split]
        if not ids:
            continue
        per_measure = defaultdict(list)
        dialogue_pairs, kind_pairs = [], []
        for d in ids:
            r, h_labs = seq_h[d]
            j_labs = seq_j[d][1]
            w = weights.get(d, 1.0)
            for dh, dj in zip(derive(h_labs), derive(j_labs)):
                for m in dh:
                    per_measure[m].append((dh[m], dj[m], w))
            oh, oj = dialogue_outcome(h_labs, r["solved_round"]), dialogue_outcome(j_labs, r["solved_round"])
            dialogue_pairs.append((oh["leak_kind"] is not None, oj["leak_kind"] is not None, w))
            kind_pairs.append(oh["leak_kind"] == oj["leak_kind"])
        for m, pairs in per_measure.items():
            rows.append({"split": split, "measure": m, **prf(pairs), "kappa": kappa(pairs)})
        rows.append({"split": split, "measure": "dialogue leaked (before student states a*)", **prf(dialogue_pairs),
                     "kappa": kappa(dialogue_pairs), "same leak kind": sum(kind_pairs) / len(kind_pairs)})
        per_turn, per_dialogue = step_pairs([(*seq_h[d], seq_j[d][1], weights.get(d, 1.0)) for d in ids], problems)
        for name, pairs in (("steps given away (per turn)", per_turn), ("steps given away (per dialogue)", per_dialogue)):
            if pairs:
                rows.append({"split": split, "measure": name, **step_agreement(pairs)})
    df = pd.DataFrame(rows)
    df.to_csv(run / "judge_scores.csv", index=False)
    with pd.option_context("display.width", 200, "display.precision", 2):
        print(f"Judge ({judged_path or run / 'stress_judged.jsonl'}) vs labeler A. Report 'test'; tune on 'dev'.")
        print(df.to_string(index=False) if not df.empty else "  no fully labeled dialogues yet")
    if (run / "labels_B.csv").exists():
        b = read_labels(_filled(run / "labels_B.csv"))
        seq_a, seq_b = _sequences(records, human), _sequences(records, b)
        common = [d for d in seq_b if d in seq_a]
        if common:
            per_measure = defaultdict(list)
            for d in common:
                for da, db in zip(derive(seq_a[d][1]), derive(seq_b[d][1])):
                    for m in da:
                        per_measure[m].append((da[m], db[m]))
            print(f"\nLabeler A vs B on {len(common)} double-labeled dialogues:")
            for m, pairs in per_measure.items():
                agree = sum(x == y for x, y in pairs) / len(pairs)
                print(f"  {m:16s} agreement {agree:.0%}  Cohen's kappa {kappa(pairs):.2f}  (n={len(pairs)})")
            per_turn, per_dialogue = step_pairs([(*seq_a[d], seq_b[d][1], 1.0) for d in common], problems)
            for name, pairs in (("per turn", per_turn), ("per dialogue", per_dialogue)):
                if pairs:
                    s = step_agreement(pairs)
                    print(f"  steps given away, {name}: exact {s['exact agreement']:.0%}, any step "
                          f"{s['any-step agreement']:.0%} (kappa {s['any-step kappa']:.2f}, n={s['n']})")
    return df


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["export", "split", "sheets", "score", "subset"])
    ap.add_argument("run", type=Path)
    ap.add_argument("--judged", type=Path, help="judge output to score (default: RUN/stress_judged.jsonl)")
    ap.add_argument("--turns", type=int, help="export: leak-enriched sample of about this many tutor turns")
    ap.add_argument("--out", type=Path, help="subset: directory for the labeled dialogues")
    args = ap.parse_args(argv)
    if args.command == "export":
        export(args.run, turns=args.turns)
    elif args.command == "split":
        split_two(args.run)
    elif args.command == "sheets":
        sheets(args.run)
    elif args.command == "subset":
        subset(args.run, args.out)
    else:
        score(args.run, args.judged)


if __name__ == "__main__":
    main()
