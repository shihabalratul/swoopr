"""Make the distro's PyGObject (``gi``) importable from an isolated venv / uv tool env.

PyGObject has no wheels; the system package lives in the system interpreter's site dirs.
We append ONLY the directory that contains ``gi`` and only when the Python minor version
matches (``_gi*.so`` is ABI-specific).
"""

from __future__ import annotations

import glob
import importlib.util
import sys


def candidate_dirs(version: tuple[int, int] | None = None) -> list[str]:
    major, minor = version or sys.version_info[:2]
    pats = [
        "/usr/lib/python3/dist-packages",  # Debian/Ubuntu
        f"/usr/lib/python{major}.{minor}/site-packages",  # Arch
        f"/usr/lib64/python{major}.{minor}/site-packages",  # Fedora/openSUSE
        f"/usr/lib/python{major}.{minor}/dist-packages",
        f"/usr/local/lib/python{major}.{minor}/dist-packages",
    ]
    out: list[str] = []
    for p in pats:
        out.extend(glob.glob(p))
    return out


def ensure_gi(dirs: list[str] | None = None) -> str | None:
    """Return the dir added to sys.path, "" if gi already importable, None if not found."""
    if importlib.util.find_spec("gi") is not None:
        return ""
    import os

    for d in dirs if dirs is not None else candidate_dirs():
        if os.path.isdir(os.path.join(d, "gi")):
            sys.path.append(d)
            if importlib.util.find_spec("gi") is not None:
                return d
            sys.path.remove(d)
    return None
