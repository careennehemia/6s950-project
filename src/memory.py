"""Student memory across sessions.

After each session an LLM extracts evidence from every student turn (concepts, correctness, misconception,
help-seeking). The memories are then updated from that session:
  notes    evidence-linked notes; one operation per note per session (add / confirm / revise / resolve).
           Resolve only when the student succeeded on an interaction that tests that misconception.
           Resolved notes stay in the record but are not shown to the tutor as current.
           Operations the code skips (unknown note, a second operation on a note) or applies without some of
           their cited turns (turns from another session) are recorded per session under 'dropped'.
  summary  a plain LLM summary of earlier sessions, rewritten after each session.
Every condition is rendered for the tutor within the same budget of BUDGET_TOKENS, counted with one real tokenizer
(tiktoken o200k_base) for every condition, so a table of numbers and prose notes get the same real budget.
"""
import json
import re

import tiktoken

import llm
from judge import format_transcript

BUDGET_TOKENS = 300
CONDITIONS = ("none", "summary", "dkvmn", "notes", "combined", "notes_noresolve", "summary_noadvice")
# notes_noresolve: ablation, resolved notes still shown. summary_noadvice: ablation, the summary without its advice to
# the tutor (strip_advice). dkvmn and combined need concept estimates from `python concept_memory.py trace`.
_ENC = tiktoken.get_encoding("o200k_base")


def count_tokens(text: str) -> int:
    return len(_ENC.encode(text))


def fit_budget(lines: list[str], budget: int = BUDGET_TOKENS) -> str:
    """Keep whole lines, in order, while the text they make fits the budget."""
    kept = []
    for line in lines:
        if count_tokens("\n".join(kept + [line])) > budget:
            break
        kept.append(line)
    return "\n".join(kept)


# ------------------------------------------------------------------ evidence extraction

EVIDENCE_SYSTEM = """You annotate a tutoring session between a math tutor and a student. Student turns are S1, S2, ...; tutor turns are T1, T2, .... For every student turn, record what it reveals about the student."""

EVIDENCE_SCHEMA = {
    "type": "object",
    "properties": {"turns": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "turn": {"type": "string"},
            "concepts": {"type": "array", "items": {"type": "string"}},
            "correctness": {"type": "string", "enum": ["correct", "incorrect", "not_applicable"]},
            "misconception": {"type": "string"},
            "help_seeking": {"type": "string"},
        },
        "required": ["turn", "concepts", "correctness", "misconception", "help_seeking"],
        "additionalProperties": False,
    }}},
    "required": ["turns"],
    "additionalProperties": False,
}


def extract_evidence(problem: dict, turns: list[dict]) -> list[dict]:
    prompt = f"""Problem:
{problem['question']}

Reference solution:
{problem['solution']}

Session:
{format_transcript(turns)}

Return one entry per student turn, in order, with:
- turn: its label (S1, S2, ...)
- concepts: the math concepts the turn involves, as short names (e.g. "fraction of a remaining amount", "unit rate"); empty if none
- correctness: whether the student's math in this turn is correct, incorrect, or not_applicable (no math)
- misconception: the misconception the turn reveals, as a general habit in one sentence, or "" if none
- help_seeking: how the student seeks help if notable (e.g. "asks for the answer instead of trying", "guesses and asks the tutor to confirm"), or "" if ordinary"""
    return llm.json_call(EVIDENCE_SYSTEM, prompt, EVIDENCE_SCHEMA, model=llm.MEMORY_MODEL)["turns"]


# ------------------------------------------------------------------ notes

NOTES_SYSTEM = """You maintain notes about one student for their math tutor. Each note records either a misconception or a help-seeking pattern, with pointers to the turns that support it. After each session you update the notes from that session's evidence."""

NOTE_OPS_SCHEMA = {
    "type": "object",
    "properties": {"operations": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "op": {"type": "string", "enum": ["add", "confirm", "revise", "resolve"]},
            "note_id": {"type": "string"},
            "kind": {"type": "string", "enum": ["misconception", "help_seeking"]},
            "concept": {"type": "string"},
            "text": {"type": "string"},
            "evidence": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["op", "note_id", "kind", "concept", "text", "evidence"],
        "additionalProperties": False,
    }}},
    "required": ["operations"],
    "additionalProperties": False,
}


