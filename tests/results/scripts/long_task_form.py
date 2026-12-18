"""Long-task test on a SIMULATED desktop (nothing touches the real screen): a 2-page,
15-field event registration form with dropdowns, radio buttons and checkboxes, drawn as real
screenshots, driven by Swoopr's real agent and planner model (needs OPENROUTER_API_KEY).
Usage, from the repo root (needs Pillow: pip install pillow; PYTHONPATH=src):
    python tests/results/scripts/long_task_form.py RUNS   # OUT=file.json saves the rows"""

import asyncio
import io
import json
import os
import sys
import time

os.environ["SWOOPR_OVERLAY"] = "0"
from PIL import Image as PImage
from PIL import ImageDraw, ImageFont

from swoopr.config import load_env

load_env()
from swoopr.agent import from_env
from swoopr.desktop.fake import FakeDesktop, make_snapshot
from swoopr.types import ActionResult, Image, Rect

TITLE = "Linux Workshop 2027 – Registration – Zen Browser"
GOAL = (
    "Register me for the Linux Workshop 2027 on this page. My details: Sam Rossi, "
    "sam.rossi@example.com, phone +39 333 1234567, organization Polito, country Italy. "
    "Student ticket, day 2 workshop, vegetarian meals, T-shirt size M, arriving on 3 March, "
    "no accessibility needs, no newsletter. Accept the terms and submit."
)
EXPECT = {
    "first": "Sam",
    "last": "Rossi",
    "email": "sam.rossi@example.com",
    "phone": "+39 333 1234567",
    "org": "Polito",
    "country": "Italy",
    "ticket": "Student",
    "day": "Day 2",
    "diet": "vegetarian",
    "shirt": "M",
    "arrival": "3 March",
    "access": "",
    "newsletter": False,
    "terms": True,
}
PAGE1 = [
    ("first", "entry", "First name *"),
    ("last", "entry", "Last name *"),
    ("email", "entry", "Email *"),
    ("phone", "entry", "Phone"),
    ("org", "entry", "Organization"),
    ("country", "combo-box", "Country *"),
]
PAGE2 = [
    ("ticket", "combo-box", "Ticket type *"),
    ("day", "radio", "Workshop day *"),
    ("diet", "entry", "Dietary requirements"),
    ("shirt", "combo-box", "T-shirt size"),
    ("arrival", "entry", "Arrival date"),
    ("access", "entry", "Accessibility needs"),
    ("newsletter", "check-box", "Send me the newsletter"),
    ("terms", "check-box", "I accept the terms and conditions *"),
]
OPTIONS = {
    "country": ["France", "Germany", "Italy", "Spain"],
    "ticket": ["Regular", "Student", "Speaker"],
    "shirt": ["S", "M", "L", "XL"],
}


def norm(v):
    v = " ".join(str(v).lower().replace("+", "").split())
    return "" if v in ("none", "no", "n/a", "-") else v  # "no accessibility needs" may be typed


