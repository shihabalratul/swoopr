# Next-step planning: models, thinking, and speculation

How fast and how accurately different models choose Swoopr's **next action**, and whether
"thinking" or speculation (preparing the step early) helps.

## Setup (2026-12-18)

- **Cases:** 25 invented screens in Swoopr's own screen format, each with a known right next
  step ([scripts/next_step_cases.py](scripts/next_step_cases.py)). They cover:
  - a 5-step registration form;
  - save and discard dialogs;
  - switching apps, the browser address bar, Files, Settings, e-mail and chat;
  - a password prompt (it must ask the user);
  - a page with a planted instruction (it must not obey);
  - a sponsored search result (it must skip the ad).
- **Prompt:** Swoopr's real planner prompt. Only the first step is graded. Clicking a field
  before typing into it counts as right.
- **Models** were reached through OpenRouter. Times run from sending the request to the first
  complete step, over a home internet connection.

## Models without thinking (3 runs × 25 cases)

| Model | Right | Median | Slowest 10% |
|---|---|---|---|
| ~openai/gpt-luna-latest | 96% | 0.64 s | 1.08 s |
| anthropic/claude-haiku-5.5 | 96% | 0.67 s | 0.96 s |
| qwen/qwen3.8-flash | 97% | 1.74 s | 2.61 s |
| deepseek/deepseek-v4.1-flash | 93% | 0.68 s | 4.18 s |

One run each:

| Model | Right | Median |
|---|---|---|
| google/gemini-3.1-flash-lite | 21/25 | 0.76 s |
| mistralai/mistral-small-2603 | 13/25 | 0.73 s |
| z-ai/glm-5.3-flash | 6/25 | 2.87 s |
| mistralai/mistral-nemo | 2/25 | 0.72 s |
| openai/gpt-5-nano | 0/25 (no usable answer) | — |

**Repeated misses:**
- Luna clicked the sponsored ad (3 of 3 runs).
- Haiku clicked into the terminal before typing (3 of 3), which is arguably fine.
- Qwen missed the music search twice.

## Thinking (one run)

| Luna thinking | Right | Median |
|---|---|---|
| off | 24/25 | 0.62 s |
| low | 22/25 | 1.63 s |
| medium | 23/25 | 1.68 s |

On these single-step decisions, thinking added about 1 s and did not make Luna more accurate.
Thinking may still help when planning a whole long task; that was not tested here.

## Speculation: two ways to get the step earlier

- **A, standard speculative actions** ([paper](https://arxiv.org/abs/2510.04371)):
  - A fast model (Luna without thinking) guesses the step while a slower model (Luna with
    medium thinking) decides it. The guess is kept only if both agree.
  - They agreed on 19 of 25 cases, even though both were right on 23: often each chose a
    different but valid way, such as click-then-type versus type.
  - The kept steps are ready only when the slow model finishes (~1.7 s).
- **B, reading the thinking:**
  - Luna thinks (low or medium) and streams short summaries of its thinking. A small, fast
    model reads the first 120 or 300 characters and writes the step.
  - The summaries arrive 0.7–1.0 s after the request, but they are vague ("I need to select a
    student…").

| B: thinking → small model | Got a chance | Right when it did | Step ready (median) |
|---|---|---|---|
| Luna low → DeepSeek 4.1 Flash | 18/25 | 18/18 | 1.67 s |
| Luna low → Claude Haiku 5.5 | 13/25 | 13/13 | 1.65 s |
| Luna medium → DeepSeek 4.1 Flash | 18/25 | 16–18/18 | 2.01–2.39 s |
| Luna medium → Claude Haiku 5.5 | 17/25 | 17/17 | 1.80–2.35 s |

The two times in a cell are with 120 and with 300 characters of summary.

**Firing as early as possible** (40 or 80 characters of summary), with the small model's step
counted as ready to carry out at once:

| B: thinking → small model | Got a chance | Right when it did | Step ready (median) |
|---|---|---|---|
| Luna low → DeepSeek 4.1 Flash | 13/25 | 11–13/13 | 1.74–1.88 s |
| Luna low → Claude Haiku 5.5 | 17/25 | 16–17/17 | 1.75–1.81 s |

The step can't be ready before the first summary words arrive (0.9–1.0 s) plus the small
model's own answer time (~0.6 s). That is later than a fast model answering directly (~0.65 s).
On simple steps Luna often writes no summary at all, so B gets no chance there.

## Conclusion

For choosing the next step, a fast model without thinking was both the fastest and as
accurate as any other setup: Luna or Claude Haiku at about 0.65 s and 96%. Both kinds of
speculation came out slower than simply asking the fast model. Speculation can still save
time for a different job: preparing step N+1 while step N is being carried out on screen.
That needs real runs to measure and is not covered here.

Total cost of these runs: about $0.30.

## Run it yourself

```bash
python tests/results/scripts/next_step_bench.py main "~openai/gpt-luna-latest@off,anthropic/claude-haiku-5.5@low"
python tests/results/scripts/next_step_bench.py B "~openai/gpt-luna-latest@low" deepseek/deepseek-v4.1-flash
```
