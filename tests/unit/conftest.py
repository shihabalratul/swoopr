import pytest


@pytest.fixture(autouse=True)
def _no_live_capture(monkeypatch):
    """Unit tests never start the real screen-cast helper (it would ask to share the screen)."""
    monkeypatch.setenv("SWOOPR_CAPTURE", "portal")


@pytest.fixture(autouse=True)
def _no_live_uinput(monkeypatch):
    """Unit tests never create real uinput devices."""
    monkeypatch.setenv("SWOOPR_KEYBOARD", "cul")
    monkeypatch.setenv("SWOOPR_POINTER", "cul")


@pytest.fixture(autouse=True)
def _no_live_overlay(monkeypatch):
    """Unit tests never put the on-screen layer up on the real desktop."""
    monkeypatch.setenv("SWOOPR_OVERLAY", "0")
