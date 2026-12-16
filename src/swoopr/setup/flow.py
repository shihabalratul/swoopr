"""High-level flows shared by the installer and the settings screen (CLI today, GUI later)."""

from __future__ import annotations

from swoopr import settings
from swoopr.setup.core import UI, Ctx, Result, apply, plan, registry


def default_choices(ctx: Ctx | None = None) -> dict[str, str]:
    """What the installer pre-selects: on for default_on caps, otherwise ask later."""
    return {cid: ("allowed" if c.default_on else "ask_later") for cid, c in registry().items()}


def run_setup(choices: dict[str, str], ctx: Ctx | None = None, ui: UI | None = None) -> dict:
    """Apply ``choices`` ({cap_id: allowed|declined|ask_later}); one password prompt at most.

    Records the outcome in settings. Failed or dismissed steps are stored as ``ask_later``.
    """
    ctx = ctx or Ctx()
    reg = registry()
    for cid, st in choices.items():
        if cid not in reg:
            raise ValueError(f"unknown capability: {cid}")
        if st not in settings.PERMISSION_STATES:
            raise ValueError(f"bad permission state for {cid}: {st}")
    wanted = [c for c, s in choices.items() if s == "allowed"]
    results: dict[str, Result] = {}
    todo = []
    for cid in wanted:
        if reg[cid].check(ctx).state == "enabled" and not reg[cid].needs_logout:
            results[cid] = Result(True, "enabled", "Already on.")
        else:
            todo.append(cid)
    results.update(apply(plan(todo, ctx, "enable"), ctx, ui))
    final = {}
    for cid, st in choices.items():
        if st == "allowed":
            res = results[cid]
            final[cid] = "allowed" if res.ok else "ask_later"
        else:
            final[cid] = st
    data = settings.load()
    data["permissions"].update(final)
    settings.save(data)
    return {
        "results": {k: v.to_dict() for k, v in results.items()},
        "permissions": final,
        "needs_logout": any(r.needs_logout for r in results.values()),
    }


def set_permission(cap_id: str, on: bool, ctx: Ctx | None = None, ui: UI | None = None) -> Result:
    """Settings-screen toggle: enable or disable one capability and record it."""
    ctx = ctx or Ctx()
    cap = registry().get(cap_id)
    if cap is None:
        raise ValueError(f"unknown capability: {cap_id}")
    res = cap.enable(ctx, ui) if on else cap.disable(ctx, ui)
    if on:
        settings.set_permission(cap_id, "allowed" if res.ok else "ask_later")
    else:
        settings.set_permission(cap_id, "declined")
    return res
