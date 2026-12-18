# Decision model: "was that meant for Swoopr?"

Swoopr keeps listening, so it has to tell commands apart from other speech:
- you talking to people;
- you talking to another assistant;
- other assistants' replies;
- speech-recognition junk.

It must also separate *mentioning* someone ("tell Claude that…", a command for Swoopr) from
*addressing* them ("Claude, what do you think?", not for Swoopr). The prompt is in
[docs/system-prompts.md](../../docs/system-prompts.md).

## Setup (2026-12-17)

- **Cases:**
  - 193 clear-cut real utterances from everyday use, hand-labelled as command or
    other. The recordings are not published.
  - 50 new sentences written for the test, not used while tuning the prompt.
- **Models** were reached through OpenRouter.

## Results

| Model | Prompt | Real utterances | New sentences | Median time |
|---|---|---|---|---|
| mistralai/mistral-nemo | old | 76% | — | — |
| mistralai/mistral-small-2603 | old | 83% | — | — |
| ~openai/gpt-luna-latest | old | 88% | 100% | — |
| mistralai/mistral-nemo | current | 90% | 86–88% | — |
| **~openai/gpt-luna-latest** (used now) | **current** | **97%** (188/193) | **100%** (50/50) | 0.69 s |
| Old setup: Nemo and Luna racing, first answer wins | old | 78% | — | — |

The small model missed short interruptions like "stop, stop" and "wait". Swoopr now uses the
planner model for this decision.
