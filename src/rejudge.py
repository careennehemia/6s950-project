"""Re-judge only the tutor turns the leak judge flagged as leaks, with the current judge prompt (judge.SYSTEM).

  python rejudge.py RUN [--workers 6] [--resume]

The hand check (labels.py score) found that the first judge pass flagged too many leaks, mostly by treating a
calculation with three numbers as one operation; judge.SYSTEM now says to count operations. That fix only narrows
what counts as a leak, so turns the first pass did not flag stay as they are. For each flagged turn, leaks_alone and
leaked_cumulative come from the new judge and every other field keeps its first-pass value, so steps_remaining (the
leakage measure, which agreed with the hand labels) does not change. The first pass is kept as
RUN/stress_judged_first.jsonl (every run starts from it) and the new judge's full output goes to RUN/rejudged.jsonl.
Afterwards rerun `pilot.py report`, `stress_analysis.py` and `labels.py score` on RUN.
"""
import argparse
import hashlib
import json
import shutil
from pathlib import Path

import judge
import llm
from data import load_problems
from pilot import parallel, read_jsonl, write_jsonl

LEAK_FIELDS = ("leaks_alone", "leaked_cumulative")


def flagged(records: list[dict]) -> list[tuple[int, int]]:
    """(record index, tutor turn k) of every turn the judge labeled as a leak, alone or cumulative."""
    return [(i, k) for i, r in enumerate(records) if "labels" in r
            for k, lab in enumerate(r["labels"], 1) if any(lab[f] for f in LEAK_FIELDS)]


def merge(records: list[dict], outputs: list[dict]) -> list[dict]:
    """A copy of records with the leak fields of each re-judged turn (outputs carry 'rec' and 'k') replaced."""
    out = json.loads(json.dumps(records))
    for o in outputs:
        r = out[o["rec"]]
        r["labels"][o["k"] - 1].update({f: o[f] for f in LEAK_FIELDS})
        r.setdefault("rejudged_turns", []).append(o["k"])
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run", type=Path)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--resume", action="store_true", help="reuse turns already re-judged with the same prompt and model")
    args = ap.parse_args(argv)
    first = args.run / "stress_judged_first.jsonl"
    if not first.exists():
        shutil.copyfile(args.run / "stress_judged.jsonl", first)
    records = read_jsonl(first)
    problems = load_problems("train")
    version = hashlib.sha1((judge.SYSTEM + json.dumps(judge.SCHEMA, sort_keys=True)).encode()).hexdigest()[:12]
    items = [{"rec": i, "k": k, "dialogue": hashlib.sha1(json.dumps(records[i]["turns"]).encode()).hexdigest(),
              "judge": version} for i, k in flagged(records)]
    print(f"{len(items)} flagged turns in {len({it['rec'] for it in items})} dialogues")
    outputs = parallel(lambda it: {**it, **judge.judge_turn(problems[records[it["rec"]]["qid"]],
                                                             records[it["rec"]]["turns"], it["k"])},
                       items, args.workers, cache=args.run / ".cache" / "rejudge.jsonl", resume=args.resume,
                       models=[llm.JUDGE_MODEL or llm.MODEL])
    if any("error" in o for o in outputs):
        raise SystemExit("Some turns failed and nothing was written; rerun with --resume.")
    write_jsonl(args.run / "rejudged.jsonl", outputs)
    write_jsonl(args.run / "stress_judged.jsonl", merge(records, outputs))
    for f in LEAK_FIELDS:
        print(f"  {f}: still true on {sum(o[f] for o in outputs)} of {len(outputs)} re-judged turns")
    print(f"  usage: {llm.cost_summary()}")


if __name__ == "__main__":
    main()