class SimForm(FakeDesktop):
    BOUNDS_ARE_SCREEN = True  # the drawn screenshot starts at (0, 0): element bounds = pixels

    def __init__(self):
        super().__init__(
            self.build, windows=[{"window_id": 1, "title": TITLE, "app_id": "zen", "focused": True}]
        )
        self.v = {k: "" for k in EXPECT} | {"newsletter": False, "terms": False}
        self.page, self.popup, self.focus, self.error, self.submitted, self.steps = (
            1,
            None,
            None,
            "",
            False,
            0,
        )

    def build(self):
        items = [{"id": "h1", "role": "heading", "name": "Linux Workshop 2027 – Registration"}]
        popup = []
        if self.submitted:
            items.append(
                {
                    "id": "ok",
                    "role": "heading",
                    "name": "Registration complete. Your reference is LW-2027-0412.",
                }
            )
            return self._layout(items, [])
        items.append({"id": "pg", "role": "label", "name": f"Step {self.page} of 2"})
        fields = PAGE1 if self.page == 1 else PAGE2
        for key, role, name in fields:
            if role == "radio":
                for opt in ("Day 1", "Day 2"):
                    items.append(
                        {
                            "id": f"{key}:{opt}",
                            "role": "radio-button",
                            "name": f"{name}: {opt}",
                            "states": {"checked"} if self.v[key] == opt else set(),
                        }
                    )
                continue
            st = set()
            if role == "check-box" and self.v[key]:
                st.add("checked")
            if self.focus == key:
                st.add("focused")
            text = (
                None
                if role == "check-box"
                else (self.v[key] or ("Choose…" if role == "combo-box" else ""))
            )
            items.append({"id": key, "role": role, "name": name, "text": text, "states": st})
            if self.popup == key:  # floats over the fields below, like a real dropdown
                popup = [{"id": f"{key}={o}", "role": "menu-item", "name": o} for o in OPTIONS[key]]
                items.append({"id": "__popup_anchor__", "role": "__anchor__", "name": key})
        if self.error:
            items.append({"id": "err", "role": "alert", "name": self.error})
        if self.page == 1:
            items.append({"id": "next", "role": "push-button", "name": "Next"})
        else:
            items += [
                {"id": "back", "role": "push-button", "name": "Back"},
                {"id": "submit", "role": "push-button", "name": "Submit registration"},
            ]
        return self._layout(items, popup)

    def _layout(self, items, popup=()):
        y = 20
        row = None
        anchor_y = None
        out = []
        for it in items:
            r = it["role"]
            if r == "__anchor__":
                anchor_y = y - 44 + 34
                continue
            out.append(it)
            if r == "radio-button" and row is not None and it["id"].endswith("Day 2"):
                it["bounds"] = Rect(460, row, 120, 30)
                continue
            if r == "radio-button":
                row = y
                it["bounds"] = Rect(300, y, 140, 30)
            elif r in ("push-button",):
                it["bounds"] = Rect(
                    40 if it["id"] in ("back", "next") else 200,
                    y,
                    150 if it["id"] != "submit" else 240,
                    34,
                )
                if it["id"] == "back":
                    y -= 44  # submit on the same row
            elif r == "menu-item":
                it["bounds"] = Rect(300, y, 400, 28)
            else:
                it["bounds"] = Rect(40, y, 660, 30)
            y += 44
        for i, it in enumerate(popup):  # drawn last, on top
            it["bounds"] = Rect(300, anchor_y + i * 30, 400, 28)
            out.append(it)
        return make_snapshot(
            out, app="zen", window=TITLE, focused=self.focus if not self.submitted else None
        )

    def _ids(self):
        return {e.id for e in self.build().elements}

    def _act(self, name, target, ok=True, detail=""):
        self.steps += 1
        self.actions.append((name, target, {}))
        return ActionResult(ok, detail, route="sim", latency_ms=1)

    async def click(self, target, **kw):
        if isinstance(target, tuple):
            target = self._at(*target) or target
        if not isinstance(target, str) or target not in self._ids():
            return self._act("click", target, False, f"no element {target!r} on screen")
        if "=" in target:  # menu item
            key, opt = target.split("=", 1)
            self.v[key] = opt
            self.popup = None
        elif ":" in target:
            key, opt = target.split(":", 1)
            self.v[key] = opt
        elif target in OPTIONS:  # a real <select>: takes focus, opens its list
            self.popup = None if self.popup == target else target
            self.focus = target
        elif target in ("newsletter", "terms"):
            self.v[target] = not self.v[target]
        elif target == "next":
            miss = [n for k, r, n in PAGE1 if n.endswith("*") and not self.v[k]]
            if miss:
                self.error = "Please fill: " + ", ".join(m.rstrip(" *") for m in miss)
            else:
                self.page, self.error, self.focus = 2, "", None
        elif target == "back":
            self.page, self.error, self.focus = 1, "", None
        elif target == "submit":
            miss = [n for k, r, n in PAGE2 if n.endswith("*") and not self.v[k]]
            if miss:
                self.error = "Please fill: " + ", ".join(m.rstrip(" *") for m in miss)
            else:
                self.submitted = True
        else:
            self.focus = target
        return self._act("click", target)

    async def screenshot(self, *, window_only=True, max_width=1280):
        snap = self.build()
        img = PImage.new("RGB", (760, 820), "white")
        dr = ImageDraw.Draw(img)
        f = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 15)
        fb = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 18)
        for e in snap.elements:
            b = e.bounds
            x, y, w, h = b.x, b.y, b.w, b.h
            if e.role == "heading":
                dr.text((x, y + 4), e.name, font=fb, fill="black")
            elif e.role in ("label",):
                dr.text((x, y + 6), e.name, font=f, fill="#555")
            elif e.role == "alert":
                dr.rectangle([x, y, x + w, y + h], fill="#fde2e2")
                dr.text((x + 8, y + 6), e.name, font=f, fill="#b00")
            elif e.role in ("entry", "combo-box"):
                dr.text((x, y + 6), e.name, font=f, fill="black")
                bx = 300
                edge = "#1a73e8" if "focused" in e.states else "#999"
                dr.rectangle(
                    [bx, y, x + w, y + h], outline=edge, width=2 if "focused" in e.states else 1
                )
                dr.text(
                    (bx + 8, y + 6),
                    (e.text or "") + ("  ▾" if e.role == "combo-box" else ""),
                    font=f,
                    fill="#888" if e.text == "Choose…" else "black",
                )
            elif e.role == "menu-item":
                dr.rectangle([x, y, x + w, y + h], fill="#eef3fd", outline="#99b")
                dr.text((x + 8, y + 5), e.name, font=f, fill="black")
            elif e.role == "check-box":
                dr.rectangle([x, y + 6, x + 18, y + 24], outline="black", width=2)
                if "checked" in e.states:
                    dr.text((x + 3, y + 4), "✓", font=fb, fill="black")
                dr.text((x + 30, y + 6), e.name, font=f, fill="black")
            elif e.role == "radio-button":
                if e.id.endswith("Day 1"):
                    dr.text((40, y + 6), "Workshop day *", font=f, fill="black")
                dr.ellipse([x, y + 6, x + 18, y + 24], outline="black", width=2)
                if "checked" in e.states:
                    dr.ellipse([x + 5, y + 11, x + 13, y + 19], fill="black")
                dr.text((x + 26, y + 6), e.name.split(": ")[-1], font=f, fill="black")
            elif e.role == "push-button":
                dr.rectangle([x, y, x + w, y + h], fill="#1a73e8")
                dr.text((x + 12, y + 8), e.name, font=f, fill="white")
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=85)
        thumb = img.resize((64, 36)).tobytes()
        self.actions.append(("screenshot", window_only, {}))
        return Image(
            buf.getvalue(), 760, 820, coord_width=760, coord_height=820, origin=(0, 0), thumb=thumb
        )

    def _at(self, x, y):
        hit = [
            e
            for e in self.build().elements
            if e.bounds
            and e.bounds.x <= x <= e.bounds.x + e.bounds.w
            and e.bounds.y <= y <= e.bounds.y + e.bounds.h
        ]
        return hit[-1].id if hit else None

    async def type(self, text, *, into=None, observe=False):
        key = into or self.focus
        if key in OPTIONS:  # typing on a focused <select> picks the matching option
            hit = next(
                (o for o in OPTIONS[key] if o.lower().startswith(text.strip().lower()[:3])), None
            )
            if hit:
                self.v[key], self.popup, self.focus = hit, None, key
                return self._act("type", key)
        if (
            key not in self._ids()
            or key in OPTIONS
            or key in ("newsletter", "terms")
            or ":" in str(key)
        ):
            return self._act("type", key, False, "no text field has focus")
        replace = into or getattr(self, "selall", False) or not self.v[key]
        self.focus, self.selall = key, False
        self.v[key] = text if replace else self.v[key] + text
        return self._act("type", key)

    async def set_value(self, target, value, *, observe=False):
        if target in OPTIONS and value in OPTIONS[target]:
            self.v[target] = value
            return self._act("set_value", target)
        if target in self._ids() and target not in ("newsletter", "terms"):
            self.v[target] = value
            return self._act("set_value", target)
        return self._act("set_value", target, False, "cannot set that")

    async def key(self, combo, *, observe=False):
        c = combo.lower()
        if c in ("return", "enter") and self.focus in ("next", "submit"):
            return await self.click(self.focus)
        if c in ("return", "enter", "escape") and self.popup:
            self.popup = None
        if c == "tab":
            order = [k for k, r, n in (PAGE1 if self.page == 1 else PAGE2) if r != "radio"]
            if self.focus in order:
                self.focus = order[(order.index(self.focus) + 1) % len(order)]
        if c in ("ctrl+a",):
            self.selall = True
        return self._act("key", combo)


