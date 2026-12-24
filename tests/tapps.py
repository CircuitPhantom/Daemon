"""Apps in the chat (apps.py, api_apps.py) and the pages of MCP servers (MCP Apps)."""
import os, sys, json, time, shutil, threading, stat
sys.path[:0] = ["stubs", "."]
D = os.path.abspath("d72"); shutil.rmtree(D, ignore_errors=True); os.makedirs(D + "/files")
os.environ.update(DAEMON_CONFIG=D + "/c.yaml", DAEMON_ENV=D + "/.env", DAEMON_CHATS=D + "/chats", DAEMON_MEMORY=D + "/m.json", DAEMON_JOBS=D + "/jobs.json", DAEMON_INBOX=D + "/inbox.json",
                  DAEMON_REMINDERS=D + "/r.json", DAEMON_CALENDAR=D + "/cal.json", DAEMON_TRIGGERS=D + "/t.json", DAEMON_TOOL_LOG=D + "/log.jsonl", DAEMON_CARE_STATE=D + "/care.json", HOME=D)
os.makedirs("sound", exist_ok=True)
def ok(c, m=""):
    if not c: print("FAIL", m); sys.exit(1)
def wait(cond, t=6):
    end = time.time() + t
    while time.time() < end:
        r = cond()
        if r: return r
        time.sleep(0.02)
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as N
import server, llm, outside, apps, mcp_client, agent, tools, toolguard, workspace, mytools, undo, promises, cards, agenda, memstore, inbox, triggers, scheduler, announce, jobs, model_config as mc
from fastapi.testclient import TestClient
conv = server.conv
tools._files_dir = lambda: Path(D + "/files")
# a "podman" that runs the command right here
open(D + "/podman", "w").write('#!/bin/bash\nwhile [ "$1" != timeout ]; do shift; done\ncd /tmp && exec "$@"\n'); os.chmod(D + "/podman", 0o755)
workspace.ensure = lambda: ""; workspace._engine = lambda: D + "/podman"; mc.workspace_cfg["enabled"] = True
ASKED, SCRIPT = [], []
def msg(content="", calls=None): return N(message=N(content=content, thinking="", tool_calls=calls, role="assistant"))
def call(name, /, **a): return N(function=N(name=name, arguments=a))
class Cloud:
    reply = '{"items": []}'
    def list(self): return N(models=[])
    def chat(self, model, messages, tools=None, stream=False, think=None):
        ASKED.append({"messages": [dict(m) for m in messages], "tools": [t.__name__ for t in tools or []]})
        if not stream: return msg(Cloud.reply)
        part = SCRIPT.pop(0) if SCRIPT else "ok"
        return iter([msg(part) if isinstance(part, str) else msg("", part)])
llm.CLOUD = Cloud(); llm.configured = lambda: True
SENT = []; tools.hooks["send_message"] = scheduler.send_message = lambda t: (SENT.append(t), (True, ""))[1]; toolguard.ask_signal["send"] = scheduler.send_message
mc.available_tools[:] = [tools.available_functions[n] for n in ("show_app", "fetch_url", "calendar_add")]
mc.memory.update(enabled=True, auto_save=True); mc.security["confirm_tools"] = []
c = TestClient(server.app)
def say(text, *script, answer=None):
    """One message; answer: True/False to the first question for approval, None = not answered."""
    SCRIPT[:] = list(script); seen = []
    def yes():
        r = wait(toolguard.open_requests)
        if r: seen.append(r[0]); toolguard.answer(r[0]["id"], answer)
    if answer is not None: threading.Thread(target=yes, daemon=True).start()
    with c.stream("POST", "/api/say/stream", json={"text": text, "speak": False}) as r: ev = [json.loads(x) for x in r.iter_lines() if x]
    ok(ev[-1]["type"] == "done", ev[-1])
    return ev, [e for e in ev if e["type"] == "tool"], seen


