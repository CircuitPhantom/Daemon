"""Realtime speech-to-text straight from ElevenLabs: address and key, silence between sentences, OpenRouter as the backup, the turn guess."""
import os, sys, json, threading, asyncio, base64, time
sys.path[:0] = ["stubs", "."]
os.environ.update(DAEMON_CONFIG="cfg61.yaml", DAEMON_ENV=os.path.abspath(".env61"), DAEMON_CHATS="chats61", DAEMON_MEMORY="mem61.json")
for f in ("cfg61.yaml", ".env61", "mem61.json"):
    if os.path.exists(f): os.remove(f)
def ok(c, m=""):
    if not c: print("FAIL", m); sys.exit(1)
import websockets

MODE = {"eleven": "ok"}
LOG = []                                     # (service, path, headers) of each connection
GOT = {"eleven": 0, "router": 0}             # bytes of audio
def fake(name):
    async def h(ws):
        req = getattr(ws, "request", None)
        LOG.append((name, req.path if req else ws.path, {k.lower(): v for k, v in dict(req.headers if req else ws.request_headers).items()}))
        await ws.send(json.dumps({"message_type": "session_started"}))
        n = 0
        async for raw in ws:
            m = json.loads(raw); a = base64.b64decode(m["audio_base_64"]); GOT[name] += len(a)
            mode = MODE.get(name, "ok")
            loud = any(a)
            n += loud
            if name == "eleven" and mode == "quota" and loud:
                await ws.send(json.dumps({"message_type": "quota_exceeded", "error": "You have no credits left"})); await ws.close(); return
            if name == "eleven" and mode == "terms" and loud:
                await ws.send(json.dumps({"message_type": "unaccepted_terms"})); return
            if m.get("commit"):
                if mode == "throttled":
                    await ws.send(json.dumps({"message_type": "commit_throttled", "error": "too little audio"})); continue
                if mode == "turn":
                    await ws.send(json.dumps({"message_type": "committed_transcript", "text": "SHOULD NOT BE ASKED"})); continue
                await ws.send(json.dumps({"message_type": "committed_transcript", "text": f"hello from {name}" if n else ""})); n = 0
            else:
                await ws.send(json.dumps({"message_type": "partial_transcript", "text": "hello" if n else "", **({"turn_probability": 0.97} if mode == "turn" else {})}))
                if mode in ("turn", "throttled") and n == 3:
                    await ws.send(json.dumps({"message_type": "committed_transcript", "text": "hello there"})); n = 0
    return h
PORT = {}
def serve():
    async def main():
        a = await websockets.serve(fake("eleven"), "127.0.0.1", 0); b = await websockets.serve(fake("router"), "127.0.0.1", 0)
        PORT["router"] = list(b.sockets)[0].getsockname()[1]; PORT["eleven"] = list(a.sockets)[0].getsockname()[1]
        await asyncio.Future()
    asyncio.run(main())
threading.Thread(target=serve, daemon=True).start()
while len(PORT) < 2: time.sleep(0.05)

import model_config as mc, server, live_stt, settings_schema
from fastapi.testclient import TestClient
c = TestClient(server.app)
live_stt.ELEVEN_URL = f"ws://127.0.0.1:{PORT['eleven']}/v1/speech-to-text/realtime"
mc.stt_cloud["language"] = "en"
SND = b"\x10\x10" * 1600

# ---- the choice ----
ok(mc.DEFAULTS["live_voice"]["realtime_service"] == "openrouter" and mc.DEFAULTS["live_voice"]["turn_guess"] is False, "nothing changes by itself")
mc.elevenlabs["api_key"] = "xi-secret"
ok(not live_stt.enabled(), "openrouter chosen and not set up: off, an ElevenLabs key alone does not switch it on")
mc.live_voice["realtime_service"] = "elevenlabs"
ok(live_stt.services() == ["elevenlabs"], "without OpenRouter")
mc.live_voice.update(realtime_model="elevenlabs/scribe-v3-live", realtime_url=f"ws://127.0.0.1:{PORT['router']}/rt", realtime_api_key="sk-or")
ok(live_stt.services() == ["elevenlabs", "openrouter"], live_stt.services())
ok(c.get("/api/live/stt").json() == {"realtime": True, "service": "elevenlabs", "model": "scribe_v3_live"}, c.get("/api/live/stt").json())

def until(w, kind):
    for _ in range(60):
        m = w.receive_json()
        if m["type"] == kind: return m
    ok(False, kind)
def say(w, utt, n=3, pause=0.0):
    w.send_text(json.dumps({"type": "start", "utt": utt}))
    for _ in range(n): w.send_bytes(SND); time.sleep(0.03)
    time.sleep(pause)
    w.send_text(json.dumps({"type": "commit", "utt": utt}))

