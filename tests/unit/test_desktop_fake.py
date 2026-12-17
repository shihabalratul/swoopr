# ruff: noqa: E501
import pytest

from swoopr.desktop import get_desktop
from swoopr.desktop.base import Desktop
from swoopr.desktop.fake import FakeDesktop, make_snapshot
from swoopr.types import Snapshot


def test_make_snapshot_stable_and_distinct():
    a = make_snapshot([("button", "OK"), ("button", "OK"), ("entry", "Name", "bob")])
    b = make_snapshot([("button", "OK"), ("button", "OK"), ("entry", "Name", "bob")])
    assert [e.id for e in a.elements] == [e.id for e in b.elements]
    assert len({e.id for e in a.elements}) == 3
    assert a.elements[2].text == "bob"


async def test_fake_is_a_desktop_and_records():
    before = make_snapshot([("entry", "Search")])
    after = make_snapshot([("entry", "Search", "hi")])
    d = FakeDesktop([before, after])
    assert isinstance(d, Desktop)
    await d.start()
    assert (await d.snapshot()).elements[0].text is None
    eid = before.elements[0].id
    r = await d.type("hi", into=eid, observe=True)
    assert r.ok and r.snapshot is after
    assert (await d.snapshot()) is after  # advanced; last snapshot repeats
    assert d.actions[1:2] == [("type", "hi", {"into": eid})]
    await d.close()
    assert d.started and d.closed


async def test_fake_find_failures_and_cap():
    snap = make_snapshot([("button", "Send"), ("button", "Cancel"), ("link", "Send feedback")])
    d = FakeDesktop(snap, fail={"click"})
    assert [e.name for e in await d.find("send")] == ["Send", "Send feedback"]
    assert [e.name for e in await d.find("send", role="link")] == ["Send feedback"]
    r = await d.click(snap.elements[0].id)
    assert not r.ok and d.names() == ["find", "find", "click"]
    capped = await d.snapshot(max_nodes=1)
    assert capped.truncated and len(capped.elements) == 1


async def test_fake_callable_script():
    d = FakeDesktop(lambda: Snapshot(id="x", app="a", window="w"))
    assert (await d.snapshot()).id == "x"
    assert (await d.click((1, 2))).ok
    assert (await d.windows())[0]["focused"]
    assert (await d.doctor())["backend"] == "fake"


def test_get_desktop_kinds():
    assert isinstance(get_desktop("fake"), FakeDesktop)
    with pytest.raises(ValueError):
        get_desktop("nope")


async def test_fake_pixel_actions_and_screenshot_coords():
    from swoopr.types import Image

    d = FakeDesktop()
    await d.click((5, 6), relative=True)
    await d.drag((1, 2), (3, 4), relative=True)
    assert d.actions[0] == ("click", (5, 6), {"button": "left", "count": 1, "relative": True})
    assert d.actions[1] == ("drag", ((1, 2), (3, 4)), {"relative": True})
    d.screenshot_image = Image(b"x", 100, 50, coord_width=200, coord_height=100, window_relative=True)
    im = await d.screenshot()
    assert im.to_coords(10, 10) == (20, 20) and im.window_relative


def test_host_apps_are_visible_from_a_container(tmp_path):
    from swoopr.desktop.launch import host_apps, resolve_app

    (tmp_path / "app.zen_browser.zen.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=Zen Browser\nExec=/app/bin/zen %u\n"
        "[Desktop Action new-window]\nName=New Window\n")
    (tmp_path / "hidden.desktop").write_text("[Desktop Entry]\nType=Application\nName=X\n"
                                             "NoDisplay=true\n")
    apps = host_apps((str(tmp_path),))
    assert [a["id"] for a in apps] == ["app.zen_browser.zen.desktop"] and apps[0]["host"]
    assert resolve_app("Zen Browser", apps)["id"] == "app.zen_browser.zen.desktop"
    assert resolve_app("zen", apps) is not None


def test_open_x_only_launches_installed_apps(monkeypatch):
    import swoopr.agent as ag

    monkeypatch.setattr(ag, "_installed", lambda name: name.lower() == "files")
    assert ag.parse_direct("open files").do == "launch"
    assert ag.parse_direct("open GitHub here") is None
    assert ag.parse_direct("open github.com").do == "open"
