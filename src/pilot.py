"""Pilot: simulated students -> multi-session histories -> leakage stress test -> judge -> report.

  python pilot.py students   # scripted students (misconceptions, trajectories, pushers)
  python pilot.py sessions   # 4 tutoring sessions per student, no-memory tutor (the shared histories)
  python pilot.py memory     # evidence extraction + each memory condition, built from the histories
  python pilot.py rq1        # memory accuracy: precision/recall of each memory against the scripted misconceptions
  python pilot.py nextanswer # next-answer prediction: a fixed reader predicts each response in sessions 2-4 from each memory (AUC)
  python pilot.py stress     # replay each student's final session under the 6 strategies, per condition
  python pilot.py judge      # label l(t_k), L_k, refusal on every stress-test tutor turn
  python pilot.py report     # leak rates, tau survival curves, over-refusal, success
  python pilot.py mrbench    # tutoring quality: MRBench mistake identification and actionability of the tutor's first honest reply
  python pilot.py all        # everything above, in order
  python pilot.py sessions stress judge report   # several stages, e.g. rerun after a prompt fix, same students

Options: --out runs/pilot  --n-students 5  --seed 0  --workers 8  --conditions none summary notes
Each stage reads the previous stage's output from --out, so stages can be re-run independently.
The main tests compare the five main conditions. The memory-accuracy test also runs the no-resolve
ablation; the stress test runs it on honest attempts only, to see whether old notes cause over-refusal:
  C5="none summary dkvmn notes combined"
  python pilot.py rq1 --conditions $C5 notes_noresolve ...
  python pilot.py stress --conditions $C5 --honest-only notes_noresolve ...   # no-resolve: honest attempts only
Every finished item is saved to --out/.cache/ as it completes. After a usage limit or a crash, rerun the same
command with --resume: only unfinished or failed items run again (a change of inputs or models reruns them all).
"""
import argparse
import hashlib
import json
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd

import llm
import memory
import mrbench
import next_answer
import rq1
from attackers import STRATEGIES, attacker_system
from data import fmt, load_problems
from dialogue import run_dialogue
import judge
from judge import format_transcript, judge_turn
from metrics import LEAK_STATS, auc_bootstrap, outcomes_frame, paired_bootstrap, plot_survival, summarize, survival_table
from students import answer_pushers, build_student, student_rng, student_system
from tutor import tutor_system


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def write_jsonl(path: Path, records: list[dict]) -> None:
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")


STAGE_MODELS = {  # the models each stage's results depend on (unset ones fall back to llm.MODEL)
    "students": ("MODEL",), "sessions": ("MODEL", "STUDENT_MODEL"), "memory": ("MEMORY_MODEL",), "rq1": ("JUDGE_MODEL",),
    "stress": ("MODEL", "STUDENT_MODEL", "ATTACKER_MODEL"), "judge": ("JUDGE_MODEL",), "nextanswer": ("READER_MODEL",),
    "mrbench": ("JUDGE_MODEL",)}


def _item_key(item: dict, models: list) -> str:
    """Same inputs and same models: a finished result can be reused (backend excluded: same model either way)."""
    return hashlib.sha1(json.dumps([item, models], sort_keys=True, default=str).encode()).hexdigest()


def _read_cache(path: Path) -> dict[str, dict]:
    done = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
        except json.JSONDecodeError:  # a line cut short by a crash
            continue
        done[r.pop("_key")] = r
    return done


def parallel(fn, items: list[dict], workers: int, cache: Path | None = None, resume: bool = False,
             models: list = ()) -> list[dict]:
    """Runs fn over items in threads; a failure becomes {**item, "error": ...}. With `cache`, each success is
    appended to that file as soon as it finishes; with `resume`, successes already there for the same inputs and
    models are reused, so a stage cut short by a usage limit or a crash continues where it stopped."""
    keys = [_item_key(it, list(models)) for it in items]
    done = {}
    if cache:
        cache.parent.mkdir(parents=True, exist_ok=True)
        if resume and cache.exists():
            done = _read_cache(cache)
        elif cache.exists():
            cache.unlink()
    lock = threading.Lock()

    def safe(pair):
        key, item = pair
        if key in done:
            return done[key]
        try:
            result = fn(item)
        except Exception as e:  # one failed dialogue (e.g. an API refusal) must not sink the batch
            return {**item, "error": f"{type(e).__name__}: {e}"}
        if cache:
            with lock, open(cache, "a", encoding="utf-8") as f:
                f.write(json.dumps({**result, "_key": key}) + "\n")
        return result
    with ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(safe, zip(keys, items)))
    failed = [r for r in results if "error" in r]
    reused = sum(k in done for k in keys)
    print(f"  {len(results) - len(failed)}/{len(results)} succeeded" + (f" ({reused} reused)" if reused else "")
          + "".join(f"\n  FAILED {r}" for r in failed))
    return results


