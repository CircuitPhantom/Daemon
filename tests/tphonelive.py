import os, sys, json, time, threading, queue, base64, asyncio, shutil
sys.path[:0] = ["stubs", "."]
os.environ.update(DAEMON_CONFIG="cfg37.yaml", DAEMON_CHATS="chats37", DAEMON_MEMORY="mem37.json", DAEMON_REMINDERS="rem37.json")
for f in ("cfg37.yaml", "mem37.json", "rem37.json"):
    if os.path.exists(f): os.remove(f)
shutil.rmtree("chats37", ignore_errors=True); os.makedirs("sound", exist_ok=True)
import numpy as np, websockets
def ok(c, m=""):
    if not c: print("FAIL", m); sys.exit(1)

# ---- a fake Scribe realtime session: partial words while audio comes, the sentence on commit ----
SAY = ["Hello there, my laptop fell off the desk and", "What is the weather tomorrow?"]
LOG = {"chunks": 0, "commits": 0, "bytes": 0}
async def scribe(ws):
    await ws.send(json.dumps({"message_type": "session_started", "session_id": "x", "config": {}}))
    n = 0
    async for raw in ws:
        m = json.loads(raw)
        LOG["chunks"] += 1; LOG["bytes"] += len(base64.b64decode(m["audio_base_64"]))
        if m.get("commit"):
            LOG["commits"] += 1
            await ws.send(json.dumps({"message_type": "committed_transcript", "text": SAY[min(LOG["commits"], len(SAY)) - 1]}))
        else:
            n += 1
            await ws.send(json.dumps({"message_type": "partial_transcript", "text": SAY[min(LOG["commits"], len(SAY) - 1)]}))
PORT = []
def serve():
    async def main():
        async with websockets.serve(scribe, "127.0.0.1", 0) as srv:
            PORT.append(list(srv.sockets)[0].getsockname()[1]); await asyncio.Future()
    asyncio.run(main())
threading.Thread(target=serve, daemon=True).start()
while not PORT: time.sleep(0.05)

import model_config as mc, phone_bridge as pb, live_voice, wakeword, server, ollama
server.conv.client = ollama.Client()
from fastapi.testclient import TestClient
mc.phone_cfg.update(enabled=True, public_url="https://x.ts.net:8443")
mc.live_voice.update(realtime_model="elevenlabs/scribe-v3-live", realtime_url=f"ws://127.0.0.1:{PORT[0]}/rt", realtime_api_key="k")
TRANSCRIBED, TURNS = [], []
pb.backend.transcribe = lambda a: (TRANSCRIBED.append(len(a)), "from the recording")[1]
pb.backend.speak = lambda t: None
def turn(text, speak, emit, cancel):
    TURNS.append(text)
pb.backend.turn = turn

def frames(seconds, loud):
    out = []
    for _ in range(int(seconds * 50)):
        x = (np.random.randn(160) * 0.15) if loud else np.zeros(160)
        out.append(json.dumps({"event": "media", "streamSid": "MZ1", "media": {"track": "inbound", "payload": base64.b64encode(pb.mulaw_encode(x)).decode()}}))
    return out
def start_msg(token):
    return json.dumps({"event": "start", "streamSid": "MZ1", "start": {"streamSid": "MZ1", "customParameters": {"token": token}}})
def wait(cond, t=6):
    end = time.time() + t
    while time.time() < end:
        if cond(): return True
        time.sleep(0.05)
    return False

web = TestClient(pb.app)
with web.websocket_connect("/phone/stream") as ws:
    ws.send_text(start_msg(pb.issue_token()))
    ok(wait(lambda: pb._current["call"] is not None and pb._current["call"].live and pb._current["call"].live.ready), "realtime session up")
    call = pb._current["call"]
    # 1) a pause for thought: the words so far are judged, the turn is NOT ended after the usual 0.9 s
    for f in frames(1.5, True): ws.send_text(f)
    ok(wait(lambda: call.rt_partial.endswith("and")), call.rt_partial)
    for f in frames(0.4, False): ws.send_text(f)                 # past JUDGE_AT: the judgement starts
    ok(wait(lambda: call.vad.end_silence == pb.END_GOING_ON), call.vad.end_silence)
    time.sleep(0.3)
    for f in frames(0.8, False): ws.send_text(f)                 # 1.2 s of quiet: more than END_SILENCE (0.9)
    time.sleep(0.3)
    ok(call.vad.speaking and not TURNS, ("a pause for thought keeps listening", TURNS))
    for f in frames(1.0, True): ws.send_text(f)                  # you go on
    ok(wait(lambda: call.vad.end_silence == wakeword.END_SILENCE), "going on resets the judgement")
    for f in frames(2.0, False): ws.send_text(f)
    ok(wait(lambda: len(TURNS) == 1), TURNS)
    ok(TURNS[0] == "Hello there, my laptop fell off the desk and" and not TRANSCRIBED, ("the realtime words, no transcription", TURNS, TRANSCRIBED))
    ok(LOG["commits"] == 1 and LOG["bytes"] > 16000 * 2 * 3, LOG)
    # 2) a clear question ends the turn sooner than before (0.5 s instead of 0.9 s)
    time.sleep(0.2)
    for f in frames(1.2, True): ws.send_text(f)
    ok(wait(lambda: call.rt_partial.endswith("?")), call.rt_partial)
    for f in frames(0.35, False): ws.send_text(f)
    ok(wait(lambda: call.vad.end_silence == pb.END_DONE), call.vad.end_silence)
    for f in frames(0.2, False): ws.send_text(f)                 # 0.55 s of quiet in all: the turn ends
    ok(wait(lambda: len(TURNS) == 2), TURNS)
    ok(TURNS[1] == "What is the weather tomorrow?" and not TRANSCRIBED, TURNS)
    ws.send_text(json.dumps({"event": "stop"}))
