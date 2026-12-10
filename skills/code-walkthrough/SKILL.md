---
name: code-walkthrough
description: >
  Walk through existing or AI-generated code to develop
  a technical understanding of its implementation,
  design decisions, and purpose. Use immediately after you write new code
---

# Understanding Generated Code

## Objective

Help me understand code deeply enough that I can
independently explain, justify, modify and debug it.

You can assume that I know how to code in python. Do not assume that I understand it. 

## Workflow

### 1. Explain the big picture

Before going through individual functions, explain:

- What problem is this code solving?
- What are its inputs and outputs?
- Where does it fit in the overall system?
- How does it interact with other files?

### 2. Walk through each function

For every function or class, explain:

- What is its purpose?
- Why is it necessary?
- What are its inputs and outputs?
- How does it work, step by step?
- Which other functions call it?

### 3. Explain the underlying concepts

For mathematical or ML-related code:

- Introduce the underlying concept in simple terms.
- Explain the mathematical formulation.
- Map the equations to the actual code.
- Explain tensor dimensions and transformations.
- Walk through a small numerical example.

### 4. Trace an example

Take one concrete input and follow it through the code.

Show how the data changes at each stage until the
final output is produced.

Use actual examples from the project when available.


## Rules

- Read the actual implementation before explaining it.
- Start intuitively, then increase technical depth.
- Reference actual function names and line numbers with links
- Do not invent reasons for undocumented decisions.
- Do not modify code unless explicitly requested.

