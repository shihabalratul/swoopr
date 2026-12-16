# ruff: noqa: E501
"""Desktop backends (eyes + hands). Use :func:`get_desktop` to pick one."""

from __future__ import annotations

from swoopr.desktop.base import Desktop, Scope

__all__ = ["Desktop", "Scope", "get_desktop"]


def get_desktop(kind: str = "auto") -> Desktop:
    """Return an *unstarted* Desktop (``await d.start()``). kind: auto | cul | atspi | fake.

    auto: computer-use-linux when its binary is found, else the AT-SPI fallback.
    """
    if kind in ("auto", "cul"):
        from swoopr.desktop.cul import CulDesktop, find_cul_bin

        if find_cul_bin():
            return CulDesktop()
        if kind == "cul":
            raise RuntimeError("computer-use-linux binary not found; set SWOOPR_CUL_BIN")
    if kind in ("auto", "atspi"):
        from swoopr.desktop.atspi import AtspiDesktop

        return AtspiDesktop()
    if kind == "fake":
        from swoopr.desktop.fake import FakeDesktop

        return FakeDesktop()
    raise ValueError(f"unknown desktop kind {kind!r}")