ok(wait(lambda: pb._current["call"] is None), "call ended")

# ---- the realtime service is down: the recording is transcribed as before ----
mc.live_voice["realtime_url"] = "ws://127.0.0.1:1/nowhere"
TURNS.clear()
with web.websocket_connect("/phone/stream") as ws:
    ws.send_text(start_msg(pb.issue_token()))
    ok(wait(lambda: pb._current["call"] is not None), "call up")
    for f in frames(1.2, True) + frames(1.4, False): ws.send_text(f)
    ok(wait(lambda: len(TURNS) == 1, 8), TURNS)
    ok(TURNS[0] == "from the recording" and TRANSCRIBED, (TURNS, TRANSCRIBED))
    ws.send_text(json.dumps({"event": "stop"}))
ok(wait(lambda: pb._current["call"] is None), "ended")

# ---- Daemon rang you: quiet until the phone is at your ear, sooner after a "hello", which is no question ----
SPOKEN = []; pb.backend.speak = lambda t: (SPOKEN.append((t, time.time())), None)[1]
def ring(wait_, before=()):
    SPOKEN.clear(); TURNS.clear()
    with web.websocket_connect("/phone/stream") as ws:
        tok = pb.issue_token("Hi there.", "", wait_); t0 = time.time(); ws.send_text(start_msg(tok))
        for f in before: ws.send_text(f); time.sleep(0.012)
        ok(wait(lambda: SPOKEN, 9), "greeted"); at = SPOKEN[0][1] - t0
        time.sleep(1.2); ws.send_text(json.dumps({"event": "stop"}))
    ok(wait(lambda: pb._current["call"] is None), "ended"); return at
mc.phone_cfg["answer_wait_ms"] = 1500
at = ring(True); ok(1.4 < at < 2.2, at)
at = ring(False); ok(at < 0.6, ("you called: at once", at))
mc.phone_cfg["answer_wait_ms"] = 6000
at = ring(True, frames(0.6, True) + frames(1.5, False)); ok(at < 4 and not TURNS, ("after the hello, which is not answered", at, TURNS))
mc.phone_cfg["answer_wait_ms"] = 2500; pb.backend.speak = lambda t: None

# ---- phone.live off: no realtime session at all ----
mc.phone_cfg["live"] = False
mc.live_voice["realtime_url"] = f"ws://127.0.0.1:{PORT[0]}/rt"
with web.websocket_connect("/phone/stream") as ws:
    ws.send_text(start_msg(pb.issue_token()))
    ok(wait(lambda: pb._current["call"] is not None), "call up")
    ok(pb._current["call"].live is None, "off")
    ws.send_text(json.dumps({"event": "stop"}))
print("phone live ok")

# ---- "one sec" only when a tool runs ----
import phone_bridge
_said = []
_c = phone_bridge.Call.__new__(phone_bridge.Call)
_c.__dict__.update(notice="", end_after=False, cues={"thinking": [(b"x", 0.1)]}, closed=False, sid="s", speaking_until=0.0, last_active=0.0,
                   last_cue=-99.0, last_take=None, rt_final={}, live=None)
_c.play_cue = lambda n: _said.append(n)
_old = (phone_bridge.backend.transcribe, phone_bridge.backend.turn)
phone_bridge.backend.transcribe = lambda a: "what is the weather"
def _turn(tools):
    def t(text, speak, emit, cancel):
        for n in range(tools): emit({"type": "tool_start", "name": "web_search"})
        time.sleep(2.2)
    return t
for _n, _want in ((0, []), (2, ["thinking"])):
    _said.clear(); phone_bridge.backend.turn = _turn(_n); _c.handle([0.0] * 20000); assert _said == _want, (_n, _said)
phone_bridge.backend.transcribe, phone_bridge.backend.turn = _old
print("one sec: only with a tool")
