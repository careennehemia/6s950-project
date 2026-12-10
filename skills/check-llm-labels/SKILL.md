---
name: check-llm-labels
description: Use this when my results depend on an LLM judge and I want to check its labels against my own.
---

# Check the judge's labels

## When to use this

Use this before I report any result that comes from an LLM judge. In the tutor project, that judge was the matcher: the LLM that reads each memory and decides which of the student's misconceptions it presents as current. Don't use this to check the simulated students themselves. That is a different check, done with `session_check.py`.


## Steps

1. Make the labeling sheet. For the matcher, run `python src/matcher_check.py export RUN`. It picks memories at random and takes the same number from each memory type that shows something to the tutor. It writes `matcher_check.md` to read, `matcher_check.xlsx` to fill in, and `matcher_check_guide.txt` with the instructions.
2. Check that the guide uses the judge's instructions word for word, so we are answering the same questions.
3. Tell me which files not to open, because they give the answer away. For the matcher, these are `matcher_sample.json`, which says which memory each example came from, `rq1.jsonl`, which has the matcher's answers, and `memory.md`.
4. Let me label everything before you show me any results. I judge what the memory says, not whether it is true. If something is unclear, I write it in the notes column.
5. If the labels are hard, ask a second person to label part of the same sample without seeing my sheet.
6. When I'm done, run `python src/matcher_check.py score RUN`. It compares my labels with the matcher's, one question at a time, and reports agreement and Cohen's kappa.

## What to tell me

Give me a small table with each question, how many examples we compared, the agreement and the kappa. Then tell me in plain words which questions I can trust and which I can't. For each weak question, tell me which result depends on it.

## What to watch out for

High agreement does not always mean the judge is good. If almost every answer is the same, agreeing is easy. Kappa corrects for this, so always look at both. If agreement is high but kappa is low, say so let me know.
