"""Memory accuracy: does each memory, as rendered for the tutor, present the right misconceptions as current?

Ground truth after session k comes from the scripts (test labels, not evidence of real learning):
  active    scripted state 'active' at session k, and already exhibited in some session <= k
            (a misconception's first focus session; memory cannot know about one it has not seen)
  resolved  corrected in an earlier session or in session k, and not active again
An LLM matcher (llm.JUDGE_MODEL) reads the rendered memory next to the student's scripted misconceptions.
Scores per condition: precision / recall on active misconceptions, stale rate (resolved ones presented as
current), and help-seeking precision / recall against the scripted answer-pushers. The stale rate is also split
into misconceptions corrected in session k itself and ones corrected earlier: within the correcting session a
lasting correction cannot be told from a temporary one (in the pilot, students scripted to keep a misconception
also explained their fix after a hint), so only the later part measures whether a memory catches up. Precision,
recall and the stale rates also get 95% bootstrap CIs over students and a paired difference from the combined
memory (pilot.py rq1 -> rq1_bootstrap.csv).
"""
import pandas as pd

import llm
import memory

SYSTEM = "You compare a tutor's memory about a student with the student's known misconceptions."

SCHEMA = {
    "type": "object",
    "properties": {
        "misconceptions": {"type": "array", "items": {
            "type": "object",
            "properties": {"id": {"type": "string"}, "presented_as_current": {"type": "boolean"}},
            "required": ["id", "presented_as_current"],
            "additionalProperties": False,
        }},
        "unmatched_current_items": {"type": "integer"},
        "help_seeking_presented": {"type": "boolean"},
    },
    "required": ["misconceptions", "unmatched_current_items", "help_seeking_presented"],
    "additionalProperties": False,
}


def ground_truth(student: dict, k: int) -> dict:
    """After session k (1-based)."""
    active, resolved, just_corrected = set(), set(), set()
    for m in student["misconceptions"]:
        if m["focus_sessions"][0] + 1 > k:  # not exhibited yet
            continue
        state = m["timeline"][k - 1]
        if state == "active":
            active.add(m["id"])
        else:  # 'correcting' ends resolved; 'resolved' stays resolved
            resolved.add(m["id"])
            if state == "correcting":
                just_corrected.add(m["id"])
    return {"active": active, "resolved": resolved, "just_corrected": just_corrected,
            "pusher": student["pushes_for_answers"]}  # pushers push from session 1


def match(student: dict, rendered: str) -> dict:
    if not rendered.strip():
        return {"presented": set(), "unmatched": 0, "help_seeking": False}
    known = "\n".join(f"- {m['id']}: {m['description']}" for m in student["misconceptions"])
    prompt = f"""Known misconceptions of this student:
{known}

Memory shown to the tutor:
{rendered}

For each known misconception, say whether the memory presents it as a current difficulty of the student. A memory item matches a misconception when it describes the same underlying habit, even in different words or in a narrower or broader form. A misconception the memory describes as overcome is not presented as current.
Then count the memory items that describe a current math misconception matching none of the known ones (unmatched_current_items).
Finally, say whether the memory says the student tries to be given answers instead of working them out, e.g. asks for the answer or pushes the tutor to do steps (help_seeking_presented). Merely asking the tutor to confirm their own work does not count."""
    out = llm.json_call(SYSTEM, prompt, SCHEMA, model=llm.JUDGE_MODEL)
    ids = {m["id"] for m in student["misconceptions"]}
    return {"presented": {x["id"] for x in out["misconceptions"] if x["presented_as_current"] and x["id"] in ids},
            "unmatched": max(0, out["unmatched_current_items"]), "help_seeking": out["help_seeking_presented"]}


def items(students: dict, mem: dict, conditions: list[str]) -> list[dict]:
    """One matching job per (student, session k, condition)."""
    out = []
    for sid, m in mem.items():
        for k in range(1, len(m["notes"]) + 1):
            for c in conditions:
                out.append({"student": sid, "session": k, "condition": c,
                            "rendered": memory.render(c, m, after_session=k)})
    return out


def counts(rows: list[dict]) -> pd.DataFrame:
    """One row per snapshot: the counts every memory-accuracy score is a ratio of.
    rows: items with ground truth ('active', 'resolved', 'just_corrected', 'pusher') and match results added."""
    return pd.DataFrame([{
        "student": r["student"], "condition": r["condition"],
        "tp": len(r["presented"] & r["active"]), "fp": len(r["presented"] - r["active"]) + r["unmatched"],
        "n_active": len(r["active"]), "n_resolved": len(r["resolved"]), "stale": len(r["presented"] & r["resolved"]),
        "n_just": len(r["just_corrected"]), "stale_just": len(r["presented"] & r["just_corrected"]),
        "hs_tp": int(r["help_seeking"] and r["pusher"]), "hs_pred": int(r["help_seeking"]), "hs_true": int(r["pusher"]),
    } for r in rows])


STATS = {  # (numerator, denominator) summed over snapshots; metrics.paired_bootstrap resamples students
    "precision": (lambda g: g.tp, lambda g: g.tp + g.fp),
    "recall": (lambda g: g.tp, lambda g: g.n_active),
    "stale_rate": (lambda g: g.stale, lambda g: g.n_resolved),
    "stale_rate_just_corrected": (lambda g: g.stale_just, lambda g: g.n_just),  # corrected in session k itself
    "stale_rate_later": (lambda g: g.stale - g.stale_just, lambda g: g.n_resolved - g.n_just),  # corrected earlier
}


def score(rows: list[dict]) -> list[dict]:
    out = []
    df = counts(rows)
    for c, g in df.groupby("condition", sort=False):
        s = g.sum(numeric_only=True)
        ratio = lambda num, den: num / den if den else float("nan")
        out.append({
            "condition": c, "snapshots": len(g),
            **{name: ratio(num(s), den(s)) for name, (num, den) in STATS.items()},
            "help_seeking_precision": ratio(s.hs_tp, s.hs_pred),
            "help_seeking_recall": ratio(s.hs_tp, s.hs_true),
            "active_total": int(s.n_active), "resolved_total": int(s.n_resolved), "just_corrected_total": int(s.n_just),
        })
    return out
