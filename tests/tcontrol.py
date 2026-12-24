import os, sys, json, time, threading, http.server, shutil
sys.path[:0] = ["stubs", "."]
os.environ.update(DAEMON_CONFIG="cfg51.yaml", DAEMON_ENV=os.path.abspath(".env51"), DAEMON_CHATS="chats51", DAEMON_MEMORY="mem51.json", DAEMON_TOOL_LOG=os.path.abspath("tl51.jsonl"))
for f in ("cfg51.yaml", ".env51", "mem51.json", "tl51.jsonl"):
    if os.path.exists(f): os.remove(f)
shutil.rmtree("chats51", ignore_errors=True)
def ok(c, m=""):
    if not c: print("FAIL", m); sys.exit(1)

# ── a model behind a real HTTP server: SSE, connection kept open ──
SCRIPT, SEEN, CONNS = [], [], set()
class H(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass
    def do_POST(self):
        CONNS.add(self.client_address)
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"]))); SEEN.append(body)
        text = body["messages"][1]["content"][0]["text"]
        out = next((a for want, a in SCRIPT if want in text), "done")
        out = out(text) if callable(out) else out
        self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.send_header("Transfer-Encoding", "chunked"); self.end_headers()
        def chunk(s): self.wfile.write(b"%x\r\n%s\r\n" % (len(s.encode()), s.encode())); self.wfile.flush()
        try:
            for piece in out.replace("\n", "\n\0").split("\0"):
                if piece.startswith("SLEEP"): time.sleep(float(piece.split()[1])); continue
                chunk("data: " + json.dumps({"model": "m", "choices": [{"delta": {"content": piece}}]}) + "\n\n")
            chunk("data: [DONE]\n\n"); self.wfile.write(b"0\r\n\r\n"); self.wfile.flush()
        except OSError: pass
web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H); threading.Thread(target=web.serve_forever, daemon=True).start()

import model_config as mc, server, control, hands, toolguard, announce, ollama
server.conv.client = ollama.Client()
mc.llm.update(base_url=f"http://127.0.0.1:{web.server_port}/v1", api_key="k", model="m")
control._sees = lambda: True
control.reachable = lambda: ""
DID, REPLY = [], []
def laptop(do, timeout=30, **kw):
    if do == "begin": return {"size": [1000, 500], "window": "firefox: Example", "screen": "DP-1", "screens": {"DP-1": ["firefox", "kitty"]}, "apps": ["firefox", "gimp", "files"]}, b"\xff\xd8"
    if do == "look": return {"size": [1000, 500], "window": "firefox: Example", "screens": {"DP-1": ["firefox", "kitty"]}}, b"\xff\xd8"
    if do == "ops":
        if REPLY and not kw.get("ok"): return REPLY.pop(0), b""
        DID.extend((time.monotonic(), hands.words(o)) for o in kw["ops_"])
        return {"done": len(kw["ops_"])}, b""
    DID.append((time.monotonic(), do)); return {}, b""
control.laptop = laptop
C = control.control
what = lambda: [w for _t, w in DID]
def until(fn, t=4, m=""):
    end = time.time() + t
    while time.time() < end:
        if fn(): return
        time.sleep(0.01)
    ok(False, (m, what(), C.view()))
def say(text, step=0.06):                        # words come in one by one, like from the realtime speech-to-text
    ws = text.split()
    for i in range(len(ws)): C.hear(" ".join(ws[: i + 1]), first=i == 0); time.sleep(step)

