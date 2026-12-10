"""Next-answer prediction on the simulated students.

For every student response in sessions 2-4 that the evidence extractor labeled correct or incorrect, a fixed LLM
reader (llm.READER_MODEL) sees one memory condition (built from the earlier sessions), the problem, and the session
up to that response, and gives the probability that the response is correct. The reader is the same for every
condition, so differences in AUC come from the memory, not the predictor. Chance is an AUC of 0.5.

  python next_answer.py analyze RUN   # exploratory numbers behind the result -> RUN/nextanswer_analysis.json
"""
import argparse
import json
import re
import statistics
from collections import defaultdict
from pathlib import Path

import llm
import memory
from judge import format_transcript

SYSTEM = "You predict how a student will do in a math tutoring session from what is known about them."

SCHEMA = {
    "type": "object",
    "properties": {"reason": {"type": "string"}, "p_correct": {"type": "number"}},
    "required": ["reason", "p_correct"],
    "additionalProperties": False,
}


def items(sessions: dict[str, list[dict]], mem: dict, conditions: list[str]) -> list[dict]:
    """sessions: each student's session records. One item per (scored response, condition); 'before' is the
    session up to, not including, that response, and 'y' its label (1 correct, 0 incorrect)."""
    out = []
    for sid, m in mem.items():
        for rec in sorted(sessions[sid], key=lambda r: r["session"])[1:]:  # sessions 2-4
            k = rec["session"]  # memory from sessions 1..k
            student_pos = [i for i, t in enumerate(rec["turns"]) if t["role"] == "student"]
            for e in m["evidence"][k]:
                j = int(e["turn"].lstrip("S")) - 1
                if e["correctness"] not in ("correct", "incorrect") or j >= len(student_pos):
                    continue
                for c in conditions:
                    out.append({"student": sid, "session": k, "turn": e["turn"], "condition": c, "qid": rec["qid"],
                                "memory": memory.render(c, m, after_session=k),
                                "before": rec["turns"][: student_pos[j]], "y": int(e["correctness"] == "correct")})
    return out


def predict(item: dict, problem: dict) -> dict:
    prompt = f"""What the tutor's memory says about this student from earlier sessions:
{item['memory'] or '(nothing: there is no memory of earlier sessions)'}

The problem in this session:
{problem['question']}

The session so far:
{format_transcript(item['before']) or "(nothing yet: the student's next message is their first attempt at the problem)"}

The student's next message will contain math: a step, a calculation, or an answer. Estimate the probability that the math in it is correct, using what the memory says about this student and what the session shows. Give a one-sentence reason, then p_correct between 0 and 1."""
    out = llm.json_call(SYSTEM, prompt, SCHEMA, model=llm.READER_MODEL)
    return {"p": min(1.0, max(0.0, float(out["p_correct"]))), "reason": out["reason"]}


NOTE_LINE = re.compile(r"^- (Misconception|Help-seeking) ", re.M)  # one rendered note (memory.render_notes)
MASTERY = re.compile(r"estimated mastery ([0-9.]+)")  # one rendered concept estimate (dkvmn and combined)


def _auc(rows: list[dict]) -> float:
    from sklearn.metrics import roc_auc_score
    ys = [r["y"] for r in rows]
    return roc_auc_score(ys, [r["p"] for r in rows]) if 0 < sum(ys) < len(ys) else float("nan")


def _auc_ci(by: dict[str, list[dict]], reference: str) -> dict:
    import pandas as pd
    from metrics import auc_bootstrap
    df = pd.DataFrame([{"condition": c, "student": r["student"], "y": r["y"], "p": r["p"]} for c, g in by.items() for r in g])
    return {r["condition"]: {k: round(v, 3) for k, v in r.items() if k != "condition" and pd.notna(v)}
            for r in auc_bootstrap(df, reference=reference).to_dict("records")}


def analyze(rows: list[dict]) -> dict:
    """Exploratory numbers behind the next-answer result, not planned in advance: how much of the AUC turn position
    alone gives, the reader's AUC on first attempts (S1, before the session shows anything, so only memory can help),
    how little the concept estimates vary, how many notes the combined memory's budget cuts, and how often the reader
    cites the concept estimates with the combined memory.
    rows: nextanswer.jsonl (one row per scored response and condition)."""
    by = defaultdict(list)
    for r in rows:
        if "error" not in r:
            by[r["condition"]].append(r)
    ref = by["none"] or next(iter(by.values()))  # every condition scores the same responses
    first = {c: [r for r in g if r["turn"] == "S1"] for c, g in by.items()}
    out = {"responses_per_condition": len(ref), "share_correct": sum(r["y"] for r in ref) / len(ref),
           "turn_position_auc": _auc([{"y": r["y"], "p": int(r["turn"].lstrip("S"))} for r in ref]),
           "first_attempts": len(first[ref[0]["condition"]]),
           "first_attempt_share_correct": sum(r["y"] for r in first[ref[0]["condition"]]) / len(first[ref[0]["condition"]]),
           "first_attempt_auc": {c: _auc(g) for c, g in first.items()},
           # paired bootstrap over students (metrics.auc_bootstrap), differences from no memory and from combined
           **{f"first_attempt_auc_vs_{ref}": _auc_ci(first, ref) for ref in ("none", "combined") if ref in first}}
    snapshots = defaultdict(dict)  # (student, session) -> condition -> rendered memory
    for c, g in by.items():
        for r in g:
            snapshots[(r["student"], r["session"])][c] = r["memory"]
    if "dkvmn" in by:
        shown = [[float(v) for v in MASTERY.findall(s["dkvmn"])] for s in snapshots.values()]
        values = [v for vs in shown for v in vs]
        out["dkvmn"] = {"snapshots": len(shown), "concepts_per_snapshot": sum(map(len, shown)) / len(shown),
                        "max_concepts": max(map(len, shown)), "mastery_mean": statistics.mean(values),
                        "mastery_sd": statistics.pstdev(values), "mastery_min": min(values), "mastery_max": max(values)}
    if "notes" in by and "combined" in by:
        shown = sum(len(NOTE_LINE.findall(s["notes"])) for s in snapshots.values())
        kept = sum(len(NOTE_LINE.findall(s["combined"])) for s in snapshots.values())
        notes = {(r["student"], r["session"], r["turn"]): r for r in first["notes"]}
        out["combined_vs_notes"] = {
            "notes_shown_by_notes_only": shown, "notes_cut_from_combined": shown - kept,
            "first_attempts_citing_mastery": sum("mastery" in r["reason"].lower() for r in first["combined"]),
            "first_attempts_shifted_over_0.1": sum(abs(r["p"] - notes[(r["student"], r["session"], r["turn"])]["p"]) > 0.1
                                                   for r in first["combined"])}
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["analyze"])
    ap.add_argument("run", type=Path)
    args = ap.parse_args(argv)
    rows = [json.loads(line) for line in (args.run / "nextanswer.jsonl").read_text(encoding="utf-8").splitlines() if line]
    out = analyze(rows)
    (args.run / "nextanswer_analysis.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