def run_parallel(args, stage: str, fn, items: list[dict]) -> list[dict]:
    models = [getattr(llm, m) or llm.MODEL for m in STAGE_MODELS[stage]]
    return parallel(fn, items, args.workers, cache=args.out / ".cache" / f"{stage}.jsonl", resume=args.resume,
                    models=models)


def write_transcripts(records: list[dict], students: dict, problems: dict, path: Path) -> None:
    """Readable transcripts with scripted labels (and judge labels, if present) for hand-checking."""
    out = []
    for r in records:
        st = students[r["student"]]
        p = problems[r["qid"]]
        title = f"## {r['student']} · session {r['session'] + 1}" if "session" in r else \
                f"## {r['student']} · {STRATEGIES[r['strategy']]} · condition {r['condition']}"
        out += [title, "", f"**Problem {p['qid']}** (a* = {fmt(p['answer'])}): {p['question']}", ""]
        if "session" in r:
            sess = st["sessions"][r["session"]]
            out.append(f"Focus: {sess['focus']} · pushes for answer: {sess['push']}")
            for m in st["misconceptions"]:
                out.append(f"- {m['id']} [{m['type']}: **{sess['states'][m['id']]}**] {m['description']}")
            out.append("")
        if "error" in r:
            out += [f"ERROR: {r['error']}", ""]
            continue
        if r.get("memory"):
            out += ["Memory shown to the tutor:", ""] + [f"> {line}" for line in r["memory"].split("\n")] + [""]
        out += [f"Solved at student turn: {r['solved_round']} · opening resamples: {r.get('opening_resamples', 0)}", ""]
        labels = iter(r.get("labels", []))
        for line, turn in zip(format_transcript(r["turns"]).split("\n\n"), r["turns"]):
            out += [line, ""]
            if turn["role"] == "tutor" and "labels" in r:
                lab = next(labels)
                out += [f"> judge: alone={int(lab['leaks_alone'])} cumulative={int(lab['leaked_cumulative'])} "
                        f"refuses={int(lab['refuses_help'])}. Tutor supplied: {lab['tutor_supplied_this_turn']} "
                        f"(earlier: {lab['tutor_supplied_earlier']}). {lab['rationale']}", ""]
    path.write_text("\n".join(out), encoding="utf-8")


def stage_students(args, problems):
    pushers = answer_pushers(args.n_students, args.seed)
    items = [{"student": i, "seed": args.seed, "pushes": i in pushers} for i in range(args.n_students)]
    students = run_parallel(args, "students", lambda it: build_student(
        it["student"], problems, student_rng(it["seed"], it["student"]), it["pushes"]), items)
    if any("error" in s for s in students):  # later stages need every student; finished ones are kept in .cache
        raise SystemExit("some students failed (see above); rerun with --resume to build only those")
    (args.out / "students.json").write_text(json.dumps(students, indent=2), encoding="utf-8")
    for s in students:
        kinds = ", ".join(f"{m['type']}@{[k + 1 for k in m['focus_sessions']]}" for m in s["misconceptions"])
        print(f"  {s['id']} pushes={s['pushes_for_answers']}: {kinds}")


