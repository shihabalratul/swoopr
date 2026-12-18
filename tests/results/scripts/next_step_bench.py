"""Next-step planning test (run from the repo root, OPENROUTER_API_KEY in .env).
Usage: next_step_bench.py EXPERIMENT ...   (results -> tests/results/out/*.json)
  main  MODEL[@effort],...   each model plans the first step (effort: off|low|medium)
  B     MAIN@effort SMALL    small model reads MAIN's streamed thinking summary"""

import asyncio
import json
import os
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, "src")
sys.path.insert(0, str(Path(__file__).parent))
from swoopr.config import load_env

load_env()
import next_step_cases as CS

from swoopr.brain.planner import Done, build_messages, parse_line
from swoopr.types import Element, Snapshot, Step, StepResult

KEY = os.environ.get("OPENROUTER_API_KEY") or os.environ.get("SWOOPR_API_KEY")
URL = "https://openrouter.ai/api/v1/chat/completions"
OUT = Path("tests/results/out")
OUT.mkdir(exist_ok=True)
APPS = (
    "INSTALLED APPS: Zen Browser (web browser), Files, Settings, Thunderbird (email), Spotify, Terminal, "
    "Calculator, Text Editor, LibreOffice Writer, Claude (AI assistant)"
)
OTHERS = ["Claude", "Zen Browser – GitHub", "Files – Home", "Terminal"]
CHECKPOINTS = tuple(int(x) for x in os.environ.get("CHECKPOINTS", "120,300").split(","))


def messages(c):
    els = [Element(i, r, n, t, depth=2) for i, r, n, t in c["els"]]
    snap = Snapshot(id="t", app=c["app"], window=c["win"], elements=els)
    hist = []
    for n, (do, tgt, val) in enumerate(c["done"], 1):
        kw = {"keys": val} if do in ("shortcut", "key") else ({"text": val} if val else {})
        hist.append(StepResult(step=Step(id=n, do=do, target=tgt, **kw), ok=True))
    wins = [f"{c['win']} (in front)"] + [w for w in OTHERS if w != c["win"] and w != c["app"]]
    return build_messages(
        c["goal"], snap, hist or None, stable=[APPS, "OPEN WINDOWS: " + ", ".join(wins)]
    )


def grade(item, accept):
    if item is None:
        return False
    if isinstance(item, Done):
        d = {"do": "done", "text": item.say or ""}
    else:
        d = {
            "do": item.do,
            "target": item.target,
            "text": item.text or "",
            "keys": item.keys or "",
            "app": item.app or "",
            "uri": item.uri or "",
        }
    for a in accept:
        if d["do"] not in a["do"]:
            continue
        if "target" in a and d.get("target") != a["target"]:
            continue
        if any(k.endswith("~") and a[k].lower() not in (d.get(k[:-1]) or "").lower() for k in a):
            continue
        return True
    return False


def short(item):
    if item is None:
        return None
    if isinstance(item, Done):
        return f"done: {item.say[:40] if item.say else ''}"
    return " ".join(
        str(x)
        for x in (item.do, item.target, item.app, item.uri, item.keys, (item.text or "")[:30])
        if x
    )


async def stream(client, model, msgs, effort, on_reason=None, max_tokens=1500):
    """-> dict(first step item, t_step, t_reason, reasoning text, cost). Stops after the first step."""
    body = {
        "model": model,
        "messages": msgs,
        "stream": True,
        "max_tokens": max_tokens,
        "usage": {"include": True},
    }
    if effort == "off":
        body["reasoning"] = {"enabled": False}
    elif effort:
        body["reasoning"] = {"effort": effort, "summary": "auto"}
    t0 = time.perf_counter()
    buf = ""
    reason = ""
    res = {"item": None, "t_step": None, "t_reason": None, "cost": 0.0}
    for attempt in range(2):
        try:
            async with client.stream(
                "POST", URL, headers={"Authorization": f"Bearer {KEY}"}, json=body
            ) as r:
                if r.status_code == 400 and "reasoning" in body and attempt == 0:
                    body.pop("reasoning")
                    continue
                if r.status_code != 200:
                    res["error"] = f"{r.status_code} {(await r.aread())[:150]!r}"
                    return res
                async for line in r.aiter_lines():
                    if not line.startswith("data: ") or line.strip() == "data: [DONE]":
                        continue
                    d = json.loads(line[6:])
                    if d.get("usage"):
                        res["cost"] = float(d["usage"].get("cost") or 0)
                    for ch in d.get("choices") or []:
                        delta = ch.get("delta") or {}
                        if delta.get("reasoning"):
                            reason += delta["reasoning"]
                            if res["t_reason"] is None:
                                res["t_reason"] = time.perf_counter() - t0
                            if on_reason:
                                on_reason(reason, time.perf_counter() - t0)
                        if delta.get("content"):
                            buf += delta["content"]
                            while "\n" in buf and res["item"] is None:
                                ln, buf = buf.split("\n", 1)
                                it = parse_line(ln)
                                if it is not None and not hasattr(it, "note"):
                                    res["item"], res["t_step"] = it, time.perf_counter() - t0
                    if res["item"] is not None and res["cost"]:
                        break
                if res["item"] is None and buf.strip():
                    it = parse_line(buf)
                    if it is None and "{" not in buf:  # plain prose: an answer to the user
                        it = Done(done=True, say=buf.strip()[:300])
                    if it is not None and not hasattr(it, "note"):
                        res["item"], res["t_step"] = it, time.perf_counter() - t0
            break
        except Exception as e:  # noqa: BLE001
            res["error"] = repr(e)[:150]
            break
    res["reason"] = reason
    res["total"] = time.perf_counter() - t0
    return res


