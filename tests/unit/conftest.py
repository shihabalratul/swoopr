import pytest


@pytest.fixture(autouse=True)
def _no_live_capture(monkeypatch):
    """Unit tests never start the real screen-cast helper (it would ask to share the screen)."""
    monkeypatch.setenv("SWOOPR_CAPTURE", "portal")