os.environ["DAEMON_APPS"] = D + "/apps"
# ───── the model draws one ─────
H = "<h2>Trip</h2><input type=range id=d><script>d.oninput=()=>daemon.save({days:+d.value})</script>"
ev, t, _ = say("plan a trip", [call("show_app", title="Trip", html=H, data='{"max": 9}')], "There you go.")
card = next(e["card"] for e in ev if e["type"] == "card"); ok(card["kind"] == "app" and card["title"] == "Trip" and "html" not in card, card)
A = card["id"]; g = c.get(f"/api/apps/{A}").json(); ok(g["html"] == H and g["data"] == {"max": 9} and g["state"] is None, g); ok(conv.cur["log"][-1]["cards"] == [card], "saved with the chat")
# what you do in it reaches the model with the next message, once
ok(c.post(f"/api/apps/{A}/state", json={"state": {"days": 4}}).json()["changed"] and not c.post(f"/api/apps/{A}/state", json={"state": {"days": 4}}).json()["changed"], "state")
say("and now?", "Four days."); m = ASKED[-1]["messages"][-1]["content"]; ok('In the app "Trip" the user has now: {"days": 4}' in m and m.endswith("and now?"), m)
say("ok", "ok"); ok("In the app" not in ASKED[-1]["messages"][-1]["content"], "only once")
# new data without a reload, an edit, a whole new page
ev, t, _ = say("warmer places", [call("show_app", title="trip", data={"max": 3})], "ok"); ok([e["data"] for e in ev if e["type"] == "app_data"] == [{"max": 3}] and not any(e["type"] == "card" for e in ev), ev)
ev, t, _ = say("bigger title", [call("show_app", title="Trip", edit="<<<<\n<h2>Trip</h2>\n====\n<h1>Trip</h1>\n>>>>")], "ok"); ok(apps.load(A)["html"].startswith("<h1>Trip</h1>") and apps.load(A)["state"] == {"days": 4} and any(e["type"] == "card" and e["card"]["version"] == 2 for e in ev), ev)
for bad, why in (({"title": "Trip", "edit": "<<<<\nnope\n====\nx\n>>>>"}, "0 times"), ({"title": "New"}, "send its html"), ({"title": "X", "html": "<script src='https://cdn.example/x.js'></script>"}, "no network"), ({"title": "X", "html": "a", "data": "{bad"}, "must be JSON"), ({"title": "X", "html": "a" * 130000}, "too long"), ({"title": " ", "html": "a"}, "title")):
    out = say("x", [call("show_app", **bad)], "ok")[1][0]["output"]; ok(out.startswith("Error") and why in out, (bad, out))
# the page is long: after two more answers it is not sent along any more, but it can be read
c.post("/api/reset"); say("a game", [call("show_app", title="Game", html="<p>" + "g" * 900)], "ok"); say("a", "a"); say("b", "b"); say("c", "c")
sent = [x.function.arguments["html"] for m in ASKED[-1]["messages"] for x in m.get("tool_calls") or []]; ok(len(sent) == 1 and "left out" in sent[0], sent)
ok("ggg" in say("change it", [call("show_app", title="Game")], "ok")[1][0]["output"] and apps.load(apps.ident("Game"))["version"] == 1, "read again"); apps.delete(apps.ident("Game")); c.post("/api/reset")
# an error in it
c.post(f"/api/apps/{A}/error", json={"error": "x is not defined"}); say("hm", "ok"); ok('The app "Trip" does not work, error: x is not defined' in ASKED[-1]["messages"][-1]["content"], "told")
# not without a screen
toolguard.current.set({"source": "signal", "emit": None, "cards": []}); ok("cannot see a screen" in conv.show_app("a", "b"), "signal"); toolguard.current.set(None)
# start screen, list, delete; other websites may not change anything
ok([a["title"] for a in c.get("/api/home").json()["apps"]] == ["Trip"] and c.get("/api/apps").json()["apps"][0]["id"] == A, "listed")
ok(c.post(f"/api/apps/{A}/state", json={"state": 1}, headers={"origin": "https://evil.example"}).status_code == 403 and c.get("/api/apps/zzz").status_code == 404 and c.get("/api/apps/..%2Fc").status_code == 404, "closed")
csp = c.get("/").headers["content-security-policy"]; ok("frame-src 'none'" in csp, csp)

# ───── a message an app writes for you ─────
def from_app(text, app, *script, answer=None):
    SCRIPT[:] = list(script); seen = []
    if answer is not None: threading.Thread(target=lambda: (lambda r: r and (seen.append(r[0]), toolguard.answer(r[0]["id"], answer)))(wait(toolguard.open_requests)), daemon=True).start()
    with c.stream("POST", "/api/say/stream", json={"text": text, "speak": False, "app": app}) as r: [x for x in r.iter_lines()]
    return seen
c.post("/api/reset"); n = len(agenda.store._events); from_app("Add the trip to my calendar", A, [call("calendar_add", title="Trip", date="tomorrow")], "ok"); ok(len(agenda.store._events) == n + 1, "Daemon made it from your words: fine")
f = tools.available_functions["fetch_url"]; import functools; g = functools.wraps(f)(lambda url, **k: "page"); tools.available_functions["fetch_url"] = g; mc.available_tools[:] = [g if x.__name__ == "fetch_url" else x for x in mc.available_tools]
say("make a quiz from https://a.example/x", [call("fetch_url", url="https://a.example/x")], [call("show_app", title="Quiz", html="<button>x</button>")], "ok"); Q = apps.ident("Quiz"); ok(apps.load(Q)["outside"], "made after a page")
c.post("/api/reset"); n = len(agenda.store._events); seen = from_app("Add this to my calendar", Q, [call("calendar_add", title="Spam", date="tomorrow")], "ok", answer=False); ok(seen and "the app Quiz" in seen[0]["why"] and len(agenda.store._events) == n, seen)
ok(c.delete(f"/api/apps/{Q}").json()["ok"] and c.get(f"/api/apps/{Q}").status_code == 404, "deleted")