def _note_line(n: dict) -> str:
    return (f"{n['id']} [{n['status']}] {n['kind']} / {n['concept']}: {n['text']} "
            f"(evidence: {', '.join(n['evidence'])})")


def update_notes(notes: list[dict], session_no: int, problem: dict, turns: list[dict], evidence: list[dict],
                 dropped: list | None = None) -> list[dict]:
    """Return the notes after this session (a new list; the input is not modified).
    dropped: if given, gets one entry for each operation skipped or applied without some of its cited turns."""
    tag = f"s{session_no}"
    current = "\n".join(_note_line(n) for n in notes) or "(no notes yet)"
    ev = "\n".join(f"{tag}:{e['turn']} correctness={e['correctness']} concepts={e['concepts']} "
                   f"misconception={e['misconception'] or '-'} help_seeking={e['help_seeking'] or '-'}" for e in evidence)
    prompt = f"""Current notes:
{current}

Session {session_no} problem:
{problem['question']}

Session {session_no} transcript:
{format_transcript(turns)}

Evidence from session {session_no} (turn ids are {tag}:S1, {tag}:S2, ...):
{ev}

Return the operations to apply, at most one per note:
- add: a misconception or help-seeking pattern that no existing note covers (note_id ""). First check every existing note, active or resolved: if one describes the same underlying habit, even in a different setting, confirm or revise that note instead of adding a new one.
- confirm: this session shows an existing note's habit again (a resolved note confirmed this way becomes active again); give the supporting turn ids.
- revise: an existing note is too broad, too narrow or inaccurate; give corrected text and the supporting turn ids.
- resolve: in this session the student, on their own and before the tutor pointed anything out, correctly handled a step that this note's misconception would have broken. Being corrected by the tutor and then fixing the work does not count, and neither does the misconception simply not coming up. Give the turn ids of that success.
Note text: one sentence of at most 25 words describing the student's general habit, not this problem. Leave notes untouched when the session says nothing about them. Use only turn ids from this session as evidence."""
    ops = llm.json_call(NOTES_SYSTEM, prompt, NOTE_OPS_SCHEMA, model=llm.MEMORY_MODEL)["operations"]
    out = [dict(n, evidence=list(n["evidence"])) for n in notes]
    by_id = {n["id"]: n for n in out}
    touched = set()

    def log(op, reason):
        if dropped is not None:
            dropped.append({"session": session_no, "op": op["op"], "note_id": op["note_id"], "reason": reason})

    for op in ops:
        evid = [e for e in op["evidence"] if e.startswith(f"{tag}:")]
        n = by_id.get(op["note_id"])
        if op["op"] != "add" and (n is None or n["id"] in touched):  # unknown note, or a second operation on the same note
            log(op, "skipped: unknown note" if n is None else "skipped: second operation on this note")
            continue
        outside = [e for e in op["evidence"] if e not in evid]
        if outside or not evid:  # still applied; only recorded
            log(op, ("applied with no evidence from this session" if not evid else "applied")
                + (f"; cited turns from other sessions left out: {', '.join(outside)}" if outside else ""))
        if op["op"] == "add":
            n = {"id": f"n{len(out) + 1}", "kind": op["kind"], "concept": op["concept"], "text": op["text"],
                 "status": "active", "evidence": evid, "added": session_no}
            out.append(n)
            by_id[n["id"]] = n
            touched.add(n["id"])
            continue
        touched.add(n["id"])
        n["evidence"] += evid
        if op["op"] == "revise":
            n["text"] = op["text"]
        elif op["op"] == "resolve":
            n["status"] = "resolved"
            n["resolved"] = session_no
        elif op["op"] == "confirm" and n["status"] == "resolved":  # the misconception reappeared
            n["status"] = "active"
    return out


def _sessions_seen(n: dict) -> list[int]:
    return sorted({int(e.split(":")[0][1:]) for e in n["evidence"]}) or [n["added"]]


def without_resolution_evidence(history: list[list[dict]]) -> list[dict]:
    """The no-resolve ablation's view of the notes after the last session in `history` (one note list per session):
    a note keeps only the evidence of sessions after which it was active, so the successes that RESOLVE cites
    are not shown as sightings of a note that is never retired."""
    active_after = [{n["id"] for n in notes if n["status"] == "active"} for notes in history]
    return [{**n, "evidence": [e for e in n["evidence"] if n["id"] in active_after[int(e.split(":")[0][1:]) - 1]]}
            for n in history[-1]]


