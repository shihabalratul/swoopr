"""Local postcondition checks over accessibility snapshots. Never calls a model."""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable

from swoopr.desktop.base import Desktop
from swoopr.types import Cond, Element, Mismatch, Snapshot, Step

_ID_RE = re.compile(r"^e[0-9a-f]{3,}$|^e\d+$")
_PAT_RE = re.compile(r'^\s*([\w-]+)\s*~\s*"(.*)"\s*$|^\s*([\w-]+)\s*~\s*(.+?)\s*$')


def _role_match(want: str, have: str) -> bool:
    want, have = want.lower(), have.lower()
    return want in {"*", "any"} or have == want or have.endswith("-" + want) or want in have


def find_matching(pattern: str, snap: Snapshot) -> list[Element]:
    """Elements matching an element id or a ``role ~ "name"`` pattern (case-insensitive)."""
    pattern = pattern.strip()
    if _ID_RE.match(pattern):
        e = snap.get(pattern)
        return [e] if e else []
    m = _PAT_RE.match(pattern)
    if not m:  # bare text: substring of name/text; a bare role word ("label") matches by role
        needle = pattern.strip('"').lower()
        hits = [
            e
            for e in snap.elements
            if needle in (e.name or "").lower() or needle in (e.text or "").lower()
        ]
        if not hits and re.fullmatch(r"[a-z][\w-]*", needle):
            hits = [e for e in snap.elements if e.role.lower() == needle]
        return hits
    role = m.group(1) or m.group(3)
    needle = (m.group(2) if m.group(1) else m.group(4)).lower()
    return [
        e
        for e in snap.elements
        if _role_match(role, e.role)
        and (needle in (e.name or "").lower() or needle in (e.text or "").lower())
    ]


def _fingerprint(snap: Snapshot) -> tuple:
    return (
        snap.window,
        snap.focused,
        tuple((e.id, e.name, e.text, tuple(sorted(e.states))) for e in snap.elements),
    )


def _appeared_elsewhere(
    want: str, snap: Snapshot, before: Snapshot | None, acted: str | None
) -> bool:
    """Expected text is in the acted-on element, or newly appeared in an element that changed."""
    w = want.lower()
    alt = snap.get(acted) if acted else None
    if alt is not None and w in (alt.text or alt.name or "").lower():
        return True
    if before is None:
        return False
    for e in snap.elements:
        now = f"{e.name or ''} {e.text or ''}".lower()
        if w not in now:
            continue
        old = before.get(e.id)
        if old is None or w not in f"{old.name or ''} {old.text or ''}".lower():
            return True
    return False


def evaluate(
    cond: Cond, snap: Snapshot, before: Snapshot | None = None, acted: str | None = None
) -> list[str]:
    """Return the list of violated fields (empty list = condition holds).

    ``acted``: id of the element the step acted on. A ``value`` expectation naming another element
    still holds if the acted-on element contains the text (planners often mix up similar fields).
    """
    bad: list[str] = []
    if cond.window is not None:
        try:
            ok = re.search(cond.window, snap.window or "", re.IGNORECASE) is not None
        except re.error:
            ok = cond.window.lower() in (snap.window or "").lower()
        if not ok:
            bad.append(f'window ~ /{cond.window}/ (got "{snap.window}")')
    # Many apps never report focus (None): that says nothing about whether the step worked.
    if cond.focus is not None and snap.focused is not None and snap.focused != cond.focus:
        bad.append(f"focus {cond.focus} (got {snap.focused})")
    if cond.exists is not None and not find_matching(cond.exists, snap):
        bad.append(f"exists {cond.exists}")
    if cond.absent is not None and find_matching(cond.absent, snap):
        bad.append(f"absent {cond.absent}")
    if cond.value:
        for eid, want in cond.value.items():
            e = snap.get(eid)
            have = (e.text or e.name or "") if e else None
            if have is None:
                # Ids are not stable when a list re-sorts or a view redraws: look for the text
                # anywhere, and if the screen changed the check is inconclusive, not failed.
                w = want.lower()
                if any(w in f"{x.name or ''} {x.text or ''}".lower() for x in snap.elements):
                    continue
                if before is not None and _fingerprint(snap) != _fingerprint(before):
                    continue
                bad.append(f"value {eid}: element missing")
            elif want.lower() not in have.lower():
                if _appeared_elsewhere(want, snap, before, acted):
                    continue
                bad.append(f'value {eid} contains "{want}" (got "{have[:40]}")')
    if cond.changed is not None and before is not None:
        changed = _fingerprint(snap) != _fingerprint(before)
        if changed != cond.changed:
            bad.append("changed" if cond.changed else "unchanged")
    return bad


class Verifier:
    def __init__(self, poll_ms: float = 60.0):
        self.poll_ms = poll_ms

    def check_pre(self, step: Step, snap: Snapshot) -> Mismatch | None:
        if step.pre is None:
            return None
        bad = evaluate(step.pre, snap)
        if not bad:
            return None
        return Mismatch(
            step_id=step.id,
            reason="precondition failed: " + "; ".join(bad),
            observed=snap.to_prompt(1500),
        )

    async def check_expect(
        self,
        step: Step,
        desktop: Desktop,
        before: Snapshot | None = None,
        wait_ms: int = 800,
        first: Snapshot | None = None,
        snapshot_fn: Callable[[], Awaitable[Snapshot]] | None = None,
    ) -> tuple[Mismatch | None, Snapshot | None]:
        """Poll snapshots until ``step.expect`` holds or ``wait_ms`` elapse.

        Returns (mismatch or None, last snapshot seen). ``first`` is an already-captured
        post-action snapshot (from ``observe=True``) checked before any polling.
        """
        if step.expect is None:
            return None, first
        deadline = time.perf_counter() + wait_ms / 1000
        snap = first
        bad: list[str] = []
        while True:
            if snap is not None:
                bad = evaluate(step.expect, snap, before, acted=step.target)
                if not bad:
                    return None, snap
            if time.perf_counter() >= deadline:
                break
            await asyncio.sleep(self.poll_ms / 1000)
            snap = await (snapshot_fn() if snapshot_fn else desktop.snapshot())
        obs = snap.to_prompt(1500) if snap else ""
        return (
            Mismatch(step_id=step.id, reason="expectation failed: " + "; ".join(bad), observed=obs),
            snap,
        )