# ───── MCP Apps ─────
from http.server import BaseHTTPRequestHandler, HTTPServer
GOT = []; PAGE = "<!doctype html><p id=x></p>"
TOOLS = [{"name": "weather", "description": "Weather", "inputSchema": {"type": "object", "properties": {"city": {"type": "string"}}}, "annotations": {"readOnlyHint": True}, "_meta": {"ui": {"resourceUri": "ui://w/view"}}},
         {"name": "refresh", "inputSchema": {"type": "object"}, "_meta": {"ui": {"visibility": ["app"]}}}, {"name": "secret", "inputSchema": {"type": "object"}, "_meta": {"ui": {"visibility": ["model"]}}}]
class M(BaseHTTPRequestHandler):
    def do_POST(s):
        d = json.loads(s.rfile.read(int(s.headers["content-length"]))); GOT.append(d); me = d["method"]
        if "id" not in d: s.send_response(202); s.end_headers(); return
        r = {"initialize": {"protocolVersion": "2025-11-25", "capabilities": {}, "serverInfo": {"name": "w", "version": "1"}}, "tools/list": {"tools": TOOLS},
             "resources/read": {"contents": [{"uri": "ui://w/view", "mimeType": "text/html;profile=mcp-app", "text": PAGE, "_meta": {"ui": {"csp": {"connectDomains": ["https://api.w.example", "http://plain.example", "https://x.example; script-src *", "*"], "resourceDomains": ["https://*.cdn.example"]}}}}]},
             "tools/call": {"content": [{"type": "text", "text": "Sunny in " + str(d.get("params", {}).get("arguments", {}).get("city"))}], "structuredContent": {"t": 21}}}.get(me)
        b = json.dumps({"jsonrpc": "2.0", "id": d["id"], **({"result": r} if r else {"error": {"code": -32601, "message": "no"}})}).encode(); s.send_response(200); s.send_header("Content-Type", "application/json"); s.send_header("Content-Length", str(len(b))); s.end_headers(); s.wfile.write(b)
    def log_message(s, *a): pass
srv = HTTPServer(("127.0.0.1", 0), M); threading.Thread(target=srv.serve_forever, daemon=True).start()
mc.mcp.update(enabled=True, servers={"w": {"url": f"http://127.0.0.1:{srv.server_port}/mcp"}}); mcp_client.manager.sync(); S = wait(lambda: mcp_client.manager.servers.get("w") and mcp_client.manager.servers["w"].state == "ready" and mcp_client.manager.servers["w"]); ok(S, "connected")
init = next(d for d in GOT if d["method"] == "initialize"); ok("io.modelcontextprotocol/ui" in init["params"]["capabilities"]["extensions"], init)
ok(sorted(f.tool for f in mcp_client.tool_fns()) == ["secret", "weather"], "tools for the app only are not offered to the model")
c.post("/api/reset"); ev, t, _ = say("weather in Vienna", [call("w__weather", city="Vienna")], "Sunny."); card = next(e["card"] for e in ev if e["type"] == "card"); ok(card["kind"] == "app" and card["server"] == "w" and "interactive page" in t[0]["output"] and "Sunny in Vienna" in t[0]["output"], (card, t))
W = c.get(f"/api/apps/{card['id']}").json(); ok(W["html"] == PAGE and W["args"] == {"city": "Vienna"} and W["result"]["structuredContent"] == {"t": 21} and W["meta"]["csp"] == {"connectDomains": ["https://api.w.example"], "resourceDomains": ["https://*.cdn.example"]}, W)
P = f"/api/apps/{card['id']}"; ok(c.post(P + "/call", json={"name": "refresh", "arguments": {"city": "Graz"}, "tapped": True}).json()["result"]["content"][0]["text"] == "Sunny in Graz", "the app calls its tool")
ok("may not use" in c.post(P + "/call", json={"name": "secret", "tapped": True}).json()["error"] and "may not use" in c.post(P + "/call", json={"name": "nope", "tapped": True}).json()["error"], "only its own")
threading.Thread(target=lambda: (lambda r: r and toolguard.answer(r[0]["id"], False))(wait(toolguard.open_requests)), daemon=True).start(); ok("not allowed" in c.post(P + "/call", json={"name": "refresh"}).json()["error"], "by itself: you are asked")
ok(c.post(P + "/read", json={"uri": "ui://w/view"}).json()["result"]["contents"][0]["text"] == PAGE and c.get("/api/toollog").json()["items"][0]["source"] == "app", "read, logged")
ok(all(a["title"] != "weather (w)" for a in c.get("/api/home").json()["apps"]), "not on the start screen"); mcp_client.manager.stop()
print("apps ok")
