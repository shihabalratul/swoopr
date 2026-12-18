# ruff: noqa: E501
"""CulDesktop: the default Desktop backend, driving computer-use-linux over one long-lived MCP stdio session."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import os
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from swoopr.desktop import windowsel
from swoopr.desktop.base import Scope
from swoopr.desktop.convert import build_snapshot
from swoopr.types import ActionResult, Element, Image, Snapshot

log = logging.getLogger("swoopr.desktop.cul")

REPO_ROOT = Path(__file__).resolve().parents[3]
PASS_ENV = ("DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR",
            "XAUTHORITY", "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP", "HOME", "PATH", "LANG")
CHILD_ENV = {
    "COMPUTER_USE_LINUX_PERSIST_REMOTE_DESKTOP": "1",
    "COMPUTER_USE_LINUX_INDICATOR": "0",
    "COMPUTER_USE_LINUX_AGENT_NAME": "Swoopr",
}


def find_cul_bin() -> str | None:
    """SWOOPR_CUL_BIN, else the dev build in spike/, else the Swoopr data dir, else PATH."""
    cands: list[Path] = []
    env = os.environ.get("SWOOPR_CUL_BIN")
    if env:
        cands.append(Path(env).expanduser())
    cands.append(REPO_ROOT / "spike/target/release/computer-use-linux")
    try:
        from platformdirs import user_data_dir

        cands.append(Path(user_data_dir("swoopr")) / "bin" / "computer-use-linux")
    except Exception:  # pragma: no cover - platformdirs is a hard dep, but stay defensive
        cands.append(Path.home() / ".local/share/swoopr/bin/computer-use-linux")
    for c in cands:
        if c.is_file() and os.access(c, os.X_OK):
            return str(c)
    return shutil.which("computer-use-linux")


class CulError(RuntimeError):
    pass


@dataclass
class _State:
    """What we remember about the latest CUL snapshot (for resolving stable ids to element_index)."""

    cul_id: str | None = None
    index_by_id: dict[str, int] = field(default_factory=dict)
    window_id: int | None = None
    scope: Scope = "focused_window"
    max_nodes: int = 400
    snapshot: Snapshot | None = None
    window: str | None = None


def _notches(lines: int) -> int:
    """Scroll amounts are in text lines (positive = down); one wheel notch is ~3 lines."""
    n = max(1, round(abs(lines) / 3))
    return n if lines >= 0 else -n


def screen_nodes() -> int:
    """How many accessibility elements to read per look (``SWOOPR_SCREEN_NODES``, default 800).
    On a Ryzen 7 4700U each extra element costs ~1 ms: 400 ~0.5 s, 800 ~0.9 s, 2000 ~2.1 s."""
    try:
        return max(50, int(os.environ.get("SWOOPR_SCREEN_NODES", "800")))
    except ValueError:
        return 800


def _read_spill(payload: dict) -> None:
    """A big tree (a web page) does not fit in the reply: the helper sends the first ~80 nodes
    and writes all of them to a file. Use the whole tree, not just the top of the page."""
    spill = payload.get("accessibility_tree_spill")
    path = spill.get("path") if isinstance(spill, dict) else None
    if not path:
        return
    try:
        with open(path, encoding="utf-8") as f:
            nodes = json.load(f)
    except (OSError, ValueError) as e:
        log.debug("could not read the spilled tree %s: %r", path, e)
        return
    if isinstance(nodes, list) and len(nodes) > len(payload.get("accessibility_tree") or []):
        payload["accessibility_tree"] = nodes


class CulDesktop:
    def __init__(self, bin_path: str | None = None, *, interactive_only: bool = True) -> None:
        self.bin_path = bin_path or find_cul_bin()
        self.interactive_only = interactive_only
        self._session: Any = None
        self._runner: asyncio.Task | None = None
        self._ready = asyncio.Event()
        self._stop = asyncio.Event()
        self._start_error: BaseException | None = None
        self._st = _State()
        self._lock = asyncio.Lock()  # CUL keeps a single cached snapshot: serialise calls
        self._seq = 0
        self.last_call_ms: float = 0.0
        self.ready_blockers: list[str] = []
        self.target_window: str | None = None  # default window target for snapshot()
        # Last screenshot's geometry: which window it cropped, where its origin is (if known).
        self._shot: dict[str, Any] = {"window_id": None, "origin": None, "relative": False}
        self.overlay: Any = None  # set by the Agent: hide on-screen marks during captures
        self._bg_unsupported = False  # server refused delivery="background" on this desktop

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        if self._session is not None:
            return
        if not self.bin_path:
            raise CulError("computer-use-linux binary not found; set SWOOPR_CUL_BIN")
        self._ready.clear()
        self._stop.clear()
        self._start_error = None
        self._runner = asyncio.create_task(self._run(), name="swoopr-cul")
        await self._ready.wait()
        if self._start_error is not None:
            raise CulError(f"failed to start computer-use-linux: {self._start_error!r}")

    async def _run(self) -> None:
        # The mcp client uses anyio task groups, which must be entered and exited by the same task.
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        env = {k: os.environ[k] for k in PASS_ENV if k in os.environ}
        env.update(CHILD_ENV)
        params = StdioServerParameters(command=self.bin_path, args=["mcp"], env=env)
        try:
            async with stdio_client(params) as (r, w), ClientSession(r, w) as session:
                await session.initialize()
                self._session = session
                self._ready.set()
                await self._stop.wait()
        except BaseException as e:  # noqa: BLE001
            self._start_error = e
            log.warning("CUL session ended: %r", e)
        finally:
            self._session = None
            self._ready.set()

    async def close(self) -> None:
        kb = getattr(self, "_kbd", None)
        if kb is not None:
            self._kbd = None
            kb.close()
        ptr = getattr(self, "_ptr", None)
        if ptr is not None:
            self._ptr = None
            ptr.close()
        cap = getattr(self, "_cap", None)
        if cap is not None:
            await cap.close()
        self._stop.set()
        if self._runner:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._runner, 5)
            self._runner = None
        self._session = None

    # ------------------------------------------------------------------ raw tool call
    async def _call(self, name: str, args: dict | None = None) -> tuple[dict, list[Any], float]:
        """Call a CUL tool. Returns (json_payload, image_blocks, ms). Raises CulError on transport errors."""
        if self._session is None:
            await self.start()
        args = {k: v for k, v in (args or {}).items() if v is not None}
        t0 = time.perf_counter()
        try:
            res = await self._session.call_tool(name, args)
        except Exception as e:
            raise CulError(f"{name}: {e}") from e
        ms = (time.perf_counter() - t0) * 1000
        self.last_call_ms = ms
        payload: dict = {}
        images = []
        for c in res.content:
            if c.type == "text":
                try:
                    obj = json.loads(c.text)
                    if isinstance(obj, dict):
                        payload.update(obj)
                    else:
                        payload.setdefault("result", obj)
                except ValueError:
                    payload.setdefault("message", c.text)
            elif c.type == "image":
                images.append(c)
        if res.is_error:
            payload.setdefault("error", payload.get("message") or "tool error")
        return payload, images, ms

    # ------------------------------------------------------------------ targets
    async def _focused_window(self) -> dict | None:
        try:
            p, _, _ = await self._call("focused_window")
        except CulError:
            return None
        fw = p.get("focused_window")
        return fw if isinstance(fw, dict) else None

    @staticmethod
    def _args_for(w: dict, scope: Scope) -> dict | None:
        if scope == "focused_window" and w.get("window_id") is not None:
            return {"window_id": w["window_id"]}
        if w.get("pid"):
            return {"pid": w["pid"]}
        if w.get("app_id") or w.get("app_name"):
            return {"app_name_or_bundle_identifier": w.get("app_id") or w.get("app_name")}
        return None

    async def _scope_args(self, scope: Scope, window: str | None = None) -> dict:
        if scope == "desktop":
            return {}
        window = window or self.target_window
        fw = None if window else await self._focused_window()
        if window or (fw and windowsel.is_shell(fw.get("app_id") or fw.get("app_name"), fw.get("title"))):
            # Explicit target, or the focused window is the desktop shell: choose from the real window list.
            pick = windowsel.pick_window(await self.windows(), window)
            if pick is None and window:
                raise CulError(f"no window matches {window!r}")
            if pick is not None:
                args = self._args_for(pick, scope)
                if args:
                    return args
            fw = None if window else fw
        if fw:
            if scope == "focused_window" and fw.get("window_id") is not None:
                return {"window_id": fw["window_id"]}
            if fw.get("pid"):
                return {"pid": fw["pid"]}
        # Window introspection unavailable (e.g. GNOME without the helper extension): use AT-SPI.
        try:
            from swoopr.desktop import atspi

            name = await asyncio.to_thread(atspi.active_app_name)
            if name:
                return {"app_name_or_bundle_identifier": name}
        except Exception as e:  # noqa: BLE001
            log.debug("atspi active app lookup failed: %r", e)
        return {}

    # ------------------------------------------------------------------ snapshot
    def _ingest(self, payload: dict, *, ms: float, max_nodes: int, window_id: int | None) -> Snapshot:
        nodes = payload.get("accessibility_tree") or []
        wc = payload.get("window_context") or {}
        window = wc.get("title") if isinstance(wc, dict) else None
        app = None
        if isinstance(wc, dict):
            app = wc.get("app_id") or wc.get("wm_class") or wc.get("app_name")
        app = app or payload.get("app_name_or_bundle_identifier")
        if app is None:
            root = next((n for n in nodes if n.get("role") == "application"), None)
            app = root.get("name") if root else None
        sid = payload.get("snapshot_id") or f"cul-{self._seq}"
        self._seq += 1
        snap = build_snapshot(
            nodes, snapshot_id=str(sid), app=app, window=window, captured_ms=ms,
            prune=not self.interactive_only, max_nodes=max_nodes,
            truncated=bool(payload.get("accessibility_tree_truncated") or payload.get("accessibility_tree_partial")),
        )
        st = self._st
        st.cul_id = payload.get("snapshot_id")
        st.index_by_id = {e.id: e.backend_ref for e in snap.elements if e.backend_ref is not None}
        st.window_id = window_id
        st.max_nodes = max_nodes
        st.snapshot = snap
        return snap

    async def snapshot(
        self, scope: Scope = "focused_window", *, max_nodes: int | None = None,
        window: str | None = None,
    ) -> Snapshot:
        async with self._lock:
            return await self._snapshot_locked(scope, max_nodes or screen_nodes(), window)

    async def activate(self, window: str) -> ActionResult:
        """Best effort: CUL activate_window when the helper offers it, else AT-SPI grab_focus."""
        t0 = time.perf_counter()
        pick = windowsel.pick_window(await self.windows(), window)
        if pick is None:
            return ActionResult(False, f"no window matches {window!r}")
        if pick.get("window_id") is not None:
            try:
                async with self._lock:
                    p, _, _ = await self._call("activate_window", {"window_id": pick["window_id"]})
                if not p.get("error"):
                    return ActionResult(True, pick.get("title") or "", route="cul-activate",
                                        latency_ms=(time.perf_counter() - t0) * 1000)
            except CulError as e:
                log.debug("activate_window failed: %r", e)
        from swoopr.desktop.atspi import AtspiDesktop

        return await AtspiDesktop().activate(pick.get("title") or window)

    async def _snapshot_locked(self, scope: Scope, max_nodes: int, window: str | None = None) -> Snapshot:
        t0 = time.perf_counter()
        target = await self._scope_args(scope, window)
        args = {
            **target,
            "include_screenshot": False,
            "tree_detail": "compact",
            "interactive_only": self.interactive_only,
            "max_nodes": max(max_nodes, 50),
            "max_tree_bytes": 32000,
        }
        payload, _, _ = await self._call("get_app_state", args)
        _read_spill(payload)
        ms = (time.perf_counter() - t0) * 1000
        if payload.get("accessibility_error") and not payload.get("accessibility_tree"):
            self.ready_blockers = list((payload.get("readiness") or {}).get("blockers") or [])
            raise CulError(payload.get("message") or payload["accessibility_error"])
        self._st.scope = scope
        self._st.window = window or self.target_window
        return self._ingest(payload, ms=ms, max_nodes=max_nodes, window_id=target.get("window_id"))

    async def find(self, query: str, *, role: str | None = None, limit: int = 10) -> list[Element]:
        """Search the latest cached snapshot locally (no desktop read); fall back to CUL's get_tree_page."""
        snap = self._st.snapshot
        if snap is None:
            snap = await self.snapshot()
        q = query.lower()
        hits = [
            e for e in snap.elements
            if (role is None or e.role == role)
            and (q in (e.name or "").lower() or q in (e.text or "").lower() or q == e.id)
        ]
        if not hits and self._st.cul_id:
            payload, _, _ = await self._call(
                "get_tree_page",
                {"snapshot_id": self._st.cul_id, "query": query, "role": role, "tree_detail": "compact"},
            )
            from swoopr.desktop.convert import nodes_to_elements

            els, _ = nodes_to_elements(payload.get("nodes") or [], max_nodes=limit)
            return els[:limit]
        hits.sort(key=lambda e: ((e.name or "").lower() != q, len(e.name or "")))
        return hits[:limit]

    # ------------------------------------------------------------------ actions
    def _element_args(self, target: str) -> dict:
        idx = self._st.index_by_id.get(target)
        if idx is None:
            raise CulError(f"unknown element id {target!r}; take a new snapshot")
        return {"element_index": idx, "snapshot_id": self._st.cul_id}

    def _obs_args(self, observe: bool) -> dict:
        if not observe:
            return {}
        return {"include_tree": True, "tree_detail": "compact", "max_tree_bytes": 32000}

    async def _act(
        self, tool: str, args: dict, *, element: str | None, observe: bool, route_key: str = "route",
    ) -> ActionResult:
        async with self._lock:
            t0 = time.perf_counter()
            for attempt in (0, 1):
                full = dict(args)
                if element is not None:
                    try:
                        full.update(self._element_args(element))
                    except CulError as e:
                        return ActionResult(False, str(e), latency_ms=(time.perf_counter() - t0) * 1000)
                full.update(self._obs_args(observe))
                try:
                    payload, _, _ = await self._call(tool, full)
                except CulError as e:
                    return ActionResult(False, str(e), latency_ms=(time.perf_counter() - t0) * 1000)
                err = payload.get("error")
                if err and attempt == 0 and element is not None and "not the cached snapshot" in str(err):
                    # Stale snapshot: re-read the same scope, re-resolve the element by stable id, retry once.
                    try:
                        await self._snapshot_locked(self._st.scope, self._st.max_nodes, self._st.window)
                    except CulError:
                        break
                    continue
                break
            ms = (time.perf_counter() - t0) * 1000
            ok = not err and payload.get("ok", True) is not False
            detail = str(err or payload.get("message") or payload.get("note") or "")[:500]
            route = payload.get(route_key)
            if isinstance(route, dict):
                route = route.get("name") or route.get("route")
            snap = None
            if observe and payload.get("accessibility_tree") is not None:
                snap = self._ingest(payload, ms=ms, max_nodes=self._st.max_nodes, window_id=self._st.window_id)
            return ActionResult(ok, detail, route=str(route) if route else None, snapshot=snap, latency_ms=ms)

    @staticmethod
    def _is_background_refusal(r: ActionResult) -> bool:
        d = (r.detail or "").lower()
        return not r.ok and ("background" in d or "delivery" in d)

    async def _pixel_act(
        self, tool: str, args: dict, *, observe: bool, background: bool,
    ) -> ActionResult:
        """Run a pixel tool; try delivery="background" first (user's pointer stays put), and
        fall back to normal delivery (remembered) if the server refuses it."""
        if background and not self._bg_unsupported:
            r = await self._act(tool, {**args, "delivery": "background"}, element=None, observe=observe)
            if not self._is_background_refusal(r):
                return r
            self._bg_unsupported = True
            log.info("background delivery unavailable (%s); using normal delivery", r.detail[:120])
        return await self._act(tool, args, element=None, observe=observe)

    def _rel_window(self) -> int | None:
        return self._shot["window_id"] if self._shot["window_id"] is not None else self._st.window_id

    async def _own_pointer(self):
        """Swoopr's uinput pointer, sized from the silent capture (no CUL size-probe screenshot,
        no gliding). None -> fall back to CUL's pointer."""
        if os.environ.get("SWOOPR_POINTER", "auto").lower() == "cul":
            return None
        size = (getattr(self, "_shot", None) or {}).get("screen")
        if not size or not size[0]:
            return None
        ptr = getattr(self, "_ptr", None)
        if ptr is not None and (ptr.width, ptr.height) == tuple(size):
            return ptr
        from swoopr.desktop.uinput_pointer import PointerError, UinputPointer

        if ptr is not None:
            await asyncio.to_thread(ptr.close)
        try:
            self._ptr = await asyncio.to_thread(UinputPointer, int(size[0]), int(size[1]))
        except PointerError:
            self._ptr = None
        return self._ptr

    async def _ptr_do(self, fn, *a, **k) -> ActionResult:
        t0 = time.perf_counter()
        try:
            await asyncio.to_thread(fn, *a, **k)
        except OSError as e:
            return ActionResult(False, f"uinput: {e}", route="swoopr-uinput")
        return ActionResult(True, "", route="swoopr-uinput",
                            latency_ms=(time.perf_counter() - t0) * 1000)

    async def click(
        self, target: str | tuple[int, int], *, button: Literal["left", "right", "middle"] = "left",
        count: int = 1, observe: bool = False, relative: bool = False,
    ) -> ActionResult:
        args: dict[str, Any] = {"button": button, "click_count": count}
        if isinstance(target, str):
            return await self._act("click", args, element=target, observe=observe)
        args["x"], args["y"] = int(target[0]), int(target[1])
        if not relative and (ptr := await self._own_pointer()) is not None:
            return await self._ptr_do(ptr.click, args["x"], args["y"], button, count)
        if relative:
            wid = self._rel_window()
            if wid is None:
                return ActionResult(False, "relative click needs a window screenshot first")
            args["window_id"] = wid
            args["relative"] = True
            return await self._pixel_act("click", args, observe=observe, background=True)
        if self._st.window_id is not None:
            args["window_id"] = self._st.window_id
        return await self._act("click", args, element=None, observe=observe)

    async def drag(
        self, start: tuple[int, int], end: tuple[int, int], *, relative: bool = False, observe: bool = False,
    ) -> ActionResult:
        """Drag in screen capture pixels (CUL drag has no relative mode; window coords are converted)."""
        sx, sy, ex, ey = int(start[0]), int(start[1]), int(end[0]), int(end[1])
        if relative:
            o = self._shot["origin"]
            if o is None:
                return ActionResult(False, "drag needs screen coordinates: take a full-screen screenshot")
            sx, sy, ex, ey = sx + o[0], sy + o[1], ex + o[0], ey + o[1]
        if not relative and (ptr := await self._own_pointer()) is not None:
            return await self._ptr_do(ptr.drag, (sx, sy), (ex, ey))
        args = {"start_x": sx, "start_y": sy, "end_x": ex, "end_y": ey}
        return await self._act("drag", args, element=None, observe=observe)

    async def warm(self) -> dict[str, bool]:
        """Pre-open what the first action would otherwise wait for: the silent screen-cast
        stream (only if the user already approved it: never pops the share dialog here), the
        uinput pointer (sized from that stream) and the uinput keyboard. Best effort."""
        out: dict[str, bool] = {}
        cap = self._capture()
        if cap is not None and cap.approved and not cap.disabled_reason:
            try:
                img = await cap.grab(max_width=320, quality=40)
                self._shot = {"window_id": None, "origin": (0, 0), "relative": False,
                              "screen": (img.coord_width, img.coord_height)}
                out["capture"] = True
            except Exception:  # noqa: BLE001
                out["capture"] = False
        out["pointer"] = (await self._own_pointer()) is not None
        out["keyboard"] = (await self._own_keyboard()) is not None
        return out

    async def human(self, op: str, *, x: int | None = None, y: int | None = None,
                    x2: int | None = None, y2: int | None = None, button: str = "left",
                    count: int = 1, keys: str | None = None, text: str | None = None,
                    duration_ms: int | None = None, speed: str | None = None,
                    observe: bool = False) -> ActionResult:
        """Any primitive a person can do, on Swoopr's own virtual mouse/keyboard (screen
        coordinate pixels). Touchpad gestures map to what they do on the desktop."""
        ptr, kb = await self._own_pointer(), await self._own_keyboard()
        secs = (duration_ms or 0) / 1000
        glide_s = {"slow": 0.6, "fast": 0.08}.get(speed or "", 0.25)
        try:
            if op in ("click", "move", "hover", "mouse_down", "mouse_up", "middle_click",
                      "triple_click", "long_press", "back_button", "forward_button",
                      "hscroll") and ptr is None:
                return ActionResult(False, "needs Swoopr's input permission (virtual mouse)")
            if op in ("key_down", "key_up", "hold_key") and kb is None:
                return ActionResult(False, "needs Swoopr's input permission (virtual keyboard)")
            if op in ("move", "hover"):
                await asyncio.to_thread(ptr.glide, x, y, glide_s)
                if op == "hover":
                    await asyncio.sleep(secs or 0.8)  # tooltips / hover menus appear
            elif op in ("mouse_down", "mouse_up"):
                if x is not None:
                    await asyncio.to_thread(ptr.glide, x, y, glide_s)
                await asyncio.to_thread(ptr.button, button, op == "mouse_down")
            elif op in ("click", "middle_click", "triple_click", "back_button",
                        "forward_button"):
                btn = {"middle_click": "middle", "back_button": "back",
                       "forward_button": "forward"}.get(op, button)
                n = 3 if op == "triple_click" else max(1, count)
                if keys and kb is not None:
                    await asyncio.to_thread(kb.key_down, keys)  # e.g. ctrl+click
                try:
                    await asyncio.to_thread(ptr.click, x, y, btn, n)
                finally:
                    if keys and kb is not None:
                        await asyncio.to_thread(kb.key_up, keys)
            elif op == "long_press":
                await asyncio.to_thread(ptr.glide, x, y, glide_s)
                await asyncio.to_thread(ptr.button, button, True)
                await asyncio.sleep(secs or 0.8)
                await asyncio.to_thread(ptr.button, button, False)
            elif op == "hscroll":
                await asyncio.to_thread(ptr.hscroll, x, y, _notches(int(text or 6)))
            elif op == "key_down":
                await asyncio.to_thread(kb.key_down, keys)
            elif op == "key_up":
                await asyncio.to_thread(kb.key_up, keys)
            elif op == "hold_key":
                await asyncio.to_thread(kb.hold, keys, secs or 1.0)
            elif op == "zoom":  # pinch: ctrl + wheel at the point (or ctrl +/- without one)
                n = int(text or 1)
                if ptr is not None and x is not None and kb is not None:
                    await asyncio.to_thread(kb.key_down, "ctrl")
                    try:
                        await asyncio.to_thread(ptr.scroll, x, y, -n)  # wheel up = zoom in
                    finally:
                        await asyncio.to_thread(kb.key_up, "ctrl")
                else:
                    for _ in range(abs(n)):
                        await self.key("ctrl+plus" if n > 0 else "ctrl+minus")
            elif op == "swipe":  # multi-finger touchpad swipes = their desktop shortcuts
                combo = {"up": "super", "down": "Escape", "left": "super+Page_Down",
                         "right": "super+Page_Up", "back": "alt+Left",
                         "forward": "alt+Right"}.get((text or "up").lower())
                if combo is None:
                    return ActionResult(False, f"unknown swipe {text!r}")
                return await self.key(combo)
            else:
                return ActionResult(False, f"unknown action {op!r}")
        except OSError as e:
            return ActionResult(False, f"uinput: {e}", route="swoopr-uinput")
        return ActionResult(True, "", route="swoopr-uinput")

    async def _own_keyboard(self):
        """Swoopr's uinput keyboard (works without compositor extensions); None -> CUL."""
        if os.environ.get("SWOOPR_KEYBOARD", "auto").lower() == "cul":
            return None
        if getattr(self, "_kbd_failed", False):
            return None
        kb = getattr(self, "_kbd", None)
        if kb is not None:
            return kb
        from swoopr.desktop.uinput_keyboard import KeyboardError, UinputKeyboard, layout_ok

        if not await asyncio.to_thread(layout_ok):
            self._kbd_failed = True
            return None
        try:
            self._kbd = await asyncio.to_thread(UinputKeyboard)
        except KeyboardError:
            self._kbd_failed = True
            self._kbd = None
        return self._kbd

    async def _kbd_do(self, fn, *a) -> ActionResult | None:
        from swoopr.desktop.uinput_keyboard import KeyboardError

        t0 = time.perf_counter()
        try:
            await asyncio.to_thread(fn, *a)
        except KeyboardError:
            return None  # e.g. a character the US layout cannot type: let CUL try
        except OSError as e:
            return ActionResult(False, f"uinput keyboard: {e}", route="swoopr-uinput")
        return ActionResult(True, "", route="swoopr-uinput",
                            latency_ms=(time.perf_counter() - t0) * 1000)

    async def type(self, text: str, *, into: str | None = None, observe: bool = False) -> ActionResult:
        if into is None and (kb := await self._own_keyboard()) is not None:
            r = await self._kbd_do(kb.type_text, text)
            if r is not None:
                return r
        r = await self._act("type_text", {"text": text}, element=into, observe=observe)
        if not r.ok and into is not None and (kb := await self._own_keyboard()) is not None:
            # e.g. CUL's text path needs its GNOME Shell extension: do it like a person,
            # click the field, then type with Swoopr's own keyboard.
            c = await self._act("click", {"button": "left", "click_count": 1}, element=into,
                                observe=False)
            if c.ok:
                k = await self._kbd_do(kb.type_text, text)
                if k is not None:
                    return k
        return r

    async def set_value(self, target: str, value: str, *, observe: bool = False) -> ActionResult:
        r = await self._act("set_value", {"value": value}, element=target, observe=observe)
        return r

    async def key(self, combo: str, *, observe: bool = False) -> ActionResult:
        if (kb := await self._own_keyboard()) is not None:
            r = await self._kbd_do(kb.press, combo)
            if r is not None:
                return r
        return await self._act("press_key", {"key": combo}, element=None, observe=observe)

    async def scroll(
        self, target: str | None, dy: int, *, observe: bool = False,
        at: tuple[int, int] | None = None, relative: bool = False,
    ) -> ActionResult:
        """Scroll by ``dy`` pages (positive = down); ``at`` scrolls at a pixel point instead."""
        args: dict[str, Any] = {"direction": "down" if dy >= 0 else "up", "pages": max(1, abs(dy))}
        if at is not None and target is None and not relative and (
            ptr := await self._own_pointer()
        ) is not None:
            return await self._ptr_do(ptr.scroll, int(at[0]), int(at[1]), _notches(dy))
        if at is None and target is None and (ptr := await self._own_pointer()) is not None:
            # No point given: wheel where a person would, the middle of the screen.
            sw, sh = (getattr(self, "_shot", None) or {}).get("screen") or (0, 0)
            if sw and sh:
                return await self._ptr_do(ptr.scroll, sw // 2, sh // 2, _notches(dy))
        if at is not None and target is None:
            args["x"], args["y"] = int(at[0]), int(at[1])
            if relative:
                wid = self._rel_window()
                if wid is None:
                    return ActionResult(False, "relative scroll needs a window screenshot first")
                args["window_id"] = wid
                args["relative"] = True
        return await self._act("scroll", args, element=target, observe=observe)

    # ------------------------------------------------------------------ apps & windows
    async def windows(self) -> list[dict]:
        try:
            p, _, _ = await self._call("list_windows")
        except CulError:
            p = {}
        wins = p.get("windows") or []
        if wins:
            return wins
        from swoopr.desktop import atspi

        return await asyncio.to_thread(atspi.list_toplevels)

    async def launch(self, app: str, *, wait_window: float = 10.0) -> ActionResult:
        from swoopr.desktop import launch as launcher

        async def frame():
            return await self.screenshot(window_only=False, max_width=320)

        return await launcher.launch_and_wait(app, self.windows, wait_window, frame)

    async def open(self, uri: str) -> ActionResult:
        from swoopr.desktop import launch as launcher

        return await asyncio.to_thread(launcher.open_uri, uri)

    def _capture(self):
        """Silent screen-cast capture (approve once, no flash) unless disabled; None = use CUL."""
        mode = os.environ.get("SWOOPR_CAPTURE", "auto").lower()
        if mode == "portal" or (mode == "auto" and os.environ.get("XDG_SESSION_TYPE") != "wayland"):
            return None
        if getattr(self, "_cap", None) is None:
            from swoopr.desktop.capture import ScreencastCapture

            self._cap = ScreencastCapture()
        return self._cap

    @staticmethod
    async def _grab_without_marks(cap, ov, max_width: int, max_s: float = 0.4) -> Image:
        """Swoopr's own marks must never reach the planner: hide them, then wait (locally,
        ~20-50 ms frames) until the stream shows a frame that differs from the one with marks.
        The compositor needs ~0.1 s after the overlay redraw."""
        before = await cap.grab(max_width=max_width)
        async with ov.hidden():
            t0 = time.perf_counter()
            img = await cap.grab(max_width=max_width, fresh_s=0.05)
            while not img.differs(before, tol=0.3) and time.perf_counter() - t0 < max_s:
                img = await cap.grab(max_width=max_width, fresh_s=0.05)
        return img

    async def screenshot(self, *, window_only: bool = True, max_width: int = 1280) -> Image:
        cap = self._capture()
        if cap is not None:
            from swoopr.desktop.capture import CaptureError

            try:
                ov = getattr(self, "overlay", None)
                if ov is not None and ov.marks_visible():
                    img = await self._grab_without_marks(cap, ov, max_width)
                else:
                    img = await cap.grab(max_width=max_width)
                self._shot = {"window_id": None, "origin": (0, 0), "relative": False,
                              "screen": (img.coord_width, img.coord_height)}
                return img
            except CaptureError:
                if os.environ.get("SWOOPR_CAPTURE", "auto").lower() == "screencast":
                    raise
                # fall back to the portal screenshot (may flash) below
        args: dict[str, Any] = {"max_width": max_width, "format": "jpeg", "quality": 80}
        if window_only:
            fw = await self._focused_window()
            if fw and fw.get("window_id") is not None:
                args["window_id"] = fw["window_id"]
                args["raise_window"] = False  # it is already focused: no raise, no 250 ms settle
        else:
            args["full_screen"] = True
        payload, images, _ = await self._call("screenshot", args)
        if not images:
            raise CulError(payload.get("error") or payload.get("message") or "no screenshot returned")
        im = images[0]
        summary = payload.get("screenshot") if isinstance(payload.get("screenshot"), dict) else payload
        cropped = bool(summary.get("cropped_to_window"))
        if cropped:
            origin = None  # CUL does not report a window crop's origin
        elif summary.get("monitor_x") is not None and summary.get("monitor_y") is not None:
            origin = (int(summary["monitor_x"]), int(summary["monitor_y"]))
        else:
            origin = (0, 0)
        w, h = int(summary.get("width", 0)), int(summary.get("height", 0))
        self._shot = {"window_id": args.get("window_id") if cropped else None,
                      "origin": origin, "relative": cropped}
        return Image(
            data=base64.b64decode(im.data),
            width=w,
            height=h,
            mime=getattr(im, "mime_type", None) or "image/jpeg",
            coord_width=int(summary.get("coordinate_width") or w),
            coord_height=int(summary.get("coordinate_height") or h),
            window_relative=cropped,
            origin=origin,
        )

    async def doctor(self) -> dict:
        payload, _, ms = await self._call("doctor")
        payload["_latency_ms"] = ms
        readiness = payload.get("readiness") or {}
        self.ready_blockers = list(readiness.get("blockers") or [])
        return payload
