"""Swoopr's on-screen layer: the Horizon lip + marks (circle, box, arrow, underline, label).

Runs on the SYSTEM python (PyGObject + GTK3 + pycairo). On GNOME Wayland there is no layer-shell
and no client "always on top", so it is an XWayland override-redirect ARGB window covering the
monitor with an EMPTY input shape: it stays above normal and fullscreen windows and every click
passes through (measured, docs/build/desktop.md). On X11 the same works natively.

Protocol: JSON lines. stdout first prints {"ready": true, "width", "height"}; then one reply per
stdin command (see scene.Scene.apply). {"cmd": "hide"} replies only after the marks are gone from
the screen, so a frame grabbed afterwards does not contain them.
"""

from __future__ import annotations

import importlib.util
import json
import math
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("GDK_BACKEND", "x11")  # XWayland: override-redirect stays on top

import gi  # noqa: E402

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
import cairo  # noqa: E402
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

_spec = importlib.util.spec_from_file_location("swoopr_scene", Path(__file__).with_name("scene.py"))
S = importlib.util.module_from_spec(_spec)
sys.modules["swoopr_scene"] = S  # dataclasses resolve the module by name
_spec.loader.exec_module(S)


FONTS = Path(__file__).with_name("fonts")


def load_bundled_fonts() -> int:
    """Make Swoopr's own fonts (Space Grotesk, JetBrains Mono; OFL) visible to cairo for this
    process only, through fontconfig: nothing is installed on the system."""
    import ctypes
    import ctypes.util

    lib = ctypes.util.find_library("fontconfig")
    if not lib:
        return 0
    fc = ctypes.CDLL(lib)
    fc.FcConfigAppFontAddFile.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    n = 0
    for f in sorted(FONTS.glob("*.ttf")):
        n += bool(fc.FcConfigAppFontAddFile(None, str(f).encode()))
    return n


def rgba(cr, rgb, a=1.0):
    cr.set_source_rgba(rgb[0], rgb[1], rgb[2], a)


def rounded(cr, x, y, w, h, r, top_only=False):
    r = max(0.0, min(r, w / 2, h))
    cr.new_path()
    cr.move_to(x, y + h)
    cr.line_to(x, y + r)
    cr.arc(x + r, y + r, r, math.pi, 1.5 * math.pi)
    cr.line_to(x + w - r, y)
    cr.arc(x + w - r, y + r, r, 1.5 * math.pi, 2 * math.pi)
    if top_only:
        cr.line_to(x + w, y + h)
    else:
        cr.line_to(x + w, y + h - r)
        cr.arc(x + w - r, y + h - r, r, 0, 0.5 * math.pi)
        cr.line_to(x + r, y + h)
        cr.arc(x + r, y + h - r, r, 0.5 * math.pi, math.pi)
    cr.close_path()


def stroke_signal(cr, a, width=3.0):
    """Horizon stroke: thin Ink halo for contrast on any app, then the Signal line."""
    path = cr.copy_path()
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.set_line_join(cairo.LINE_JOIN_ROUND)
    rgba(cr, S.INK, 0.6 * a)
    cr.set_line_width(width + 2)
    cr.stroke()
    cr.append_path(path)
    rgba(cr, S.SIGNAL, a)
    cr.set_line_width(width)
    cr.stroke()


def label_width(cr, text, mono=False):
    cr.select_font_face(S.MONO_FONT if mono else S.UI_FONT, cairo.FONT_SLANT_NORMAL,
                        cairo.FONT_WEIGHT_NORMAL)
    cr.set_font_size(13)
    return cr.text_extents(text).x_advance + 16


def pill(cr, x, y, text, a, mono=False):
    cr.select_font_face(S.MONO_FONT if mono else S.UI_FONT, cairo.FONT_SLANT_NORMAL,
                        cairo.FONT_WEIGHT_NORMAL)
    cr.set_font_size(13)
    ext = cr.text_extents(text)
    w, h = ext.x_advance + 16, 24
    rounded(cr, x, y - h / 2, w, h, 8)
    rgba(cr, S.INK, 0.92 * a)
    cr.fill()
    rgba(cr, S.STONE, a)
    cr.move_to(x + 8, y + 4.5)
    cr.show_text(text)