# ── plain orders ──
R = lambda t: control.reflex(t, {"firefox", "gimp", "files"}, {"kitty"})
ok(R("scroll down a bit") == [{"op": "scroll", "amount": 3}] and R("please scroll up") == [{"op": "scroll", "amount": -6}], R("scroll down a bit"))
ok(R("can you open the firefox app please") == [{"op": "open", "name": "firefox"}] and R("switch to kitty") == [{"op": "focus", "name": "kitty"}], R("switch to kitty"))
ok(R("open the settings of this page") is None and R("open files from yesterday") is None and R("um") is None and R("") == [], "not plain")
ok(R("close this tab")[0]["keys"] == "ctrl+w" and R("go to workspace three")[0]["n"] == 3 and R("next tab")[0]["keys"] == "ctrl+tab", "keys")
ok(control.split_first("open firefox and search for cats") == ("open firefox", True, "search for cats") and control.split_first("and then go") == ("go", False, ""), control.split_first("and then go"))
for t in ("take control of my computer", "Control mode on.", "hey, take control", "control my laptop"): ok(control.START.match(t), t)
for t in ("take control of the situation at work", "what is control mode"): ok(not control.START.match(t), t)
for t in ("control mode off", "stop controlling my computer", "give me back control"): ok(control.END.match(t), t)
for t in ("stop", "wait, stop", "Hold on.", "no stop it", "dur"): ok(control.STOP.match(t), t)
for t in ("stop the timer", "wait for the page and scroll", "no"): ok(not control.STOP.match(t), t)
ok(C.start() == "" and C.on and C.view()["state"] == "listening", C.view())

# ── an order is done while the sentence goes on ──
DID.clear(); SCRIPT[:] = [("search for cats", "key ctrl+l\ntype cats\nkey enter\ndone")]
t0 = time.monotonic(); say("open firefox and search for cats please", 0.12)
until(lambda: "open firefox" in what()); ok(DID[0][0] - t0 < 0.6, ("while you talk", DID[0][0] - t0)); ok("type cats" not in what(), ("nothing is typed early", what()))
out = C.turn("Open Firefox and search for cats, please.")
ok(out and "open firefox" in out["reply"] and out["say"] == "", out)
until(lambda: "key enter" in what()); ok(what()[0] == "open firefox" and what()[-3:] == ["key ctrl+l", "type cats", "key enter"], what())
until(lambda: C.said.over)
ok('Done so far for this:\nopen firefox' in SEEN[-1]["messages"][1]["content"][0]["text"] and SEEN[-1]["messages"][1]["content"][1]["image_url"]["url"].startswith("data:image/jpeg"), SEEN[-1])

# ── actions start before the answer is written, and the connection is used again ──
n = len(CONNS); DID.clear(); SCRIPT[:] = [("two things", "click 100 200 Menu\nSLEEP 0.6\nclick 300 400 Item\ndone")]
t0 = time.monotonic(); C.turn("do the two things here"); until(lambda: len(DID) == 2)
ok(DID[0][0] - t0 < 0.5 and DID[1][0] - DID[0][0] > 0.4, DID); until(lambda: C.said.over); time.sleep(0.1)
SCRIPT[:] = [("another", "click 1 2 Thing\ndone")]; C.turn("now do another one here"); until(lambda: C.said.over); ok(len(CONNS) <= n + 1, ("connections", len(CONNS), n))

# ── coordinates ──
mc.computer.update(live_coords="1000", live_shift="10,-20"); ok(control.to_view({"x": 500, "y": 500}, [1000, 500]) == {"x": 510, "y": 240}, control.to_view({"x": 500, "y": 500}, [1000, 500]))
mc.computer.update(live_coords="auto", live_shift="0,0"); ok(control.to_view({"x": 5000, "y": 3}, [1000, 500]) == {"x": 999, "y": 3}, "inside the picture")

# ── not about the screen: the usual conversation ──
SCRIPT[:] = [("capital of", "chat")]; ok(C.turn("what is the capital of France") is None, "chat")
say("so what is the capital of Peru"); until(lambda: C.said.guess); k = len(SEEN); t0 = time.monotonic()
ok(C.turn("So, what is the capital of Peru?") is None and len(SEEN) == k and time.monotonic() - t0 < 0.3, ("known before you were done", len(SEEN) - k))

# ── stop, by voice and in the middle ──
DID.clear(); SCRIPT[:] = [("long work", "scroll down 1\nSLEEP 5\nclick 1 1 Late")]
C.turn("do the long work over there"); until(lambda: DID); C.hear("stop", first=True); t0 = time.monotonic()
until(lambda: C.state == "listening"); ok(time.monotonic() - t0 < 0.3, "at once"); C.turn("Stop."); time.sleep(0.2); ok("click 1 1 Late" not in what() and C.on, what())
DID.clear(); SCRIPT[:] = [("after that", "click 7 7 Ok\ndone")]; C.turn("go on after that please"); until(lambda: "click 7 7 Ok" in what(), m="works again after a stop")
until(lambda: C.said.over)

