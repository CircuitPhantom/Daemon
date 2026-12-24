import os, sys, json, threading, asyncio, base64, time
sys.path[:0] = ["stubs", "."]
os.environ.update(DAEMON_CONFIG="cfg36.yaml", DAEMON_ENV=os.path.abspath(".env36"), DAEMON_CHATS="chats36", DAEMON_MEMORY="mem36.json")
for f in ("cfg36.yaml", ".env36", "mem36.json"):
    if os.path.exists(f): os.remove(f)
def ok(c, m=""):
    if not c: print("FAIL", m); sys.exit(1)
import websockets

# ---- a fake Scribe realtime session ----
SEEN = {"headers": None, "path": None, "chunks": 0, "bytes": 0, "conns": 0}
async def scribe(ws):
    SEEN["conns"] += 1
    req = getattr(ws, "request", None)
    SEEN["headers"] = dict(req.headers) if req else dict(ws.request_headers)
    SEEN["path"] = req.path if req else ws.path
    await ws.send(json.dumps({"message_type": "session_started", "session_id": "x", "config": {}}))
    heard = 0
    async for raw in ws:
        m = json.loads(raw)
        if m.get("message_type") != "input_audio_chunk":
            continue
        SEEN["chunks"] += 1
        SEEN["bytes"] += len(base64.b64decode(m["audio_base_64"]))
        heard += 1
        if m.get("commit"):
            text = "What is the weather tomorrow?" if heard > 2 else ""
            await ws.send(json.dumps({"message_type": "committed_transcript", "text": text}))
            await ws.send(json.dumps({"message_type": "committed_transcript_with_timestamps", "text": text, "words": []}))
            heard = 0
        else:
            await ws.send(json.dumps({"message_type": "partial_transcript", "text": "What is the weather" if heard > 1 else "What"}))
PORT = []
def serve():
    async def main():
        async with websockets.serve(scribe, "127.0.0.1", 0) as srv:
            PORT.append(list(srv.sockets)[0].getsockname()[1])
            await asyncio.Future()
    asyncio.run(main())
threading.Thread(target=serve, daemon=True).start()
while not PORT: time.sleep(0.05)

import model_config as mc, server, live_stt, ollama
server.conv.client = ollama.Client()
from fastapi.testclient import TestClient
c = TestClient(server.app)

# ---- not set up: the page is told, and the call works as before ----
ok(c.get("/api/live/stt").json() == {"realtime": False, "service": "", "model": ""}, "off by default")
with c.websocket_connect("/ws/live-stt") as w:
    ok(w.receive_json()["type"] == "error", "not set up")

# ---- set up: the key of a section on the same service ----
mc.live_voice.update(realtime_model="elevenlabs/scribe-v3-live", realtime_url=f"ws://127.0.0.1:{PORT[0]}/api/alpha/realtime")
ok(not live_stt.enabled(), "no key yet")
mc.llm.update(base_url=f"http://127.0.0.1:{PORT[0]}/api/v1", api_key="sk-or-test")
ok(live_stt.enabled() and c.get("/api/live/stt").json()["realtime"], "key from llm (same host)")
mc.stt_cloud["language"] = "en"

with c.websocket_connect("/ws/live-stt") as w:
    ok(w.receive_json() == {"type": "ready"}, "ready")
    ok({k.lower(): v for k, v in SEEN["headers"].items()}.get("authorization") == "Bearer sk-or-test", SEEN["headers"])
    p = SEEN["path"]
    ok("model=elevenlabs%2Fscribe-v3-live" in p and "language_code=en" in p and "audio_format=pcm_16000" in p and "commit_strategy=manual" in p, p)
    w.send_text(json.dumps({"type": "start", "utt": 1}))
    for _ in range(3):
        w.send_bytes(bytes(3200))
    parts = [w.receive_json() for _ in range(3)]
    ok(parts[-1] == {"type": "partial", "utt": 1, "text": "What is the weather"}, parts)
    w.send_text(json.dumps({"type": "commit", "utt": 1}))
    fin = w.receive_json()
    ok(fin["type"] == "final" and fin["utt"] == 1 and fin["text"] == "What is the weather tomorrow?" and fin["id"], fin)
    ok(SEEN["bytes"] == 3 * 3200 + 3200, SEEN["bytes"])
    w.send_bytes(bytes(70000))                               # a frame that is too large is dropped
    w.send_text(json.dumps({"type": "start", "utt": 2}))
    w.send_text(json.dumps({"type": "commit", "utt": 2}))
    fin2 = w.receive_json()
    ok(fin2["type"] == "final" and fin2["utt"] == 2 and fin2["text"] == "", fin2)

# ---- the final text becomes the turn, without an upload ----
TURNS = []
real = server.conv.turn_job
def spy(text, speak, emit, cancel, audio=None, lang="", **kw):
    TURNS.append((text, audio is not None, speak))
    emit({"type": "done", "user": text, "reply": "", "thinking": "", "tools": [], "rev": 0})
server.conv.turn_job = spy
with c.stream("POST", "/talk/stream?lang=en&final=" + fin["id"], content=b"", headers={"Content-Type": "application/octet-stream"}) as r:
    list(r.iter_lines())
ok(TURNS[-1] == ("What is the weather tomorrow?", False, True), TURNS)
with c.stream("POST", "/talk/stream?lang=en&final=" + fin["id"], content=b"", headers={"Content-Type": "application/octet-stream"}) as r:
    lines = [json.loads(l) for l in r.iter_lines() if l]
ok(len(TURNS) == 1 and lines[-1]["type"] == "done" and lines[-1]["user"] == "", ("used once; an empty upload is no turn", lines))
server.conv.turn_job = real

# ---- the pause check on words the page already has ----
mc.live_voice["peeks_per_minute"] = 1000
d = c.post("/api/live/judge", json={"text": "So yesterday I was working on my station and"}).json()
ok(d["complete"] is False and d["text"].endswith("and"), d)
ok(c.post("/api/live/judge", json={"text": "  "}).json() == {"skip": "no words"}, "no words")

# ---- the upstream refuses: the page hears it ----
mc.live_voice.update(realtime_url="ws://127.0.0.1:1/nowhere", realtime_api_key="sk-or-own")
with c.websocket_connect("/ws/live-stt") as w:
    e = w.receive_json()
    ok(e["type"] == "error" and "unavailable" in e["message"], e)
page = open("index.html").read()
for s in ("/ws/live-stt", "rtFinal(1500)", "&final=", "/api/live/judge", "rtStart(rec)"):
    ok(s in page, s)
print("live stt ok")