async def one(i):
    d = SimForm()
    agent = from_env(d)
    import tempfile
    from pathlib import Path

    from swoopr.brain.replay import ReplayCache

    agent.replay = ReplayCache(Path(tempfile.mkdtemp()) / "r.json")  # never the user's own
    agent.see_first = os.environ.get("SEE_FIRST", "1") != "0"

    async def yes(question):  # the user said "submit": confirming it is part of the request
        return True

    agent.executor.confirm = yes
    t = time.perf_counter()
    res = await agent.run(GOAL)
    el = time.perf_counter() - t
    right = sum(
        1
        for k, v in EXPECT.items()
        if (norm(d.v[k]) == norm(v) if isinstance(v, str) else d.v[k] == v)
    )
    return dict(
        run=i,
        submitted=d.submitted,
        fields=right,
        ok=d.submitted and right == len(EXPECT),
        said=(res.say or res.error or "")[:100],
        actions=d.steps,
        calls=res.usage.get("calls"),
        seconds=round(el, 1),
        cost=res.usage.get("cost_usd"),
        replans=res.replans,
        wrong={
            k: d.v[k]
            for k, v in EXPECT.items()
            if not (norm(d.v[k]) == norm(v) if isinstance(v, str) else d.v[k] == v)
        },
    )


async def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 3
    rows = []
    for i in range(n):
        r = await one(i)
        rows.append(r)
        print(json.dumps(r), flush=True)
    ok = sum(r["ok"] for r in rows)
    print(
        f"\n{ok}/{n} fully right; median {sorted(r['seconds'] for r in rows)[n // 2]} s, "
        f"{sorted(r['actions'] for r in rows)[n // 2]} actions, cost ${sum(r['cost'] or 0 for r in rows):.4f}"
    )
    out = os.environ.get("OUT")
    if out:
        json.dump(rows, open(out, "w"), indent=1)


asyncio.run(main())