# ---- directly, with silence between the sentences ----
live_stt.IDLE_SECONDS = 1
with c.websocket_connect("/ws/live-stt") as w:
    ok(w.receive_json() == {"type": "ready"}, "ready")
    name, path, head = LOG[-1]
    ok(name == "eleven" and head.get("xi-api-key") == "xi-secret" and "authorization" not in head, head)
    ok(all(s in path for s in ("model_id=scribe_v3_live", "language_code=en", "audio_format=pcm_16000", "commit_strategy=manual")) and "xi-secret" not in path, path)
    say(w, 1)
    f = until(w, "final")
    ok(f["text"] == "hello from eleven" and f["utt"] == 1, f)
    was = GOT["eleven"]; time.sleep(3.5)
    ok(3200 <= GOT["eleven"] - was <= 9600, ("a little silence", GOT["eleven"] - was))
    say(w, 2)
    f = until(w, "final"); ok(f["utt"] == 2 and f["text"] == "hello from eleven" and len(LOG) == 1, (f, LOG))
live_stt.IDLE_SECONDS = 8

# ---- credits used up while you talk: OpenRouter hears all of it, the call does not notice ----
MODE["eleven"] = "quota"; GOT["router"] = 0
with c.websocket_connect("/ws/live-stt") as w:
    w.receive_json()
    say(w, 1, 8)
    f = until(w, "final")
    ok(f["text"] == "hello from router", f)
    ok(GOT["router"] == 9 * 3200, ("everything was sent again, once", GOT))
    ok(LOG[-1][0] == "router" and LOG[-1][2]["authorization"] == "Bearer sk-or" and "xi-api-key" not in LOG[-1][2], LOG[-1])
n = len(LOG)
with c.websocket_connect("/ws/live-stt") as w:
    w.receive_json(); ok([l[0] for l in LOG[n:]] == ["router"], "ElevenLabs rests")
ok(c.get("/api/live/stt").json()["service"] == "openrouter", "status")
mc.elevenlabs["api_key"] = "xi-new"
ok(live_stt.up_services()[0] == "elevenlabs", "a new key is tried at once")

# ---- both down: said, not repeated for each bit of audio, and no storm of connections ----
MODE["eleven"] = "terms"; mc.live_voice["realtime_model"] = ""; n = len(LOG)
with c.websocket_connect("/ws/live-stt") as w:
    w.receive_json()
    w.send_text(json.dumps({"type": "start", "utt": 1}))
    for _ in range(20): w.send_bytes(SND); time.sleep(0.01)
    w.send_text(json.dumps({"type": "commit", "utt": 1}))
    msgs = [until(w, "error")]
    while "no realtime session" not in msgs[-1]["message"]: msgs.append(until(w, "error"))
    ok(len(msgs) <= 3 and len(LOG) == n + 1, (msgs, LOG[n:]))
live_stt._down.clear()

# ---- the model's own guess, only for the log ----
MODE["eleven"] = "turn"; mc.live_voice.update(realtime_model="elevenlabs/scribe-v3-live", turn_guess=True)
with c.websocket_connect("/ws/live-stt") as w:
    w.receive_json()
    ok("commit_strategy=turn_prediction" in LOG[-1][1] and "end_of_turn_threshold=0.95" in LOG[-1][1], LOG[-1][1])
    ok(live_stt.turn_now() == "", "no guess yet")
    say(w, 1, 3, 0.3)
    f = until(w, "final")
    ok(f["text"] == "hello there", ("it ended the words itself: not asked again", f))
    ok(live_stt.turn_now() == ", elevenlabs 97% done", live_stt.turn_now())
mc.live_voice["turn_guess"] = False

# ---- "too little audio to commit" after its own commit: the words that are there count ----
MODE["eleven"] = "throttled"
with c.websocket_connect("/ws/live-stt") as w:
    w.receive_json()
    say(w, 1, 4, 0.3)
    f = until(w, "final"); ok(f["text"] == "hello there", f)

# ---- settings ----
g = {f["name"]: f for s in settings_schema.GROUPS if s[0] == "live_voice" for f in s[3]}
ok([x[0] for x in g["realtime_service"]["choices"]] == ["openrouter", "elevenlabs"] and "turn_guess" in g, "in the settings")
open("cfg61.yaml", "w").write("live_voice:\n  realtime_service: nonsense\n"); mc.load()
ok(mc.live_voice["realtime_service"] == "openrouter", "a typo is the default")
print("live elevenlabs ok")
