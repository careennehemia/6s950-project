---
name: resume-model-runs
description: Use this when a run stops partway, or some of the model calls in a run fail.
---

# Pick up the run

## When to use this

Use this when a stage of `pilot.py` stops before it finishes, or finishes with some cases marked as failed. Don't use it when I want to change a prompt or a model and run again on purpose. That is a new run, and it needs its own folder.


## Steps

1. Open the log for the stage that stopped. Find the line that says how many cases succeeded and how many were reused, and read every line that starts with FAILED. Tell me the stage, the error, and how many cases finished.
2. Look in `<run>/.cache/<stage>.jsonl`. `pilot.py` writes each finished case there as soon as it is done, so the finished work is saved even if the final output file is missing.
3. Work out why it failed. If the error mentions memory, the computer ran out of memory, so use fewer workers with `--workers`. If one case keeps failing the same way, look at that case before trying again. If the stage stopped on purpose and printed what to do, follow that.
4. Check whether anything changed since the first run. Compare the prompts, the inputs and the models. If nothing changed, rerun the same command in the same folder and add `--resume`.
5. If something did change, don't reuse the old folder. Copy the run into a new folder and rerun there with `--resume`. The cache only reuses a case when its inputs and models are exactly the same, so only the changed cases will run again.
6. After the rerun, read the log again and check that nothing is still missing.

## What to tell me

Tell me which stage stopped and why. Tell me how many cases were reused, how many ran this time, and which ones still failed. If you worked in a copy of the run, tell me which files I need to copy back into the final run.

## What to watch out for

Never run a stage again without `--resume` if I want to keep the finished work. Without it, `pilot.py` deletes that stage's cache and starts over.

When a judge's prompt changes, the cache won't reuse its old labels, because the prompt is part of each case. That is what I want, but it means rerunning the judge on a whole file can redo much more work than I need. When the leak judge's prompt changed, we only judged the dialogues that had changed, in their own folder.

Don't rerun inside `runs/final`. Always work in a copy, and copy results back only when I say so.
