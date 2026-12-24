"""Half an emoji in a stream must not cut the reply off."""
import os, sys, json, shutil, threading
sys.path[:0] = ["stubs", "."]
D = os.path.abspath("d70"); shutil.rmtree(D, ignore_errors=True); os.makedirs(D); os.makedirs("sound", exist_ok=True)
os.environ.update(DAEMON_CONFIG=D + "/c.yaml", DAEMON_ENV=D + "/.env", DAEMON_CHATS=D + "/ch", DAEMON_MEMORY=D + "/m.json", DAEMON_REMINDERS=D + "/r.json", DAEMON_TRIGGERS=D + "/t.json")
from http.server import BaseHTTPRequestHandler, HTTPServer
import server, llm, model_config as mc
from fastapi.testclient import TestClient
def ok(c, m=""):
    if not c: print("FAIL", m); sys.exit(1)
PARTS = []
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"])); self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.end_headers()
        for p in PARTS: self.wfile.write(b"data: " + json.dumps({"choices": [{"delta": {"content": p}}]}).encode() + b"\n\n")
        self.wfile.write(b'data: {"choices": [{"delta": {}, "finish_reason": "stop"}]}\n\ndata: [DONE]\n\n')
s = HTTPServer(("127.0.0.1", 0), H); threading.Thread(target=s.serve_forever, daemon=True).start()
mc.llm.update(base_url=f"http://127.0.0.1:{s.server_port}/v1", api_key="k", model="m")
c = TestClient(server.app)
def go(parts):
    PARTS[:] = parts
    with c.stream("POST", "/api/say/stream", json={"text": "hi", "speak": True}) as r: return [json.loads(x) for x in r.iter_lines() if x]
ev = go(["Nice ", "\ud83d", "\ude00", " to see you."]); ok(ev[-1]["type"] == "done" and ev[-1]["reply"] == "Nice \U0001f600 to see you." and any(e["type"] == "audio" for e in ev), ev[-1])
ev = go(["Lone \ud83d", " half."]); ok(ev[-1]["type"] == "done" and "half." in ev[-1]["reply"], ev[-1])
ok(c.get("/api/chats/current").json()["chat"]["turns"][-2]["reply"].startswith("Nice \U0001f600"), "saved")
ok(b"skipped" in server.conv._line({"type": "x", ("a",): 1}) and server.conv._line({"a": "\ud83d"}), "never breaks")
print("ALL OK")