# ── what cannot be taken back asks ──
DID.clear(); SCRIPT[:] = [("send it", "click 900 400 Send button\ndone")]
say("okay now send it to him"); time.sleep(0.5); ok(not DID and not C.ask, "not before you are done")
r = C.turn("Okay, now send it to him."); until(lambda: C.ask); ok("Send button" in C.view()["ask"]["text"] and not DID, C.view())
r = C.turn("No."); ok(r["reply"] == "(no)", r); until(lambda: C.said.over); ok(not DID, what())
C.turn("send it now, really"); until(lambda: C.ask); ok(C.turn("yes, go ahead")["reply"] == "(yes)", "yes"); until(lambda: DID); ok(what() == ["click 900 400 Send button"], what())
until(lambda: C.said.over)
ok(not control.control._risk({"op": "click", "what": "Accept all cookies"}) and control.control._risk({"op": "click", "what": "Mesajı gönder"}) and control.control._risk({"op": "key", "keys": "ctrl+enter"}), "risk words")
# the laptop wants a yes (enter in a terminal)
DID.clear(); REPLY[:] = [{"done": 0, "need": "run this in the terminal: ls"}]; SCRIPT[:] = [("run ls", "key enter run\ndone")]
C.turn("run ls in the terminal"); until(lambda: C.ask); C.answer(True); until(lambda: DID); ok(what() == ["key enter run"], what()); until(lambda: C.said.over)
# a blocked key, a click without a name
DID.clear(); SCRIPT[:] = [("not done", "done"), ("lock it", "key super+l"), ]; C.turn("please lock it for me"); until(lambda: C.said.over); ok(not DID and "blocked" in C.said.did[0], C.said.did)

# ── it answers about the screen ──
SCRIPT[:] = [("which page", "say This is the example page.")]; r = C.turn("which page is this one"); ok(r["say"] == "This is the example page.", r)
# ── one order is done once, whatever the model writes ──
def order(text, script, wait=0.5):
    DID.clear(); SCRIPT[:] = script; C.turn(text); until(lambda: C.said.over or len(DID) > 12, 6, text); time.sleep(0.05); return what()
ok(order("go to the next reel", [("next reel", "key down")]) == ["key down"], what())
ok(order("scroll", [("scroll", "scroll down 5")]) == ["scroll down 6"], what())
ok(order("now swipe a bit over there", [("swipe", "scroll down 5\ndone")]) == ["scroll down 5"], what())
ok(order("start the browser for me", [("browser", "open firefox")]) == ["open firefox"], what())
ok(order("press the like button here", [("like", "click 100 100 Like")]) == ["click 100 100 Like"], what())
ok(order("press the heart over there", [("heart", lambda t: "click 100 100 A" if t.count("click") % 2 == 0 else "click 500 100 B")]) and len(what()) <= 4, ("two in turn", what()))
ok(len(order("keep going to the next reel", [("next reel", "key down")])) > 12, what()); C.halt(); time.sleep(0.2)
ok(len(order("scroll down to the comments", [("comments", lambda t: "done" if t.count("scroll down 7") >= 4 else "scroll down 7")])) == 4, what())
ok(order("go down three times please", [("three times", "key down\nkey down\nkey down\ndone")]) == ["key down"] * 3, what())
for t in ("search for mechanical keyboards", "open instagram and go to the reels", "go to the next one", "buy an iphone 17"): ok(not control.AGAIN.search(t), t)
for t in ("keep scrolling", "scroll 5 times", "scroll until you see it", "like every post", "go down three reels", "a few more posts"): ok(control.AGAIN.search(t), t)
# a new order while one is running: the model gets to know what was done, the old one does not go on
DID.clear(); SCRIPT[:] = [("then this", "done"), ("reels part", "click 5 5 Reels\nSLEEP 3\nclick 9 9 Late")]
C.turn("open the reels part there"); until(lambda: DID); C.turn("then this one instead"); until(lambda: C.said.over); time.sleep(0.2)
ok(what() == ["click 5 5 Reels"] and "Reels | (then they said something new)" in SEEN[-1]["messages"][1]["content"][0]["text"], (what(), SEEN[-1]["messages"][1]["content"][0]["text"]))
# ── you take the mouse ──
REPLY[:] = [{"done": 0, "stopped": "mouse"}]; SCRIPT[:] = [("press it", "click 1 1 It\ndone")]; C.turn("now press it for me"); until(lambda: "moved the mouse" in str(C.view()["log"])); ok(C.on and C.state == "listening", C.view())