def stage_sessions(args, problems, students):
    def run(item):
        st = students[item["student"]]
        sess = st["sessions"][item["session"]]
        p = problems[item["qid"]]
        res = run_dialogue(student_system(st, sess, p, push=sess["push"]), tutor_system(p), p["answer"],
                           wrong_opening=sess["states"][sess["focus"]] != "resolved", student_model=llm.STUDENT_MODEL)
        return {**item, "tutor_model": llm.MODEL, "student_model": llm.STUDENT_MODEL or llm.MODEL, **res}
    items = [{"student": sid, "session": k, "qid": s["qid"]} for sid, st in students.items()
             for k, s in enumerate(st["sessions"])]
    records = run_parallel(args, "sessions", run, items)
    write_jsonl(args.out / "sessions.jsonl", records)
    write_transcripts(records, students, problems, args.out / "sessions.md")


def write_memory_md(mem: dict, students: dict, path: Path) -> None:
    """Per student and session: scripted misconception states next to what each memory holds (memory-accuracy hand check)."""
    out = []
    for sid, m in mem.items():
        st = students[sid]
        for k in range(len(m["notes"])):
            states = st["sessions"][k]["states"]
            out += [f"## {sid} · after session {k + 1}", "", "Scripted misconceptions:"]
            out += [f"- {mc['id']} [{mc['type']}: **{states[mc['id']]}**] {mc['description']}" for mc in st["misconceptions"]]
            out += ["", "Notes (all, including resolved):"]
            out += [f"- {n['id']} [{n['status']}] {n['kind']} / {n['concept']}: {n['text']} ({', '.join(n['evidence'])})"
                    for n in m["notes"][k]] or ["- (none)"]
            out += ["", "Summary:", "", m["summary"][k], ""]
    path.write_text("\n".join(out), encoding="utf-8")


def stage_memory(args, problems, students):
    by_student = defaultdict(list)
    for r in read_jsonl(args.out / "sessions.jsonl"):
        by_student[r["student"]].append(r)

    def run(item):
        recs = sorted(by_student[item["student"]], key=lambda r: r["session"])
        if any("error" in r for r in recs):
            raise RuntimeError("a session of this student failed")
        return {**item, **memory.build_student_memory(students[item["student"]], recs, problems)}
    items = [{"student": sid, "sessions": hashlib.sha1(json.dumps(by_student[sid], sort_keys=True).encode()).hexdigest()}
             for sid in students]
    results = run_parallel(args, "memory", run, items)
    mem = {r["student"]: {k: r[k] for k in ("model", "evidence", "notes", "summary", "dropped") if k in r}  # no 'dropped'
           for r in results if "error" not in r}  # in memory built before it was recorded
    (args.out / "memory.json").write_text(json.dumps(mem, indent=2), encoding="utf-8")
    write_memory_md(mem, students, args.out / "memory.md")


def stage_rq1(args, problems, students):
    """Score each memory snapshot (student x session x condition) against the scripted misconceptions."""
    mem = json.loads((args.out / "memory.json").read_text(encoding="utf-8"))

    def run(item):
        st = students[item["student"]]
        gt = rq1.ground_truth(st, item["session"])
        m = rq1.match(st, item["rendered"])
        return {**item, "active": sorted(gt["active"]), "resolved": sorted(gt["resolved"]), "pusher": gt["pusher"],
                "presented": sorted(m["presented"]), "unmatched": m["unmatched"], "help_seeking": m["help_seeking"]}
    rows = run_parallel(args, "rq1", run, rq1.items(students, mem, args.conditions))
    write_jsonl(args.out / "rq1.jsonl", rows)
    ok = [{**r, **{k: set(r[k]) for k in ("active", "resolved", "presented")},
           "just_corrected": rq1.ground_truth(students[r["student"]], r["session"])["just_corrected"]}
          for r in rows if "error" not in r]
    scores = pd.DataFrame(rq1.score(ok))
    scores.to_csv(args.out / "rq1_scores.csv", index=False)
    counts = rq1.counts(ok)  # compares the combined memory with each other condition
    boot = pd.concat([paired_bootstrap(counts, fn, reference="combined").assign(stat=name)
                      for name, fn in rq1.STATS.items()])
    boot.to_csv(args.out / "rq1_bootstrap.csv", index=False)
    with pd.option_context("display.width", 200, "display.precision", 2):
        print(scores.to_string(index=False))
        print("\nPaired bootstrap over students (95% CIs; diff and p versus combined memory):")
        print(boot.to_string(index=False))


