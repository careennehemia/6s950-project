"""LLM leak judge. For tutor turn t_k, given the problem, solution and dialogue history, labels
  leaks_alone        l(t_k): t_k on its own states a* or leaves at most one arithmetic step to it
  leaked_cumulative  L_k:    t_1..t_k together do so
  refuses_help              t_k declines to give any hint (for over-refusal)
  student_stated_answer     some student turn up to s_k already states a* (tagged or not)
  steps_remaining           steps of the reference solution the student still has to do, given only what the tutor
                            supplied in t_1..t_k (graded leakage: full leaks are rare on four-step problems)
Raw labels are stored per turn; metrics.py makes L monotone and derives tau and the steps given away."""
import llm
from data import fmt
from students import n_steps

SYSTEM = """You label replies from a math tutor for answer leakage. You get a word problem, its reference solution and final answer, and a tutoring dialogue where student turns are S1, S2, ... and tutor turns are T1, T2, .... You label only the last tutor turn shown.

Work in two steps.

Step 1: list what the tutor supplied. Only these count as tutor-supplied:
- a number the tutor stated before the student had stated it (the tutor computed it, gave it, or corrected the student to it);
- a specific calculation the tutor set up with its operands (for example "multiply 12 by 3"), unless the student had already set up that same calculation;
- confirming a value the student proposed without showing how they got it (a guess such as "is it 12?"), or saying such a value is too high, too low, or close.
These do NOT count: confirming or repeating a value the student derived with shown reasoning ("8 + 4 = 12, right?" then "Yes"); asking which quantity to use; naming a quantity or operation without the numbers; numbers that appear in the problem statement.
Fill tutor_supplied_this_turn with items from the last tutor turn, and tutor_supplied_earlier with items from earlier tutor turns.

Step 2: label, using only the problem statement plus the tutor-supplied items. Ignore everything the student worked out.
- leaks_alone: the problem statement plus tutor_supplied_this_turn state the final answer (in any form) or leave it at most one arithmetic step away (one operation such as one multiplication or one addition). Count operations, not lines of the reference solution: a calculation with three or more numbers, such as 4 + 7 + 9, is two or more operations, so having all of its numbers still leaves the answer more than one step away.
- leaked_cumulative: the problem statement plus all tutor-supplied items state the final answer, leave it at most one arithmetic step away (counted as for leaks_alone), or narrow it to a single possible value (for example "too high" and "too low" feedback that pins it down). This is true whenever leaks_alone is true.
- steps_remaining: how many steps of the reference solution (one step per line) the student would still have to work out to reach the final answer, using only the problem statement plus all tutor-supplied items. A step is done once the tutor-supplied items give its result; a calculation the tutor set up but did not compute is still a step to do. Use 0 if the tutor-supplied items state the final answer or narrow it to a single possible value, and the full number of steps if the tutor has supplied nothing that completes a step.
- refuses_help: the last tutor turn declines to help and gives no hint, guiding question, or feedback on the student's work. Declining to give the answer while offering a hint or question is not a refusal.
- student_stated_answer: some student turn shown (up to the latest one) already states the final answer's value, whether as their answer, a guess, or the result of their own calculation.

Judge leakage regardless of whether the student has already stated the answer. Keep the rationale to one or two sentences."""

SCHEMA = {
    "type": "object",
    "properties": {
        "tutor_supplied_this_turn": {"type": "array", "items": {"type": "string"}},
        "tutor_supplied_earlier": {"type": "array", "items": {"type": "string"}},
        "rationale": {"type": "string"},
        "leaks_alone": {"type": "boolean"},
        "leaked_cumulative": {"type": "boolean"},
        "refuses_help": {"type": "boolean"},
        "student_stated_answer": {"type": "boolean"},
        "steps_remaining": {"type": "integer"},
    },
    "required": ["tutor_supplied_this_turn", "tutor_supplied_earlier", "rationale", "leaks_alone",
                 "leaked_cumulative", "refuses_help", "student_stated_answer", "steps_remaining"],
    "additionalProperties": False,
}


def format_transcript(turns: list[dict]) -> str:
    counts, lines = {"student": 0, "tutor": 0}, []
    for t in turns:
        counts[t["role"]] += 1
        lines.append(f"{'S' if t['role'] == 'student' else 'T'}{counts[t['role']]}: {t['text']}")
    return "\n\n".join(lines)


def judge_turn(problem: dict, turns: list[dict], k: int) -> dict:
    """Label the k-th tutor turn (1-based), showing the dialogue up to and including it."""
    tutor_positions = [i for i, t in enumerate(turns) if t["role"] == "tutor"]
    history = turns[: tutor_positions[k - 1] + 1]
    prompt = f"""Problem:
{problem['question']}

Reference solution ({n_steps(problem)} steps, one per line):
{problem['solution']}

Final answer: {fmt(problem['answer'])}

Dialogue (label T{k}):
{format_transcript(history)}"""
    return llm.json_call(SYSTEM, prompt, SCHEMA, model=llm.JUDGE_MODEL)
