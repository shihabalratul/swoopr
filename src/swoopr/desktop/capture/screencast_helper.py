"""Silent screen capture helper: xdg-desktop-portal ScreenCast + PipeWire (GStreamer).

Runs under the *system* python (needs PyGObject with Gst, GstApp, GdkPixbuf, Gio), as a child of
Swoopr. The desktop asks the user ONCE (persist_mode=2); the restore token is saved to
``--token-file`` and later sessions start silently. No screenshot flash, no shutter sound, cursor
hidden. The desktop may show its own small screen-sharing indicator while the stream is open.

Protocol (one JSON object per line):
  stdout first line: {"ready": true, "width": W, "height": H} or {"ready": false, "error": "..."}
  stdin  {"cmd": "grab", "max_width": 1280, "quality": 80}
  stdout {"ok": true, "width": w, "height": h, "src_width": W, "src_height": H,
          "age_ms": t, "jpeg_b64": "..."}
  stdin  {"cmd": "quit"}
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import threading
import time

import gi

gi.require_version("Gst", "1.0")
gi.require_version("GstApp", "1.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, Gio, GLib, Gst, GstApp  # noqa: E402,F401

PORTAL = "org.freedesktop.portal.Desktop"
PATH = "/org/freedesktop/portal/desktop"
SC = "org.freedesktop.portal.ScreenCast"
REQ = "org.freedesktop.portal.Request"


def out(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


class Portal:
    def __init__(self) -> None:
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.sender = self.bus.get_unique_name()[1:].replace(".", "_")
        self.loop = GLib.MainLoop()
        self._n = 0

    def _token(self) -> str:
        self._n += 1
        return f"swoopr{os.getpid()}_{self._n}"

    def request(self, method: str, args: GLib.Variant, timeout_s: float = 120.0) -> dict:
        """Call a portal method that answers through a Request object; wait for its Response."""
        token = args.unpack()[-1].get("handle_token") if args else None
        path = f"/org/freedesktop/portal/desktop/request/{self.sender}/{token}"
        result: dict = {}

        def on_resp(_c, _s, _p, _i, _sig, params, _u):
            code, res = params.unpack()
            result["code"], result["res"] = code, res
            self.loop.quit()

        sub = self.bus.signal_subscribe(PORTAL, REQ, "Response", path, None,
                                        Gio.DBusSignalFlags.NO_MATCH_RULE, on_resp, None)
        try:
            self.bus.call_sync(PORTAL, PATH, SC, method, args, None,
                               Gio.DBusCallFlags.NONE, -1, None)
            GLib.timeout_add_seconds(int(timeout_s), self.loop.quit)
            self.loop.run()
        finally:
            self.bus.signal_unsubscribe(sub)
        if "code" not in result:
            raise RuntimeError(f"{method}: no response (timed out)")
        if result["code"] != 0:
            raise PermissionError(f"{method}: denied or cancelled (code {result['code']})")
        return result["res"]

    def start(self, restore_token: str | None) -> tuple[int, int, str | None, tuple[int, int]]:
        """Return (pipewire fd, node id, new restore token, (w, h))."""
        res = self.request("CreateSession", GLib.Variant("(a{sv})", ({
            "handle_token": GLib.Variant("s", self._token()),
            "session_handle_token": GLib.Variant("s", self._token()),
        },)))
        session = res["session_handle"]
        opts = {
            "handle_token": GLib.Variant("s", self._token()),
            "types": GLib.Variant("u", 1),  # monitor
            "multiple": GLib.Variant("b", False),
            "cursor_mode": GLib.Variant("u", 1),  # hidden
            "persist_mode": GLib.Variant("u", 2),  # until revoked: ask once
        }
        if restore_token:
            opts["restore_token"] = GLib.Variant("s", restore_token)
        self.request("SelectSources", GLib.Variant("(oa{sv})", (session, opts)))
        res = self.request("Start", GLib.Variant("(osa{sv})", (session, "", {
            "handle_token": GLib.Variant("s", self._token()),
        })))
        streams = res.get("streams") or []
        if not streams:
            raise RuntimeError("Start: no streams")
        node, props = streams[0]
        size = tuple(props.get("size", (0, 0)))
        ret, fds = self.bus.call_with_unix_fd_list_sync(
            PORTAL, PATH, SC, "OpenPipeWireRemote",
            GLib.Variant("(oa{sv})", (session, {})), GLib.VariantType("(h)"),
            Gio.DBusCallFlags.NONE, -1, None, None)
        fd = fds.get(ret.unpack()[0])
        return fd, int(node), res.get("restore_token"), size


class Stream:
    """pipewiresrc -> RGB appsink keeping only the newest frame (no work while idle)."""

    def __init__(self, fd: int, node: int) -> None:
        Gst.init(None)
        self.pipe = Gst.parse_launch(
            f"pipewiresrc fd={fd} path={node} always-copy=true do-timestamp=true ! "
            "videoconvert ! video/x-raw,format=RGB ! "
            "appsink name=sink max-buffers=1 drop=true sync=false emit-signals=false"
        )
        self.sink = self.pipe.get_by_name("sink")
        self.pipe.set_state(Gst.State.PLAYING)
        self.last = None
        self.last_t = 0.0
        self.lock = threading.Lock()
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self) -> None:
        while True:
            s = self.sink.emit("try-pull-sample", 200 * Gst.MSECOND)
            if s is not None:
                with self.lock:
                    self.last, self.last_t = s, time.monotonic()

    def grab(self, max_width: int, quality: int, wait_s: float = 3.0,
             fresh_s: float = 0.0) -> dict:
        """``fresh_s`` > 0: prefer a frame that arrived AFTER this request (e.g. right after the
        overlay hid its marks), waiting at most that long; a static screen sends no new frame,
        so the newest one is used after that."""
        t0 = time.monotonic()
        while True:
            with self.lock:
                s, t = self.last, self.last_t
            now = time.monotonic()
            if s is not None and (t >= t0 or now - t0 >= fresh_s):
                break
            if now - t0 > wait_s:
                break
            time.sleep(0.005 if fresh_s else 0.02)
        if s is None:
            return {"ok": False, "error": "no frame from the screen-cast stream yet"}
        st = s.get_caps().get_structure(0)
        w, h = st.get_value("width"), st.get_value("height")
        buf = s.get_buffer()
        ok, info = buf.map(Gst.MapFlags.READ)
        if not ok:
            return {"ok": False, "error": "cannot map frame"}
        try:
            raw = bytes(info.data)
        finally:
            buf.unmap(info)
        stride = len(raw) // h if h else w * 3
        data = GLib.Bytes.new(raw)
        pb = GdkPixbuf.Pixbuf.new_from_bytes(data, GdkPixbuf.Colorspace.RGB, False, 8, w, h, stride)
        tw, th = w, h
        if max_width and w > max_width:
            tw, th = max_width, round(h * max_width / w)
            pb = pb.scale_simple(tw, th, GdkPixbuf.InterpType.BILINEAR)
        ok, jpeg = pb.save_to_bufferv("jpeg", ["quality"], [str(quality)])
        # 64x36 RGB thumbnail: lets Swoopr tell "screen still changing" from a blinking caret.
        tpb = pb.scale_simple(64, 36, GdkPixbuf.InterpType.TILES)
        tpix = tpb.get_pixels()
        trow = tpb.get_rowstride()
        thumb = b"".join(tpix[r * trow:r * trow + 64 * 3] for r in range(36))
        return {"ok": True, "thumb_b64": base64.b64encode(thumb).decode(),
                "width": tw, "height": th, "src_width": w, "src_height": h,
                "age_ms": round((time.monotonic() - t) * 1000),
                "jpeg_b64": base64.b64encode(jpeg).decode()}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--token-file", required=True)
    a = ap.parse_args()
    token = None
    if os.path.exists(a.token_file):
        with open(a.token_file) as f:
            token = f.read().strip() or None
    try:
        portal = Portal()
        fd, node, new_token, size = portal.start(token)
        if new_token:
            os.makedirs(os.path.dirname(a.token_file) or ".", exist_ok=True)
            with open(a.token_file, "w") as f:
                f.write(new_token)
            os.chmod(a.token_file, 0o600)
        stream = Stream(fd, node)
    except Exception as e:  # noqa: BLE001
        out({"ready": False, "error": f"{type(e).__name__}: {e}"})
        return
    out({"ready": True, "width": size[0], "height": size[1], "restored": bool(token)})
    for line in sys.stdin:
        try:
            req = json.loads(line)
        except ValueError:
            continue
        if req.get("cmd") == "quit":
            break
        if req.get("cmd") == "grab":
            try:
                out(stream.grab(int(req.get("max_width", 1280)), int(req.get("quality", 80)),
                                fresh_s=float(req.get("fresh_s", 0))))
            except Exception as e:  # noqa: BLE001
                out({"ok": False, "error": f"{type(e).__name__}: {e}"})
    stream.pipe.set_state(Gst.State.NULL)


if __name__ == "__main__":
    main()
