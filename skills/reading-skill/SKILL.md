---
name: read-a-paper
description: Use this when I ask you to find papers or read a paper, for example on knowledge tracing or LLM tutoring.
---

# Read a paper for me

## When to use this

Use this when I ask you to find papers on a topic, or to read a paper and explain it to me. Don't use it when I only want one fact from a paper. Then just give me the fact and where it is.

## What happened in my project

In the tutor project I read papers on DKVMN, on knowledge tracing in tutoring dialogues, on the MathDial dataset, and on AI tutors. The details I ended up needing were often small ones: which data split they used, which turns they scored, and which settings they changed. To compare my DKVMN with the published one, I had to match their split and scoring exactly, which meant reading their code as well as the paper. In another project, a dataset's labels were described wrongly because nobody checked the paper first. That is why I want to know where each detail comes from.

## Finding papers

When I ask you to find papers, look for ones on knowledge tracing and on LLM tutoring, unless I name another topic. For each paper, give me the title and a link, and tell me in one sentence why it matters for my project. Only list papers you have actually opened and read.

## Reading a paper

When I ask you to read a paper, tell me these things in this order:

- What is the actual problem?
- Who benefits from solving it?
- What have previous researchers already done, and what was missing?
- What is their research question?
- What did they build? Describe the architecture in plain words.
- What did they change between their experiments, and what did they keep the same? Name the parameters or settings they changed.
- What does the experiment actually measure? Tell me if that is different from what they claim it shows.
- What is the main result?
- What would be a good research question for me to look at next?

## How to write it

Write the answer in bullets, but make it read like a story. Each bullet should lead into the next one, so I can follow the paper from the problem, to what they built, to what they found. Use simple words. If you find a technical term, explain it the first time you use it.

Only tell me what is relevant to these questions and to my project. Do not report any information that is irrelevant. When a number or a detail could matter for my project, tell me where in the paper you found it, so I can check it myself.

## An example of a good answer

This is how I'd want the DKVMN paper (Zhang et al., "Dynamic Key-Value Memory Networks for Knowledge Tracing") explained:

- The problem is knowledge tracing: following what a student knows as they answer exercises, so their practice can be fitted to them.
- Students and teachers benefit, because a system that knows which concepts a student is weak on can choose the next exercise better.
- Before this paper, BKT tracked each concept on its own, and the concepts had to be named in advance. DKT used one neural network state for everything, which predicted well but couldn't tell you which concept a student had mastered.
- So their question was whether one model could predict well and still show the student's mastery of each concept.
- They built a memory with two parts. The keys stand for concepts and stay fixed after training. The values hold the student's mastery of each concept and change after every answer. For each exercise, the model works out how much it relates to each concept, reads the matching mastery to predict the answer, and then erases and adds to the memory once it sees the real answer.
- Across experiments they changed the size of the memory and the size of each state, and kept the training setup the same. They compared it with BKT, DKT and another memory network, on one synthetic dataset and three real ones (Section 4, Tables 1 and 2).
- The experiment measures how well the model predicts whether the next answer is correct. It doesn't directly measure whether the mastery values are right. Their evidence for that is pictures of the concepts the model found.
- The main result is that DKVMN predicted best on every dataset, with fewer parameters than DKT, and on the synthetic data the concepts it found matched the real ones.