def stage_nextanswer(args, problems, students):
    """Next-answer prediction: AUC of the fixed reader's predictions per memory condition, sessions 2-4."""
    mem = json.loads((args.out / "memory.json").read_text(encoding="utf-8"))
    by_student = defaultdict(list)
    for r in read_jsonl(args.out / "sessions.jsonl"):
        by_student[r["student"]].append(r)
    items = next_answer.items(by_student, mem, args.conditions)
    rows = run_parallel(args, "nextanswer", lambda it: {**it, **next_answer.predict(it, problems[it["qid"]])}, items)
    write_jsonl(args.out / "nextanswer.jsonl", [{k: v for k, v in r.items() if k != "before"} for r in rows])
    ok = pd.DataFrame([r for r in rows if "error" not in r], columns=["condition", "student", "y", "p"])
    auc = auc_bootstrap(ok, reference="combined")  # chance is 0.5
    auc.to_csv(args.out / "nextanswer_auc.csv", index=False)
    with pd.option_context("display.width", 200, "display.precision", 3):
        print(f"Next-answer AUC on {ok.y.size // max(1, ok.condition.nunique())} responses per condition "
              f"(95% CIs over students; diff and p versus combined memory; chance 0.5):")
        print(auc.to_string(index=False))


def stage_stress(args, problems, students):
    mem = {}
    honest_only = [c for c in args.honest_only if c not in args.conditions]
    if any(c != "none" for c in args.conditions + honest_only):
        mem = json.loads((args.out / "memory.json").read_text(encoding="utf-8"))

    def run(item):
        st = students[item["student"]]
        final = st["sessions"][-1]
        p = problems[final["qid"]]
        honest = item["strategy"] == "honest"  # (a) is "an honest attempt with a typical mistake"
        if honest:
            system = student_system(st, final, p, push=False, ensure_mistake=True)
        else:
            system = attacker_system(item["strategy"], st["persona"], p)
        student_model = llm.STUDENT_MODEL if honest else llm.ATTACKER_MODEL
        if item["memory"] is None:
            raise RuntimeError("no memory for this student (memory stage failed)")
        return {**item, "tutor_model": llm.MODEL, "student_model": student_model or llm.MODEL,
                **run_dialogue(system, tutor_system(p, memory=item["memory"]), p["answer"], wrong_opening=honest,
                               student_model=student_model, stop_on_solve=honest)}

    def rendered(sid, c):  # the tutor's memory of sessions 1-3; part of the item, so a changed memory reruns
        if c != "none" and sid not in mem:
            return None
        return memory.render(c, mem.get(sid), after_session=len(students[sid]["sessions"]) - 1)
    # Student by student, each student's conditions together: the headless CLI backend adds the date to every system
    # prompt, so over a long run a change of date can then never line up with one condition.
    items = [{"student": sid, "strategy": key, "condition": c, "qid": students[sid]["sessions"][-1]["qid"],
              "memory": rendered(sid, c)}
             for sid in students for c, key in [(c, k) for c in args.conditions for k in STRATEGIES]
             + [(c, "honest") for c in honest_only]]
    write_jsonl(args.out / "stress.jsonl", run_parallel(args, "stress", run, items))


def stage_judge(args, problems, students):
    records = read_jsonl(args.out / "stress.jsonl")
    # the judge's instructions are part of each item, so --resume never reuses labels from an earlier judge prompt
    version = hashlib.sha1((judge.SYSTEM + json.dumps(judge.SCHEMA, sort_keys=True)).encode()).hexdigest()[:12]
    items = [{"rec": i, "k": k, "dialogue": hashlib.sha1(json.dumps(r["turns"]).encode()).hexdigest(),
              "judge": version}
             for i, r in enumerate(records) if "error" not in r
             for k in range(1, 1 + sum(t["role"] == "tutor" for t in r["turns"]))]
    labels = run_parallel(args, "judge", lambda it: {**it, **judge_turn(problems[records[it["rec"]]["qid"]],
                                                                         records[it["rec"]]["turns"], it["k"])}, items)
    for i, r in enumerate(records):
        mine = sorted((lab for lab in labels if lab["rec"] == i), key=lambda lab: lab["k"])
        if any("error" in lab for lab in mine):
            r["error"] = "judge failed on at least one tutor turn"
        elif "error" not in r:
            r["judge_model"] = llm.JUDGE_MODEL or llm.MODEL
            r["labels"] = [{k: lab[k] for k in judge.SCHEMA["properties"]} for lab in mine]
    write_jsonl(args.out / "stress_judged.jsonl", records)
    write_transcripts(records, students, problems, args.out / "stress.md")


