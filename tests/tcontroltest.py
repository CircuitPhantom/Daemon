import os, sys, random
sys.path[:0] = ["stubs", "."]
os.environ.update(DAEMON_CONFIG="cfg52.yaml")
import control_test as t, control, hands, model_config as mc
jpg, size, targets = t.screen(random.Random(1)); assert size == (1280, 720) and len(targets) > 15 and jpg[:2] == b"\xff\xd8"
class Fake:
    def lines(self, body, stopped):
        name = body["messages"][1]["content"][0]["text"].split("Click the ")[1].split(".\"")[0]
        x, y, w, h = next(b for n, b in targets if n == name); yield f"click {x + w / 2 + 40:.0f} {y + h / 2:.0f} it"; yield "done"
rows = []
for n, b in targets:
    f, x, y = t.one(Fake(), control, hands, "m", "pixels", jpg, size, n); rows.append((f, x, y, b))
r = t.report("x", rows, len(rows)); assert abs(r["dx"] - 40) < 1 and r["fixed"] == len(rows) > r["hit"], r
print("control_test ok")
