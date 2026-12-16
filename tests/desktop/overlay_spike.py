"""Spike: click-through, always-on-top drawing layer on GNOME Wayland without extensions.

Runs on the HOST python under XWayland (GDK_BACKEND=x11): an override-redirect (POPUP) ARGB
window covering the screen, with an empty input shape so every click passes through. Draws a
ring around (cx, cy), a label, and a thin Horizon lip at the bottom edge.
usage: GDK_BACKEND=x11 python3 overlay_spike.py CX CY SECONDS
"""
import math
import sys

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
import cairo  # noqa: E402
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

cx, cy, secs = float(sys.argv[1]), float(sys.argv[2]), float(sys.argv[3])

win = Gtk.Window(type=Gtk.WindowType.POPUP)  # override-redirect: above normal windows
screen = win.get_screen()
win.set_visual(screen.get_rgba_visual())
win.set_app_paintable(True)
geo = Gdk.Display.get_default().get_monitor(0).get_geometry()
win.move(geo.x, geo.y)
win.resize(geo.width, geo.height)


def draw(_w, cr):
    cr.set_operator(cairo.OPERATOR_SOURCE)
    cr.set_source_rgba(0, 0, 0, 0)
    cr.paint()
    cr.set_operator(cairo.OPERATOR_OVER)
    # ring
    cr.set_source_rgba(1.0, 0.25, 0.1, 0.95)
    cr.set_line_width(6)
    cr.arc(cx, cy, 48, 0, 2 * math.pi)
    cr.stroke()
    # label
    cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
    cr.set_font_size(26)
    cr.move_to(cx + 60, cy + 9)
    cr.show_text("this one")
    # Horizon lip
    w, h = geo.width, geo.height
    cr.set_source_rgba(1.0, 0.55, 0.2, 0.9)
    cr.rectangle(w * 0.35, h - 5, w * 0.30, 5)
    cr.fill()
    return False


win.connect("draw", draw)
win.show_all()
win.input_shape_combine_region(cairo.Region())  # empty input region: fully click-through
print(f"overlay up {geo.width}x{geo.height} scale={win.get_scale_factor()}", flush=True)
GLib.timeout_add(int(secs * 1000), Gtk.main_quit)
Gtk.main()
