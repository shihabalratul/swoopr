"""Decision models: pick one option among a few, fast.

LogprobDecider: prefill + 1 token, softmax over just the legal labels (localdive-style).
ConstrainedDecider: no logprobs available -> single-label output, confidence=None.
"""

from __future__ import annotations

import re
import string
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

from swoopr.brain.llm import LLM, softmax_logprobs
from swoopr.brain.safety import UNTRUSTED_NOTE

NONE_LABEL = "0"
MAX_OPTIONS = 9

SYSTEM = (
    "You are the fast decision model of a computer-use agent. You are shown the user's goal, "
    "the current screen state and a lettered list of options. Reply with exactly ONE label "
    "(a single character) and nothing else. If no option fits, reply 0. " + UNTRUSTED_NOTE
)


@dataclass
class Option:
    label: str
    text: str
    payload: Any = None


@dataclass
class Choice:
    option: Option | None  # None = abstained / none fit
    probs: dict[str, float] = field(default_factory=dict)
    confidence: float | None = None  # None = decider cannot say (no logprobs)
    latency_ms: float = 0.0


class DecisionModel(Protocol):
    async def choose(
        self, state: str, question: str, options: list[Option], abstain: bool = True
    ) -> Choice: ...
    async def predicate(self, state: str, question: str) -> float | None: ...


def label_options(texts: list[str], payloads: list[Any] | None = None) -> list[Option]:
    letters = string.ascii_uppercase
    return [
        Option(letters[i], t, payloads[i] if payloads else None)
        for i, t in enumerate(texts[:MAX_OPTIONS])
    ]


def _prompt(state: str, question: str, options: list[Option], abstain: bool) -> list[dict]:
    lines = [f"{o.label}) {o.text}" for o in options]
    if abstain:
        lines.append(f"{NONE_LABEL}) none of the above")
    user = (
        f"QUESTION: {question}\n\n<screen untrusted>\n{state}\n</screen>\n\n"
        "OPTIONS:\n" + "\n".join(lines) + "\n\nReply with the label only."
    )
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]


class LogprobDecider:
    def __init__(self, llm: LLM):
        self.llm = llm

    async def choose(
        self, state: str, question: str, options: list[Option], abstain: bool = True
    ) -> Choice:
        t0 = time.perf_counter()
        labels = [o.label for o in options] + ([NONE_LABEL] if abstain else [])
        lps = await self.llm.first_token_logprobs(
            _prompt(state, question, options, abstain), labels, top_k=20, prefill="Answer:"
        )
        ms = (time.perf_counter() - t0) * 1000
        if not lps:
            return Choice(None, {}, None, ms)
        probs = softmax_logprobs(lps)
        best = max(probs, key=lambda k: probs[k])
        opt = next((o for o in options if o.label == best), None)
        return Choice(opt, probs, probs[best], ms)

    async def predicate(self, state: str, question: str) -> float | None:
        msgs = [
            {"role": "system", "content": SYSTEM.replace("exactly ONE label", "Y or N")},
            {
                "role": "user",
                "content": f"QUESTION: {question}\n\n<screen untrusted>\n{state}\n"
                "</screen>\n\nReply Y or N only.",
            },
        ]
        lps = await self.llm.first_token_logprobs(msgs, ["Y", "N"], prefill="Answer:")
        if not lps or ("Y" not in lps and "N" not in lps):
            return None
        return softmax_logprobs({k: lps.get(k, -50.0) for k in ("Y", "N")})["Y"]


class ConstrainedDecider:
    """No logprobs: ask for one label, temperature 0. Confidence is unknown (None)."""

    def __init__(self, llm: LLM):
        self.llm = llm

    async def choose(
        self, state: str, question: str, options: list[Option], abstain: bool = True
    ) -> Choice:
        t0 = time.perf_counter()
        text = await self.llm.complete(_prompt(state, question, options, abstain), max_tokens=3)
        ms = (time.perf_counter() - t0) * 1000
        valid = {o.label.upper(): o for o in options}
        m = re.search(r"[A-Za-z0-9]", text.strip())
        if not m:
            return Choice(None, {}, None, ms)
        ch = m.group().upper()
        return Choice(valid.get(ch), {ch: 1.0}, None, ms)

    async def predicate(self, state: str, question: str) -> float | None:
        return None  # unknown -> callers fail closed


class LazyDecider:
    """Probes the executor LLM on first use and delegates to the best decider."""

    def __init__(self, llm: LLM):
        self.llm = llm
        self._impl: DecisionModel | None = None

    async def _get(self) -> DecisionModel:
        if self._impl is None:
            self._impl = await pick_decider(self.llm)
        return self._impl

    async def choose(
        self, state: str, question: str, options: list[Option], abstain: bool = True
    ) -> Choice:
        return await (await self._get()).choose(state, question, options, abstain)

    async def predicate(self, state: str, question: str) -> float | None:
        return await (await self._get()).predicate(state, question)


async def pick_decider(llm: LLM) -> DecisionModel:
    caps = await llm.ensure_caps()
    return LogprobDecider(llm) if caps.logprobs else ConstrainedDecider(llm)
