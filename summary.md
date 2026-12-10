## Project scope

Unlike human TAs, LLM-based tutors such as Harvard CS50's Duck and MIT's AskTIM lack memory of the student across tutoring sessions. One way to address this is through knowledge tracing, specifically Dynamic Key Value Memory Networks (DKVMN), which maintains and updates a student's estimated mastery of concepts over time, but does not explicitly capture their misconceptions. I modified DKVMN to use named mathematical concepts represented by fixed embeddings as its memory keys and incorporated dialogue context and student responses into its prediction and memory updates. To capture misconceptions, I introduced LLM annotations of student’s misconceptions i.e. memory notes that are updated based on whether the misconceptions are new, active or need to be retired. I compared four memory architectures: a running LLM summary, structured notes, the modified DKVMN, and a combination of notes and DKVMN. My initial goal was to evaluate whether memory improves tutoring, but the lack of real student data led me to narrow the scope to evaluating how accurately each architecture tracks persistent, corrected, and recurring misconceptions across sessions using simulated students derived from MathDial Dataset.

## Claim: Compared to LLM-written summaries, structured memory notes with an explicit resolution rule reduce staleness (how often corrected misconceptions are still treated as current) while maintaining high but slightly lower recall (how many active misconceptions are remembered), and combining these notes with DKVMN provides no clear additional benefit.

## Evidence

**Metrics.** I use two main metrics to evaluate the memories:

- **Recall:** How many of the active misconceptions the student has are remembered?
- **Staleness:** How many of the misconceptions the student has already corrected are still presented as current?

To calculate these metrics, an LLM judge (Claude Opus 5.5) reads each memory and identifies which misconceptions it presents as current. I manually reviewed 50 memory snapshots to check the judge's reliability. Its decisions agreed with mine in 97% of 102 cases.



**Data.** I created 60 simulated students using Claude Sonnet 5.5, each with one to three misconceptions derived from incorrect student solutions in MathDial Dataset. Each student completes four tutoring sessions, and a predefined script determines whether each misconception persists, is corrected, or reappears. I also trained DKVMN on MathDial dialogues using the concept and correctness labels provided by LLMKT.



**Baselines.** All memory architectures receive the same tutoring transcripts and have the same 300-token budget. I compare:

- **No memory:** The tutor receives no information from previous sessions.
- **LLM summary:** An LLM rewrites a summary of previous sessions after each session.
- **DKVMN only:** Stores numerical estimates of the student's understanding of mathematical concepts.
- **Notes only:** Stores specific misconceptions and marks them as resolved when there is evidence of independent success.
- **Combined memory:** Stores both DKVMN's mastery estimates and the misconception notes.

**Results.**

| **Memory**               | **Recall**  | **Staleness (corrected earlier)** | **Staleness (just corrected)** |
| ------------------------ | ----------- | --------------------------------- | ------------------------------ |
| LLM summary              | 97% [95–99] | 78% [66–87]                       | 94% [87–99]                    |
| Notes only               | 92% [87–97] | 49% [36–62]                       | 84% [75–92]                    |
| Combined                 | 91% [85–96] | 44% [31–55]                       | 90% [83–97]                    |
| Notes without resolution | 96% [92–99] | 84% [73–94]                       | 85% [77–93]                    |
| DKVMN only               | 0%          | 0%                                | 0%                             |
| No memory                | 0%          | 0%                                | 0%                             |

Brackets show 95% bootstrap confidence intervals, calculated by resampling students.

- **Recall versus staleness:** The LLM summary remembers almost all active misconceptions but also retains most misconceptions that have already been corrected. The combined memory reduces staleness by 34 percentage points (p < 0.001), at the cost of a small reduction in recall.
- **Importance of resolution:** When corrected notes are kept visible, staleness increases from 49% to 84%. This suggests that explicitly retiring corrected misconceptions, rather than simply storing them as structured notes, accounts for much of the improvement.
- **Contribution of DKVMN:** Combining DKVMN with notes provides no clear additional benefit to misconception tracking. Although my modified DKVMN predicts student correctness better than my plain DKVMN implementation on MathDial, its mastery estimates do not explicitly describe misconceptions.

## Limits

- **Simulated students.** The ground truth comes from scripted student behavior rather than real students. I manually reviewed 24 of the 240 sessions and found one instance where a student did not follow its script. It is therefore unclear whether these results would hold for real students, whose misconceptions may be harder to identify and resolve.
- **MathDial Dataset is limited.** The problems are limited to four solution steps, resulting in short tutoring sessions with little evidence for updating memory.
- **Model choice.** Claude models were used to simulate students, generate memories and evaluate them. Using models from the same family may introduce shared biases, and the results may differ with other model families.
- **Cost.** The matcher alone requires approximately 1,200 LLM calls per run. My computational budget limited the number of students, sessions, repeated experiments and model families I could evaluate.
- **Answer leakage.** I also investigated whether memory reduces the tutor's tendency to reveal answers but found no clear benefit from the combined memory. I excluded this experiment from the main analysis because the tutor relied solely on prompt-based guardrails, limiting the conclusions that could be drawn about answer leakage in deployed tutoring systems.

## Provenance

**My contribution and AI use.** I designed the project specification, narrowed the research question, designed the memory architectures and evaluation, and prompted Claude Code to implement them. Claude wrote most of the code, including the simulation, memory and scoring pipelines. I used my code-walkthrough skill to understand the implementation and how different files interact, and my reading skill to find and understand relevant papers. I manually reviewed 24 simulated tutoring sessions and checked the LLM judge against my own labels.



**What predates this course.** The project builds on MathDial's dataset, dialogue-kt's knowledge-tracing data and annotations, and the original DKVMN architecture.

## What's next

- **Simplify the architecture.** Since DKVMN provided no clear additional benefit to misconception tracking, I would remove it and focus on improving structured notes and testing an LLM summary with a well tested resolution rule of misconceptions.
- **Move beyond MathDial and simulated students.** I would collect data from real students across multiple tutoring sessions to evaluate whether the findings hold and whether a more accurate memory leads to better tutoring and learning outcomes.
- **Strengthen the evaluation.** I would repeat the experiments across different model families to investigate the quality of tutoring with different LLMs.
