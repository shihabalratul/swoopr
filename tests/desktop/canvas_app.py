"""Test app that exposes NO accessibility tree (like a custom-drawn editor/player or a game).

Ordinary GTK widgets ("+" button, counter, volume slider) launched with the AT-SPI bridge turned
off (NO_AT_BRIDGE=1, GTK_A11Y=none), so assistive tech sees nothing and Swoopr must use vision.
State is written to SWOOPR_CANVAS_STATE (JSON) so tests can verify what really happened.
Run with the *system* python (needs PyGObject + Gtk 3):  /usr/bin/python3 canvas_app.py
"""

import json
import os

os.environ["NO_AT_BRIDGE"] = "1"
os.environ["GTK_A11Y"] = "none"

import gi  # noqa: E402

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk  # noqa: E402

STATE = {"count": 0, "volume": 0}
PATH = os.environ.get("SWOOPR_CANVAS_STATE")

CSS = b"""
window { background: #1e2129; }
label { color: #e8e8ee; font-size: 34px; }
button { font-size: 44px; min-width: 120px; min-height: 120px; }
scale { min-width: 700px; }
"""


def save() -> None:
    if PATH:
        with open(PATH, "w") as f:
            json.dump(STATE, f)


def main() -> None:
    prov = Gtk.CssProvider()
    prov.load_from_data(CSS)
    from gi.repository import Gdk

    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )
    win = Gtk.Window(title=os.environ.get("SWOOPR_SCRATCH_TITLE", "Swoopr Canvas"))
    win.set_default_size(900, 600)
    grid = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=60, margin=80)
    row = Gtk.Box(spacing=40)
    count = Gtk.Label(label="Count: 0")
    plus = Gtk.Button(label="+")

    def on_plus(*_):
        STATE["count"] += 1
        count.set_text(f"Count: {STATE['count']}")
        save()

    plus.connect("clicked", on_plus)
    row.pack_start(plus, False, False, 0)
    row.pack_start(count, False, False, 0)
    vol = Gtk.Label(label="Volume")
    scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
    scale.set_draw_value(True)

    def on_scale(s):
        STATE["volume"] = round(s.get_value())
        save()

    scale.connect("value-changed", on_scale)
    grid.pack_start(row, False, False, 0)
    grid.pack_start(vol, False, False, 0)
    grid.pack_start(scale, False, False, 0)
    win.add(grid)
    win.connect("destroy", Gtk.main_quit)
    win.show_all()
    if os.environ.get("SWOOPR_CANVAS_FULLSCREEN", "1") == "1":
        win.fullscreen()
    save()
    Gtk.main()


if __name__ == "__main__":
    main()
