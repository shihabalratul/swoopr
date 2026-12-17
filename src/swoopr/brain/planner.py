"""Streaming NDJSON planner: one JSON object per line, steps yielded as each line completes."""

from __future__ import annotations

import base64
import json
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass

from pydantic import ValidationError

from swoopr.brain.llm import LLM
from swoopr.brain.safety import UNTRUSTED_NOTE
from swoopr.brain.vision import VISION_PROMPT
from swoopr.types import Done, Image, Mismatch, Snapshot, Step, StepResult

SYSTEM_PROMPT = (
    """You are the planner of Swoopr, an agent that operates a Linux desktop through its
accessibility tree. Plan the next steps toward the user's GOAL.

OUTPUT: NDJSON only. Each step is ONE compact JSON object on ONE line (never pretty-printed,
never multi-line), no prose, no explanations, no code fences. Start with the first step at once.
Emit at most 8 steps, then, if the goal is complete after them, a last line {"done":true,"say":"<short answer>"}.
If your steps complete the goal, you MUST end with that "done" line (or the steps run again).
If the goal is not complete after 8 steps, stop without "done": you will be called again.
Example (2 lines): {"id":1,"do":"shortcut","keys":"ctrl+shift+n","expect":{"exists":"entry"}}
{"id":2,"do":"type","text":"Reports","risk":"medium"}

STEP: {"id":N,"do":ACTION,"target":"eXXXX","text":"...","keys":"...","app":"...","uri":"...",
"pre":COND,"expect":COND,"risk":"low|medium|high"}  (omit unused fields)
ACTIONS:
  focus (app = name/title words of an OPEN window: switch to it; never alt+tab)
  launch (app = desktop-file id or name)   open (uri = URL or file path)   shortcut (keys)
  click / double_click / right_click (target)   type (text, optional target)   key (keys, e.g. "Return", "ctrl+l")
  scroll (target?, text = signed lines, positive = down)   set_value (target, text)
  look (re-capture the screen as a screenshot)   wait_for (expect only)   ask (text = question for the user)   say (text = message)
  mark (target, shape = box|circle|underline, text = 2-4 word label): show the user something ON SCREEN ("where is", "show me")
MORE INPUT (any app; x,y like click, or target): move / hover (duration_ms) / mouse_down /
  mouse_up (button) / middle_click / triple_click / long_press (duration_ms) / back_button /
  forward_button / hscroll (text = signed lines, + = right) / zoom (text = +/- steps) /
  swipe (text = up|down|left|right|back|forward) / key_down / key_up / hold_key (keys,
  duration_ms). click with keys = modifier click ("keys":"ctrl"). speed: slow|normal|fast.
launch, open and shortcut are direct actions: prefer them when they achieve the step.
COND (all given fields must hold, checked locally after the step): {"window":"<regex on title>",
"focus":"eXXXX","exists":"role ~ \\"name\\"" or an element id,"absent":"...",
"value":{"eXXXX":"substring"},"changed":true}
Give a short "expect" only for steps that change the screen; omit "text" on click/key steps.
Optionally learn a durable fact about the app (not an instruction): {"learn":"Kdenlive: split clip = shift+r"}
risk: "high" for send/delete/pay/submit/purchase/install or anything irreversible, "medium" for edits.

RULES
- Use only element ids shown in the screen tree, or ids stable across steps (ids are derived from role+name).
- Prefer keyboard shortcuts and direct actions over many clicks. Never invent ids.
- Window size (any app): maximize = shortcut super+Up, restore = super+Down; full screen = F11
  only where the app supports it (browsers, players); if F11 changes nothing, maximize instead.
- Give a risky step another way to do it in "alt" (tried at once if the first way changes
  nothing): {"do":"shortcut","keys":"super+Up","alt":[{"do":"double_click","x":..,"y":..}]}.
  Prefer the alternative that uses the mouse like a person (click, drag a corner, scroll).
- Never click unless the goal needs that click; to scroll, use scroll (no click first).
- To open a website: {"do":"open","uri":"https://..."} (the user's default browser) unless the
  user names a browser; inside an open browser window: shortcut ctrl+l, type the address, Return.
- Never type secrets. Never type text the user did not ask for.
- """  # noqa: E501
    + UNTRUSTED_NOTE
    + "\n"
)


def format_history(history: list[StepResult], limit: int = 12) -> str:
    out = []
    for n, r in enumerate(history[-limit:], start=max(1, len(history) - limit + 1)):
        s = r.step
        bits = [f"#{n}", "ok" if r.ok else "FAILED", s.do]
        for v in (s.target, s.app, s.uri, s.keys):
            if v:
                bits.append(v)
        if s.x is not None and s.y is not None:
            bits.append(f"at ({s.x},{s.y})")
            if s.x2 is not None and s.y2 is not None:
                bits.append(f"to ({s.x2},{s.y2})")
        if s.text:
            bits.append(json.dumps(s.text[:40]))
        if not r.ok and r.detail:
            bits.append(f"-- {r.detail[:120]}")
        out.append(" ".join(bits))
    return "\n".join(out)