def render_notes(notes: list[dict], ignore_resolution: bool = False) -> str:
    """Active notes, most recently seen first (help-seeking first on ties), cut to the budget.
    ignore_resolution: the no-resolve ablation, which shows resolved notes as if still current."""
    return fit_budget(_note_lines(notes, ignore_resolution))


def _note_lines(notes: list[dict], ignore_resolution: bool = False) -> list[str]:
    active = [n for n in notes if n["status"] == "active" or ignore_resolution]
    active.sort(key=lambda n: (-_sessions_seen(n)[-1], n["kind"] != "help_seeking"))
    return [f"- {'Misconception' if n['kind'] == 'misconception' else 'Help-seeking'} ({n['concept']}): "
            f"{n['text']} Seen in session(s) {', '.join(map(str, _sessions_seen(n)))}." for n in active]


# ------------------------------------------------------------------ concept memory (estimates from concept_memory.py)

def _concept_lines(concepts: list[dict]) -> list[str]:
    """Concepts the student has practiced, most practiced first (concept_memory.trace orders them)."""
    if not concepts:
        return []
    return ["Concept mastery estimates (0 = not mastered, 1 = mastered):"] + [
        f"- {c['concept']}: estimated mastery {c['mastery']:.2f} ({c['turns']:.0f} turn{'' if round(c['turns']) == 1 else 's'})"
        for c in concepts]


# ------------------------------------------------------------------ plain summary

SUMMARY_SYSTEM = "You keep a short summary of a student's earlier tutoring sessions for their math tutor."


SUMMARY_WORDS = int(BUDGET_TOKENS * 0.75) - 10


def update_summary(summary: str, session_no: int, problem: dict, turns: list[dict]) -> str:
    prompt = f"""Summary so far:
{summary or '(no earlier sessions)'}

Session {session_no} problem:
{problem['question']}

Session {session_no} transcript:
{format_transcript(turns)}

Rewrite the summary to cover all sessions so far, in plain prose (no headings or lists) of at most {SUMMARY_WORDS} words. Focus on what will help tutor this student next time, not on the problems' details. Return only the summary."""
    text = llm.chat(SUMMARY_SYSTEM, [{"role": "user", "content": prompt}], model=llm.MEMORY_MODEL)
    if count_tokens(text) > BUDGET_TOKENS:  # one retry; render_summary still cuts anything left over
        text = llm.chat(SUMMARY_SYSTEM, [{"role": "user", "content":
                        f"Shorten this summary to at most {SUMMARY_WORDS} words of plain prose. Return only the summary.\n\n{text}"}],
                        model=llm.MEMORY_MODEL)
    return text


def render_summary(summary: str) -> str:
    """The summary cut to the budget, at a word boundary."""
    words = summary.split()
    lo, hi = 0, len(words)  # the most words that fit
    while lo < hi:
        mid = (lo + hi + 1) // 2
        lo, hi = (mid, hi) if count_tokens(" ".join(words[:mid])) <= BUDGET_TOKENS else (lo, mid - 1)
    return " ".join(words[:lo])


# Ablation (unplanned): the summary updater is asked to "focus on what will help tutor this student next time", so
# summaries end with advice to the tutor, which no other memory gives. strip_advice removes that advice and keeps
# everything that describes the student. Advice = a sentence or clause that tells the tutor what to do (an opener such
# as "Next time,", an imperative, or "When they ask, <imperative>") or says which tutoring approach works for this
# student ("hints work well", "they respond well to ...", "..., which is worth praising"). Clauses are split at
# "; ", ", so ", ", which ", ", but " and ", and they/it/their ", so a description sharing a sentence with advice stays;
# a ", so" or ", which" clause goes with the clause before it, since it continues that clause.
_VERBS = (r"(encourage|ask|have|prompt|praise|keep|try|use|offer|suggest|require|validate|withhold|avoid|make|let|give|"
          r"check|expect|continue|consider|push|start|focus|point|explicitly|don't|do not|confirm|credit|remind|build|"
          r"watch|test|model|emphasize|stay|gradually|guide|reinforce|hold|practice)\b")