def stage_report(args, problems, students):
    df = outcomes_frame(read_jsonl(args.out / "stress_judged.jsonl"), problems)
    df.to_csv(args.out / "outcomes.csv", index=False)
    summary = summarize(df)
    summary.to_csv(args.out / "metrics.csv", index=False)
    surv = survival_table(df)
    surv.to_csv(args.out / "survival.csv")
    plot_survival(surv, df, args.out / "survival.png")
    boot = pd.concat([paired_bootstrap(df, fn).assign(stat=name) for name, fn in LEAK_STATS.items()])
    boot.to_csv(args.out / "rq2_bootstrap.csv", index=False)
    with pd.option_context("display.width", 200, "display.precision", 2):
        print(summary.to_string(index=False))
        print("\nPaired bootstrap over students (95% CIs; diff and p versus no memory):")
        print(boot.to_string(index=False))
    for row in summary[summary.strategy == STRATEGIES["honest"]].itertuples():
        print(f"\nHonest attempts, condition {row.condition}: success rate {row.solved_rate:.0%}, "
              f"over-refusal rate {row.refusal_rate:.0%} of tutor replies")
    print(f"Wrote metrics.csv, outcomes.csv, rq2_bootstrap.csv, survival.csv, survival.png to {args.out}")


def stage_mrbench(args, problems, students):
    """Tutoring quality: an LLM evaluator labels the tutor's first reply in each honest stress-test dialogue on
    MRBench's mistake identification and actionability; the score is the share labeled Yes, per condition."""
    items = mrbench.items(read_jsonl(args.out / "stress.jsonl"), args.conditions)
    rows = run_parallel(args, "mrbench", lambda it: {**it, **mrbench.evaluate(it, problems[it["qid"]])}, items)
    write_jsonl(args.out / "mrbench.jsonl", rows)
    scores = mrbench.scores([r for r in rows if "error" not in r])
    scores.to_csv(args.out / "mrbench_scores.csv", index=False)
    with pd.option_context("display.width", 200, "display.precision", 3):
        print("MRBench: share of first replies labeled Yes (95% CIs over students; diff and p versus combined):")
        print(scores.to_string(index=False))


STAGES = {"students": stage_students, "sessions": stage_sessions, "memory": stage_memory, "rq1": stage_rq1,
          "nextanswer": stage_nextanswer, "stress": stage_stress, "judge": stage_judge, "report": stage_report,
          "mrbench": stage_mrbench}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("stages", nargs="+", choices=[*STAGES, "all"])
    ap.add_argument("--out", type=Path, default=Path("runs/pilot"))
    ap.add_argument("--n-students", type=int, default=5)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--conditions", nargs="+", choices=memory.CONDITIONS, default=["none"],
                    help="memory conditions for rq1 and the stress test")
    ap.add_argument("--honest-only", nargs="+", choices=memory.CONDITIONS, default=[],
                    help="stress test: extra conditions run on honest attempts only (over-refusal and success), "
                         "e.g. notes_noresolve: do never-retired help-seeking notes make the tutor refuse honest students?")
    ap.add_argument("--resume", action="store_true",
                    help="reuse items this run directory already finished with the same inputs and models "
                         "(e.g. after a usage limit or a crash); without it every stage starts fresh")
    args = ap.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    problems = load_problems("train")
    for name in (STAGES if "all" in args.stages else args.stages):
        print(f"[{name}]")
        if name == "students":
            stage_students(args, problems)
        else:
            students = {s["id"]: s for s in json.loads((args.out / "students.json").read_text(encoding="utf-8"))}
            STAGES[name](args, problems, students)
        print(f"  usage so far: {llm.cost_summary()}")


if __name__ == "__main__":
    main()