def draw_mark(cr, m, now, screen=(1e9, 1e9), others=()):
    a, p = m.alpha(now), m.progress(now)
    if a <= 0:
        return
    if m.kind == "circle":
        cr.new_path()
        start = -math.pi / 2
        cr.arc(m.x, m.y, m.w, start, start + 2 * math.pi * p)
        stroke_signal(cr, a)
    elif m.kind == "box":
        rounded(cr, m.x, m.y, m.w, m.h, 6)
        rgba(cr, S.SIGNAL, 0.14 * a * p)
        cr.fill_preserve()
        length = 2 * (m.w + m.h)
        cr.set_dash([length * p, length + 1])
        stroke_signal(cr, a, 2.5)
        cr.set_dash([])
    elif m.kind == "underline":
        cr.new_path()
        cr.move_to(m.x, m.y)
        cr.line_to(m.x + m.w * p, m.y)
        stroke_signal(cr, a, 3)
    elif m.kind == "arrow":
        # from (x, y) toward the target (x2, y2); the head lands on the target
        ex = m.x + (m.x2 - m.x) * p
        ey = m.y + (m.y2 - m.y) * p
        cr.new_path()
        cr.move_to(m.x, m.y)
        cr.line_to(ex, ey)
        ang = math.atan2(ey - m.y, ex - m.x)
        for side in (-1, 1):
            cr.move_to(ex, ey)
            cr.line_to(ex - 14 * math.cos(ang + side * 0.45), ey - 14 * math.sin(ang + side * 0.45))
        stroke_signal(cr, a, 3)
    if m.text:
        if m.label_at is None:  # placed once, so the label never jumps while fading
            m.label_at = S.place_label(m, label_width(cr, m.text), screen, others)
        lx, ly = m.label_at
        pill(cr, lx, ly, m.text, a * min(1.0, p * 1.5))