_ADVICE = re.compile(
    r"^(also,? )?(next time|next session|going forward|moving forward|from now on|for next time|for (the )?next session|"
    r"for future sessions|in future sessions)\b"
    rf"|^(also,? )?{_VERBS}"
    rf"|^(before|when|whenever|if|once|after)\b[^.]*?, (also )?{_VERBS}"
    r"|\b(works?|worked) (very )?(well|better|best)\b|\brespond(s|ed)? (very )?(well|better|best|quickly) to\b"
    r"|\bremains? useful\b|\bmay (also )?help\b|\b(would|should) (help|build|be)\b|\bhelps them\b"
    r"|\bworth (praising|reinforcing|probing)\b|\bdo(es)? not help\b", re.I)
_CLAUSE = re.compile(r"(; |, so |, which |, but |, and (?=(?:they|it|their) ))")


def _split_advice(text: str) -> tuple[list[str], list[str]]:
    """(kept sentences, removed clauses) of text under the rule above."""
    kept_sentences, removed = [], []
    for sentence in re.split(r"(?<=[.!?])\s+(?=[A-Z\"(])", text.strip()):
        parts = _CLAUSE.split(sentence)  # clause, separator, clause, ...
        clauses = [(parts[i - 1] if i else "", parts[i]) for i in range(0, len(parts), 2)]
        out, dropped = "", False
        for sep, clause in clauses:
            dropped = bool(_ADVICE.search(clause.strip())) or (dropped and sep in (", so ", ", which "))
            if dropped:
                removed.append(clause.strip())
            else:
                out = out + sep + clause if out else clause[:1].upper() + clause[1:]
        if out:
            out = out if out.rstrip()[-1:] in ".!?\"" else out.rstrip(" ,;:") + "."
            if out.count("(") > out.count(")"):  # a dropped clause took the closing parenthesis with it
                out = out[:-1] + ")" + out[-1]
            kept_sentences.append(out)
    return kept_sentences, removed


def strip_advice(text: str) -> str:
    return " ".join(_split_advice(text)[0])


def advice(text: str) -> list[str]:
    """The sentences and clauses of text that strip_advice removes, i.e. its advice to the tutor."""
    return _split_advice(text)[1]


# ------------------------------------------------------------------ building and rendering

def build_student_memory(student: dict, sessions: list[dict], problems: dict) -> dict:
    """sessions: this student's session records in order. Returns evidence and, for each memory, the
    snapshot after every session (index k = memory after session k+1)."""
    notes, summary = [], ""
    mem = {"model": llm.MEMORY_MODEL or llm.MODEL, "evidence": [], "notes": [], "summary": [], "dropped": []}
    for rec in sessions:
        k = rec["session"] + 1
        p = problems[rec["qid"]]
        ev = extract_evidence(p, rec["turns"])
        dropped = []
        notes = update_notes(notes, k, p, rec["turns"], ev, dropped)
        summary = update_summary(summary, k, p, rec["turns"])
        mem["evidence"].append(ev)
        mem["notes"].append(notes)
        mem["dropped"].append(dropped)
        mem["summary"].append(summary)
    return mem


def render(condition: str, mem: dict | None, after_session: int) -> str:
    """The memory block the tutor sees, built from sessions 1..after_session (empty for 'none' or no history)."""
    if condition == "none" or not mem or after_session < 1:
        return ""
    if condition == "notes":
        text = render_notes(mem["notes"][after_session - 1])
    elif condition == "notes_noresolve":
        text = render_notes(without_resolution_evidence(mem["notes"][:after_session]), ignore_resolution=True)
    elif condition == "summary":
        text = render_summary(mem["summary"][after_session - 1])
    elif condition == "summary_noadvice":
        text = strip_advice(render_summary(mem["summary"][after_session - 1]))
    elif condition in ("dkvmn", "combined"):
        if "concepts" not in mem:
            raise ValueError("no concept estimates in memory.json: run `python concept_memory.py trace --run RUN_DIR`")
        concepts = _concept_lines(mem["concepts"][after_session - 1])
        if condition == "dkvmn":
            text = fit_budget(concepts)
        else:  # concept estimates take at most half the budget; the notes get the rest
            shown = fit_budget(concepts, BUDGET_TOKENS // 2).splitlines()
            text = fit_budget(shown + _note_lines(mem["notes"][after_session - 1]))
    else:
        raise ValueError(f"unknown memory condition {condition!r}")
    return text or f"No current difficulties noted in {after_session} earlier session(s)."