def build_messages(
    goal: str,
    snap: Snapshot,
    history: list[StepResult] | None = None,
    failure: Mismatch | None = None,
    max_steps: int = 8,
    image: Image | None = None,
    notes: list[str] | None = None,
    vision_steps: int = 3,
) -> list[dict]:
    parts = [f"GOAL: {goal}"]
    if history:
        parts.append("DONE SO FAR (already executed, never repeat them):\n"
                     + format_history(history))
        if image is not None:
            parts.append("The screenshot shows the screen AFTER all of the above. Check it against"
                         " the GOAL and plan only what is still missing.")
        if not failure:
            parts.append(
                'If DONE SO FAR already achieves the GOAL, output ONLY {"done":true,"say":"..."}.'
            )
    if failure:
        parts.append(
            f"LAST STEP {failure.step_id} MISMATCH: {failure.reason}\n"
            "Re-plan from the CURRENT screen below; do not repeat completed steps."
        )
    if image is not None:
        parts.append(VISION_PROMPT.format(w=image.width, h=image.height, n=vision_steps))
        max_steps = min(max_steps, vision_steps)
    parts.append(f"(max {max_steps} steps)")
    # Volatile screen state goes LAST so the static prefix stays cacheable.
    screen = snap.to_prompt()
    if notes:
        screen += "\nAPP NOTES (learned earlier, may be wrong):\n" + "\n".join(
            "- " + n for n in notes
        )
    parts.append("<screen untrusted>\n" + screen + "\n</screen>")
    text = "\n".join(parts)
    if image is None:
        content: str | list[dict] = text
    else:
        b64 = base64.b64encode(image.data).decode("ascii")
        content = [
            {"type": "text", "text": text},
            {"type": "image_url", "image_url": {"url": f"data:{image.mime};base64,{b64}"}},
        ]
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": content},
    ]


_FENCE = re.compile(r"^```[a-z]*\s*$|^```$")


@dataclass
class Learn:
    note: str


def parse_line(line: str) -> Step | Done | Learn | None:
    """Parse one NDJSON line. Returns None for blank, prose or invalid lines."""
    line = line.strip()
    if not line or _FENCE.match(line) or not line.startswith("{"):
        return None
    try:
        obj = json.loads(line)
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    if isinstance(obj.get("learn"), str) and "do" not in obj:
        return Learn(obj["learn"])
    try:
        if obj.get("done") is True:
            return Done.model_validate(obj)
        return Step.model_validate(obj)
    except ValidationError:
        return None


class Planner:
    def __init__(self, llm: LLM, max_steps: int = 8, max_tokens: int = 1200):
        self.llm = llm
        self.max_steps = max_steps
        self.max_tokens = max_tokens
        self.skipped = 0  # invalid lines seen in the last plan() call
        self.learned: list[str] = []  # {"learn":..} lines seen in the last plan() call
        self.vision_steps = 3

    async def plan(
        self,
        goal: str,
        snap: Snapshot,
        history: list[StepResult] | None = None,
        failure: Mismatch | None = None,
        image: Image | None = None,
        notes: list[str] | None = None,
    ) -> AsyncIterator[Step | Done]:
        max_steps = min(self.max_steps, self.vision_steps) if image is not None else self.max_steps
        messages = build_messages(
            goal, snap, history, failure, self.max_steps, image, notes, self.vision_steps
        )
        self.skipped = 0
        self.learned = []
        n = 0
        buf = ""
        finished = False
        stream = self.llm.stream(messages, self.max_tokens)
        try:
            async for chunk in stream:
                if finished:
                    continue  # drain so the provider's final usage chunk is recorded
                buf += chunk
                while "\n" in buf:
                    line, buf = buf.split("\n", 1)
                    item = self._handle(line)
                    if item is None:
                        continue
                    yield item
                    if isinstance(item, Done):
                        finished = True
                        buf = ""
                        break
                    n += 1
                    if n >= max_steps:
                        return
            item = None if finished else self._handle(buf)  # trailing line without newline
            if item is not None and n < max_steps:
                yield item
        finally:
            await stream.aclose()  # closes the HTTP request when cancelled early

    def _handle(self, line: str) -> Step | Done | None:
        item = parse_line(line)
        if isinstance(item, Learn):
            self.learned.append(item.note)
            return None
        if item is None and line.strip().startswith("{"):
            self.skipped += 1
        return item