def draw_lip(cr, scene, W, H, now):
    w, h, r = scene.lip_geometry(now)
    state = scene.lip
    if state == "work":  # 2 px light running along the bottom edge
        rgba(cr, S.SIGNAL, 0.18)
        cr.rectangle(0, H - 2, W, 2)
        cr.fill()
        seg = W * 0.25
        t = ((now % S.WORK_SWEEP_S) / S.WORK_SWEEP_S) * (W + seg) - seg
        g = cairo.LinearGradient(t, 0, t + seg, 0)
        g.add_color_stop_rgba(0, *S.SIGNAL, 0)
        g.add_color_stop_rgba(0.5, *S.SIGNAL, 1)
        g.add_color_stop_rgba(1, *S.SIGNAL, 0)
        cr.set_source(g)
        cr.rectangle(t, H - 2, seg, 2)
        cr.fill()
    if w < 1 or h < 1:
        return
    bottom = H - (2 if state == "work" else 0)
    x, y = (W - w) / 2, bottom - h
    rounded(cr, x, y, w, h, r, top_only=True)
    rgba(cr, S.INK)
    cr.fill()
    cx, cy = W / 2, y + h / 2
    if state in ("idle", "work") or h < 12:
        a = 0.8
        if state == "work":
            a = 0.35 + 0.65 * (0.5 + 0.5 * math.cos(now * 2 * math.pi / 1.2))
        rgba(cr, S.SIGNAL, a)
        cr.rectangle(cx - 7, cy - 1, 14, 2)
        cr.fill()
    elif state == "listen":  # live level line (level not wired yet: gentle idle motion)
        for i in range(10):
            bh = 4 + 10 * abs(math.sin(now * 6 + i * 0.9))
            rgba(cr, S.SIGNAL)
            cr.rectangle(cx - 25 + i * 5, cy - bh / 2, 2, bh)
            cr.fill()
    elif state == "speak":  # one line, like an oscilloscope
        cr.new_path()
        for i in range(93):
            px = cx - 46 + i
            py = cy + 6 * math.sin(i / 5.0 + now * 9) * math.sin(i / 92 * math.pi)
            (cr.move_to if i == 0 else cr.line_to)(px, py)
        rgba(cr, S.SIGNAL)
        cr.set_line_width(1.6)
        cr.stroke()
    elif state == "confirm":  # the only state with the Signal top edge
        rgba(cr, S.SIGNAL)
        cr.rectangle(x + r, y, w - 2 * r, 2)
        cr.fill()
        if scene.lip_text:
            cr.select_font_face(S.UI_FONT, cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
            cr.set_font_size(14)
            rgba(cr, S.STONE)
            cr.move_to(x + 16, y + 30)
            cr.show_text(scene.lip_text[:40])
            cr.select_font_face(S.UI_FONT, cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
            cr.set_font_size(12)
            rgba(cr, S.MUTED)
            cr.move_to(x + 16, y + 52)
            cr.show_text('Say "yes" or hold Enter.')


class Overlay:
    def __init__(self) -> None:
        self.scene = S.Scene()
        self.win = Gtk.Window(type=Gtk.WindowType.POPUP)
        self.win.set_visual(self.win.get_screen().get_rgba_visual())
        self.win.set_app_paintable(True)
        disp = Gdk.Display.get_default()
        mon = disp.get_primary_monitor() or disp.get_monitor(0)
        self.geo = mon.get_geometry()
        self.win.move(self.geo.x, self.geo.y)
        self.win.resize(self.geo.width, self.geo.height)
        self.win.connect("draw", self.on_draw)
        self.win.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
        self.win.connect("button-press-event", self.on_click)
        self.win.show_all()
        self.hit = None
        self.update_hit()  # only the lip takes clicks; everything else passes through
        self.ticking = False
        self.pending_hide: list[str] = []
        GLib.io_add_watch(GLib.IOChannel.unix_new(sys.stdin.fileno()),
                          GLib.PRIORITY_DEFAULT, GLib.IOCondition.IN | GLib.IOCondition.HUP,
                          self.on_stdin)
        self.reply({"ready": True, "width": self.geo.width, "height": self.geo.height,
                    "x": self.geo.x, "y": self.geo.y})
        self.kick()

    def update_hit(self) -> None:
        """Clickable area = the lip at its target size, padded so the 7 px lip is easy to hit."""
        w, h, _ = S.LIP[self.scene.lip]
        if not w:
            rect = None
        else:
            pw, ph = max(w, 96) + 16, max(h, 10) + 10
            W, H = self.geo.width, self.geo.height
            rect = cairo.RectangleInt(int((W - pw) / 2), int(H - ph), int(pw), int(ph))
        if rect != self.hit:
            self.hit = rect
            self.win.input_shape_combine_region(cairo.Region(rect) if rect else cairo.Region())

    def on_click(self, _w, ev) -> bool:
        self.reply({"event": "click", "button": int(ev.button)})
        return True

    def reply(self, d) -> None:
        sys.stdout.write(json.dumps(d) + "\n")
        sys.stdout.flush()

    def kick(self) -> None:
        self.win.queue_draw()
        if not self.ticking:
            self.ticking = True
            GLib.timeout_add(16, self.tick)

    def tick(self) -> bool:
        now = time.monotonic()
        self.scene.prune(now)
        self.win.queue_draw()
        if self.scene.animating(now):
            return True
        self.ticking = False
        return False

    def on_draw(self, _w, cr) -> bool:
        now = time.monotonic()
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)
        marks = self.scene.visible_marks(now)
        for m in marks:
            draw_mark(cr, m, now, (self.geo.width, self.geo.height), marks)
        draw_lip(cr, self.scene, self.geo.width, self.geo.height, now)
        if self.pending_hide:
            # this frame no longer has marks: answer once the compositor had a frame for it
            waiting, self.pending_hide = self.pending_hide, []
            GLib.timeout_add(34, lambda: [self.reply({"ok": True, "rid": r}) for r in waiting]
                             and False)
        return False

    def on_stdin(self, ch, cond) -> bool:
        line = sys.stdin.readline()
        if not line:
            Gtk.main_quit()
            return False
        try:
            cmd = json.loads(line)
        except ValueError:
            self.reply({"ok": False, "error": "bad json"})
            return True
        rid = cmd.get("rid")
        try:
            if cmd.get("cmd") == "quit":
                self.reply({"ok": True, "rid": rid})
                Gtk.main_quit()
                return False
            had_marks = bool(self.scene.visible_marks(time.monotonic()))
            r = self.scene.apply(cmd, time.monotonic())
            if cmd.get("cmd") == "lip":
                self.update_hit()
            if cmd.get("cmd") == "hide" and had_marks:
                self.pending_hide.append(rid)  # reply after the next frame without marks
                self.kick()
                return True
            r["rid"] = rid
            self.reply(r)
        except (ValueError, KeyError, TypeError) as e:
            self.reply({"ok": False, "error": str(e), "rid": rid})
        self.kick()
        return True


def main() -> None:
    load_bundled_fonts()
    Overlay()
    Gtk.main()


if __name__ == "__main__":
    main()
