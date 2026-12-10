---
name: check-prediction-context
description: Use this when a prediction score looks high and I want to know what the model picked up on.
---

# What did the model see?

Open one saved prediction and show me what the model was given before it made its guess. If there are skill tags or notes, tell me where they came from. Check if any of that was written after the answer.

For the tutor project, run `python src/next_answer.py analyze runs/final`. Check how well you can predict just from the turn number. Then show me the scores for first attempts, before the student has said anything in that session.

Show me how many examples went into each score. If we only thought to check first attempts after we saw the other scores, say that too.