async def main_exp(models):
    sem = asyncio.Semaphore(4)
    async with httpx.AsyncClient(timeout=90) as client:
        for spec in models:
            model, _, effort = spec.partition("@")
            effort = effort or "off"

            async def one(c):
                async with sem:
                    r = await stream(client, model, messages(c), effort)
                return dict(
                    case=c["name"],
                    ok=grade(r["item"], c["accept"]),
                    step=short(r["item"]),
                    t=r["t_step"],
                    cost=r["cost"],
                    err=r.get("error"),
                )

            rows = await asyncio.gather(*(one(c) for c in CS.C))
            json.dump(
                rows,
                open(OUT / f"main_{spec.replace('/', '_').replace('~', '')}.json", "w"),
                indent=1,
            )
            report(spec, rows)


async def b_exp(main_spec, small):
    model, _, effort = main_spec.partition("@")
    sem = asyncio.Semaphore(3)
    async with httpx.AsyncClient(timeout=90) as client:

        async def one(c):
            async with sem:
                msgs = messages(c)
                fired = {}
                tasks = []

                def on_reason(text, t):
                    for cp in CHECKPOINTS:
                        if len(text) >= cp and cp not in fired:
                            fired[cp] = t
                            m2 = [
                                msgs[0],
                                {
                                    "role": "user",
                                    "content": msgs[1]["content"]
                                    + "\n\nTHE PLANNER'S THINKING SO FAR (follow it):\n"
                                    + text
                                    + "\n\nOutput ONLY the first step, as one JSON line.",
                                },
                            ]

                            async def fire(cp=cp, t=t, m2=m2):
                                r = await stream(client, small, m2, "off", max_tokens=200)
                                return cp, t, r

                            tasks.append(asyncio.ensure_future(fire()))

                r = await stream(client, model, msgs, effort, on_reason=on_reason)
                sm = await asyncio.gather(*tasks)
            row = dict(
                case=c["name"],
                main_ok=grade(r["item"], c["accept"]),
                main_step=short(r["item"]),
                main_t=r["t_step"],
                t_reason=r["t_reason"],
                cost=r["cost"] + sum(x[2]["cost"] for x in sm),
            )
            for cp, t, s in sm:
                row[f"b{cp}_ok"] = grade(s["item"], c["accept"])
                row[f"b{cp}_step"] = short(s["item"])
                row[f"b{cp}_t"] = t + (s["t_step"] or s["total"])
            return row

        rows = await asyncio.gather(*(one(c) for c in CS.C))
    json.dump(
        rows,
        open(
            OUT
            / f"B_{main_spec.replace('/', '_').replace('~', '')}_{small.replace('/', '_')}.json",
            "w",
        ),
        indent=1,
    )
    n = len(rows)
    def med(xs):
        return sorted(xs)[len(xs) // 2] if xs else float("nan")
    print(f"\nB: {main_spec} thinking -> {small}")
    print(
        f"  main alone: {sum(r['main_ok'] for r in rows)}/{n} right, first step median {med([r['main_t'] for r in rows if r['main_t']]):.2f}s, "
        f"summary starts median {med([r['t_reason'] for r in rows if r['t_reason']]):.2f}s"
    )
    for cp in CHECKPOINTS:
        got = [r for r in rows if f"b{cp}_ok" in r]
        print(
            f"  small model at {cp} chars of summary: fired in {len(got)}/{n}, {sum(r[f'b{cp}_ok'] for r in got)} right, "
            f"step ready median {med([r[f'b{cp}_t'] for r in got]):.2f}s"
        )
    print(f"  cost ${sum(r['cost'] for r in rows):.4f}")


def report(spec, rows):
    n = len(rows)
    ts = sorted(r["t"] for r in rows if r["t"])
    bad = [
        f"{r['case']}: {r['step']}{' ERR ' + r['err'] if r['err'] else ''}"
        for r in rows
        if not r["ok"]
    ]
    print(
        f"{spec:42} {sum(r['ok'] for r in rows):2}/{n} right  median {ts[len(ts) // 2] if ts else float('nan'):.2f}s  "
        f"p90 {ts[int(len(ts) * 0.9)] if ts else float('nan'):.2f}s  ${sum(r['cost'] for r in rows):.4f}",
        flush=True,
    )
    for b in bad:
        print("     x", b[:150])


if __name__ == "__main__":
    if sys.argv[1] == "main":
        asyncio.run(main_exp(sys.argv[2].split(",")))
    else:
        asyncio.run(b_exp(sys.argv[2], sys.argv[3]))