# ── the whole way: a turn of the chat, and the page's switch ──
from fastapi.testclient import TestClient
w = TestClient(server.app)
def turn(text):
    with w.stream("POST", "/api/say/stream", json={"text": text, "speak": False}) as r: return [json.loads(l) for l in r.iter_lines() if l][-1]
DID.clear(); d = turn("scroll down"); ok(d["type"] == "done" and d["reply"] == "(scroll down 6)" and what() == ["scroll down 6"], d)
SCRIPT[:] = [("hello there", "chat")]; d = turn("hello there my friend"); ok(d["reply"].startswith("reply to: hello there"), d)
d = turn("control mode off"); ok(not C.on and d["reply"] == "Control mode is off.", d); until(lambda: "end" in what())
d = turn("hello again"); ok(d["reply"].startswith("reply to:"), d)
d = turn("take control of my computer"); ok(C.on and "Control mode is on" in d["reply"], d)
ok(w.get("/api/control").json()["on"], "state"); w.post("/api/control", json={"on": False}); ok(not C.on, "switched off")
control.reachable = lambda: "the laptop is offline"; ok(w.post("/api/control", json={"on": True}).json()["missing"] == "the laptop is offline", "why not")
control.reachable = lambda: ""; C.start(); w.post("/api/call/off"); ok(not C.on and C.why == "the call ended", C.view())
C.start(); mc.computer["live_idle_minutes"] = 0.001; until(lambda: not C.on); ok("nothing was said" in C.why, C.why); mc.computer["live_idle_minutes"] = 3
log = open("tl51.jsonl").read(); ok('"control"' in log and "Send button" in log, "logged")
page = open("index.html").read()
for s in ("ctl-btn", "/api/control", "ctlPoll"): ok(s in page, s)
print("control ok")

# ── a picture over the agent's connection (satellite.py), and an old text-only answer ──
import importlib, base64, satellite, asyncio
mc.satellite.update(enabled=True, token="t" * 20)
importlib.util.find_spec("control")
with w.websocket_connect("/ws/satellite", headers={"Authorization": "Bearer " + "t" * 20}) as ws:
    ws.send_json({"type": "hello", "name": "lap", "tools": ["screen_hands", "screen_input"]}); time.sleep(0.2)
    got = {}
    th = threading.Thread(target=lambda: got.update(a=satellite.hub.call_data("screen_hands", {"do": "look"}), b=satellite.hub.call("x", {}))); th.start()
    m = ws.receive_json(); ok(m["tool"] == "screen_hands" and m["args"] == {"do": "look"}, m)
    ws.send_json({"type": "result", "id": m["id"], "output": "{}", "data": base64.b64encode(b"\xff\xd8pic").decode()})
    m = ws.receive_json(); ws.send_json({"type": "result", "id": m["id"], "output": "plain"}); th.join(3)
    ok(got == {"a": ("{}", b"\xff\xd8pic"), "b": "plain"}, got)
# ── the realtime words reach the hands, only from the page's call ──
import live_stt
heard = []; C.hear = lambda text, first=False, who=None: heard.append((text, first)); C.on = True
r = live_stt.Relay(None); r.begin(1); r.told_hands("scroll"); ok(not heard, "phone calls do not control the laptop")
r.hands = True; r.told_hands("scroll"); r.told_hands("scroll down"); r.begin(2); r.told_hands("stop"); ok(heard == [("scroll", True), ("scroll down", False), ("stop", True)], heard)
C.on = False
print("connections ok")
