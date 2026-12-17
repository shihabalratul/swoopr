"""Tiny GTK3 scratch window used by live desktop tests (never saves anything).

Run with the *system* python (needs PyGObject + Gtk 3):  /usr/bin/python3 scratch_app.py
"""
import os

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk  # noqa: E402


def main() -> None:
    pidfile = os.environ.get("SWOOPR_SCRATCH_PIDFILE")
    if pidfile:
        with open(pidfile, "w") as f:
            f.write(str(os.getpid()))
    win = Gtk.Window(title=os.environ.get("SWOOPR_SCRATCH_TITLE", "Swoopr Scratch"))
    win.set_default_size(420, 300)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    win.add(box)
    entry = Gtk.Entry()
    entry.set_placeholder_text("scratch entry")
    box.pack_start(entry, False, False, 0)
    label = Gtk.Label(label="idle")
    btn = Gtk.Button(label="Click me")
    btn.connect("clicked", lambda *_: label.set_text("clicked"))
    box.pack_start(btn, False, False, 0)
    box.pack_start(label, False, False, 0)
    tv = Gtk.TextView()
    box.pack_start(tv, True, True, 0)
    win.connect("destroy", Gtk.main_quit)
    win.show_all()
    if os.environ.get("SWOOPR_SCRATCH_FULLSCREEN"):
        win.fullscreen()  # live vision tests: frames then show only this window
    entry.grab_focus()
    Gtk.main()


if __name__ == "__main__":
    main()
