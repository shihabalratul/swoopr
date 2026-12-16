"""Stand-in for overlay_app.py speaking the same JSON-line protocol (no GTK): uses the real Scene.
Writes every received command to the file named by argv[1] so tests can inspect them."""
import json
import sys
import time

from swoopr.ui.scene import Scene

log = open(sys.argv[1], "a")  # noqa: SIM115 - lives as long as the process
scene = Scene()
print(json.dumps({"ready": True, "width": 1920, "height": 1080, "x": 0, "y": 0}), flush=True)
for line in sys.stdin:
    cmd = json.loads(line)
    log.write(line)
    log.flush()
    if cmd.get("cmd") == "quit":
        break
    try:
        r = scene.apply(cmd, time.monotonic())
    except ValueError as e:
        r = {"ok": False, "error": str(e)}
    r["rid"] = cmd.get("rid")
    print(json.dumps(r), flush=True)
