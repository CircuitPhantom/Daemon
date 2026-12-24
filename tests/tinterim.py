import os, sys, json, shutil
sys.path[:0] = ["stubs", "."]
os.environ.update(DAEMON_CONFIG="cfg32.yaml", DAEMON_CHATS="chats32", DAEMON_MEMORY="mem32.json", DAEMON_REMINDERS="rem32.json")
for f in ("cfg32.yaml", "mem32.json", "rem32.json"):
    if os.path.exists(f): os.remove(f)
shutil.rmtree("chats32", ignore_errors=True)
os.makedirs("sound", exist_ok=True)
def ok(c, m=""):
    if not c: print("FAIL", m); sys.exit(1)
from fastapi.testclient import TestClient
import server, ollama
server.conv.client = ollama.Client()
with TestClient(server.app) as c:
    with c.stream("POST", "/api/say/stream", json={"text": "remember: I like tea", "speak": False}) as r:
        ev = [json.loads(l) for l in r.iter_lines() if l]
    kinds = [e["type"] for e in ev]
    pre = "".join(e["text"] for e in ev[:kinds.index("reset")] if e["type"] == "delta").strip()
    tool = next(e for e in ev if e["type"] == "tool")
    ok(pre and tool.get("before") == pre, ("the text before the tools comes with the tool", pre, tool))
    cur = c.get("/api/chats/current").json()["chat"]["turns"][-1]
    ok(cur["tools"][0].get("before") == pre and cur["reply"] == "Got it.", cur)
page = open("index.html").read()
ok("bubble ai interim" in page and "t.before" in page, "the page shows it")
print("interim ok")
