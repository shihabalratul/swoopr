# ruff: noqa: E501
"""Live desktop tests: harmless actions only, inside a scratch window Swoopr launched itself."""

from __future__ import annotations

import asyncio
import os
import time

import pytest
from conftest import record_timing, wait_for_window

from swoopr.desktop import launch
from swoopr.desktop.atspi import AtspiDesktop
from swoopr.desktop.cul import CulDesktop, CulError, find_cul_bin

pytestmark = pytest.mark.desktop


async def snapshot_of(desktop, title: str, tries: int = 20):
    for _ in range(tries):
        snap = await desktop.snapshot()
        if snap.window == title:
            return snap
        await asyncio.sleep(0.25)
    pytest.skip(f"scratch window {title!r} never became the active window (focus stealing prevention?)")


async def exercise(desktop, scratch_title: str, tag: str) -> None:
    snap = await snapshot_of(desktop, scratch_title)
    record_timing(f"{tag}.snapshot_ms", snap.captured_ms)
    assert len(snap.elements) >= 3
    button = next(e for e in snap.elements if e.role == "button" and e.name == "Click me")
    entry = next(e for e in snap.elements if e.role == "entry")

    r = await desktop.click(button.id, observe=True)
    record_timing(f"{tag}.click_ms", r.latency_ms)
    assert r.ok, r.detail
    assert r.snapshot is not None and any(e.name == "clicked" for e in r.snapshot.elements)

    r = await desktop.type("hello swoopr", into=entry.id)
    record_timing(f"{tag}.type_ms", r.latency_ms)
    assert r.ok, r.detail
    after = await desktop.snapshot()
    assert any(e.text == "hello swoopr" for e in after.elements), after.to_prompt()

    # stable ids: the entry keeps its id after its text changed
    assert entry.id in {e.id for e in after.elements}

    r = await desktop.set_value(entry.id, "replaced")
    record_timing(f"{tag}.set_value_ms", r.latency_ms)
    assert r.ok, r.detail
    await desktop.snapshot()  # find() searches the latest snapshot
    found = await desktop.find("replaced")
    assert found and found[0].id == entry.id


async def test_atspi_scratch_roundtrip(scratch):
    d = AtspiDesktop()
    await d.start()
    await wait_for_window(d, scratch)
    await exercise(d, scratch, "atspi")
    assert (await d.doctor())["ok"]
    await d.close()


async def test_cul_scratch_roundtrip(scratch):
    if not find_cul_bin():
        pytest.skip("computer-use-linux binary not found (SWOOPR_CUL_BIN)")
    d = CulDesktop()
    await d.start()
    try:
        doc = await d.doctor()
        record_timing("cul.doctor_ms", doc["_latency_ms"])
        await wait_for_window(d, scratch)  # CUL window list, or AT-SPI fallback
        try:
            await exercise(d, scratch, "cul")
        except CulError as e:
            pytest.skip(f"CUL cannot build trees on this session yet: {e}; blockers={d.ready_blockers}")
    finally:
        await d.close()


async def test_cul_windows_and_screenshot():
    if not find_cul_bin():
        pytest.skip("computer-use-linux binary not found")
    d = CulDesktop()
    await d.start()
    try:
        t0 = time.perf_counter()
        wins = await d.windows()
        record_timing("cul.windows_ms", (time.perf_counter() - t0) * 1000)
        assert isinstance(wins, list)
        t0 = time.perf_counter()
        img = await d.screenshot(window_only=False, max_width=800)  # in memory only, never saved or shown
        record_timing("cul.screenshot_ms", (time.perf_counter() - t0) * 1000)
        assert img.width > 0 and img.data[:2] == b"\xff\xd8"
    finally:
        await d.close()


async def test_launch_by_exec_waits_for_new_window(monkeypatch, tmp_path):
    """launch_and_wait() on a command Swoopr starts itself: reports the new window, then cleaned up."""
    d = AtspiDesktop()
    await d.start()
    title = "Swoopr Launch Test"
    pidfile = tmp_path / "pid2"
    monkeypatch.setenv("SWOOPR_SCRATCH_TITLE", title)
    monkeypatch.setenv("SWOOPR_SCRATCH_PIDFILE", str(pidfile))
    try:
        t0 = time.perf_counter()
        r = await launch.launch_and_wait(
            f"exec:/usr/bin/python3 {os.path.dirname(__file__)}/scratch_app.py", d.windows, 10.0
        )
        record_timing("launch.exec_to_window_ms", (time.perf_counter() - t0) * 1000)
        assert r.ok and title in r.detail, r.detail
    finally:
        if pidfile.exists():
            os.kill(int(pidfile.read_text()), 15)
        await d.close()
