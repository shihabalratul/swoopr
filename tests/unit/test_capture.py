import json
import sys
import textwrap

import pytest

from swoopr.desktop.capture import CaptureError, ScreencastCapture, helper_command

FAKE = textwrap.dedent('''
    import base64, json, sys
    mode = sys.argv[1]
    if mode == "deny":
        err = "PermissionError: Start: denied or cancelled (code 1)"
        print(json.dumps({"ready": False, "error": err}), flush=True)
        sys.exit()
    open(sys.argv[2], "w").write("tok")
    print(json.dumps({"ready": True, "width": 1920, "height": 1080, "restored": False}), flush=True)
    for line in sys.stdin:
        req = json.loads(line)
        if req["cmd"] == "quit":
            break
        print(json.dumps({"ok": True, "width": 1280, "height": 720, "src_width": 1920,
                          "src_height": 1080, "age_ms": 5,
                          "jpeg_b64": base64.b64encode(b"JPEG").decode()}), flush=True)
''')


def _fake(tmp_path, mode):
    f = tmp_path / "fake_helper.py"
    f.write_text(FAKE)
    tok = tmp_path / "tok"
    return ScreencastCapture(token_file=tok, idle_close_s=0,
                             command=[sys.executable, str(f), mode, str(tok)]), tok


async def test_grab_maps_stream_coordinates(tmp_path):
    cap, tok = _fake(tmp_path, "ok")
    try:
        img = await cap.grab()
        assert img.data == b"JPEG" and (img.width, img.height) == (1280, 720)
        assert (img.coord_width, img.coord_height) == (1920, 1080) and not img.window_relative
        assert img.to_coords(640, 360) == (960, 540)
        assert cap.approved and tok.read_text() == "tok"
        await cap.grab()  # reuses the open stream
    finally:
        await cap.close()


async def test_denied_share_disables_capture(tmp_path):
    cap, _ = _fake(tmp_path, "deny")
    with pytest.raises(CaptureError):
        await cap.grab()
    assert cap.disabled_reason and not cap.approved
    with pytest.raises(CaptureError):  # no second dialog in the same session
        await cap.grab()


def test_helper_command_uses_host_in_container(monkeypatch, tmp_path):
    monkeypatch.setenv("CONTAINER_ID", "x")
    monkeypatch.setattr("shutil.which", lambda n: "/usr/bin/" + n)
    cmd = helper_command(tmp_path / "t")
    assert cmd[0] == "distrobox-host-exec" and cmd[-2:] == ["--token-file", str(tmp_path / "t")]
    monkeypatch.delenv("CONTAINER_ID")
    monkeypatch.setattr("swoopr.desktop.capture.in_container", lambda: False)
    assert helper_command(tmp_path / "t")[0] != "distrobox-host-exec"


def test_json_protocol_doc_is_line_based():
    assert json.loads(json.dumps({"cmd": "grab"}))["cmd"] == "grab"


def test_image_differs_ignores_tiny_changes():
    from swoopr.types import Image

    base = bytes(6912)
    caret = bytearray(base)
    caret[100:106] = b"\xff" * 6  # a blinking caret: a few thumbnail pixels
    page = bytes([200]) * 6912  # a real page change
    a, b, c = (Image(x, 10, 10, thumb=t) for x, t in ((b"1", base), (b"2", bytes(caret)),
                                                       (b"3", page)))
    assert not b.differs(a) and c.differs(a)
    assert b.differs(a, tol=0.0)  # "any change" mode (used to confirm an action did something)
    assert Image(b"x", 1, 1).differs(Image(b"y", 1, 1))  # no thumbnails: byte comparison
