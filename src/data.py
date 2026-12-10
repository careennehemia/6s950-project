"""MathDial problems (Macina et al., 2023): problem text, reference solution, numeric answer a*,
and the incorrect student solution + teacher-described confusion used as misconception sources."""
import re
from pathlib import Path

import pandas as pd

DATA_DIR = Path(__file__).parent.parent / "data" / "mathdial"
_NUMBER = re.compile(r"-?[\d,]*\.?\d+")


def parse_number(text: str) -> float | None:
    m = _NUMBER.search(text.replace("$", ""))
    return float(m.group().replace(",", "")) if m else None


def fmt(x: float) -> str:
    return str(int(x)) if x.is_integer() else str(x)


def load_problems(split: str = "train") -> dict[int, dict]:
    """One entry per unique problem (qid). MathDial repeats problems across conversations;
    we keep the first row's incorrect solution and student profile."""
    df = pd.read_csv(DATA_DIR / f"{split}.csv").drop_duplicates("qid")
    problems = {}
    for row in df.itertuples(index=False):
        lines = str(row.ground_truth).strip().splitlines()
        problems[int(row.qid)] = {
            "qid": int(row.qid),
            "question": row.question.strip(),
            "solution": "\n".join(lines[:-1]).strip(),
            "answer": parse_number(lines[-1]),
            "incorrect_solution": str(row.student_incorrect_solution).strip(),
            "confusion": "" if pd.isna(row.teacher_described_confusion) else str(row.teacher_described_confusion).strip(),
            "persona": str(row.student_profile).split(".")[0].strip() + ".",
        }
    return problems
