"""The streamed ElevenLabs voice on the phone (eleven_stream.py): one connection per reply, sound before the sentence is finished,
where a sentence ends, cutting it off, and the usual voice when it fails."""
import os, sys, json, time, threading, asyncio, base64, shutil, io, wave
sys.path[:0] = ["stubs", "."]
os.environ.update(DAEMON_CONFIG="cfg62.yaml", DAEMON_ENV=os.path.abspath(".env62"), DAEMON_CHATS="chats62", DAEMON_MEMORY="mem62.json", DAEMON_REMINDERS="rem62.json",
                  DAEMON_TTS_USAGE="use62.json")
for f in ("cfg62.yaml", ".env62", "mem62.json", "rem62.json", "use62.json"):
    if os.path.exists(f): os.remove(f)
shutil.rmtree("chats62", ignore_errors=True); os.makedirs("sound", exist_ok=True)
def ok(c, m=""):
    if not c: print("FAIL", m); sys.exit(1)
import numpy as np, websockets

CONNS, MODE, SENT_AT = [], ["align"], []
CHUNK = (np.full(4800, 6000, dtype="<i2")).tobytes()            # 0.2 s
async def voice(ws):
    c = {"path": ws.request.path, "head": {k.lower(): v for k, v in dict(ws.request.headers).items()}, "msgs": [], "closed": False}
    CONNS.append(c)
    if MODE[0] == "refuse":
        await ws.send(json.dumps({"error": "model_not_allowed", "message": "no", "code": 1008})); await ws.close(); return
    try:
        async for raw in ws:
            m = json.loads(raw); c["msgs"].append(m)
            if m.get("close_socket"):
                if MODE[0] == "late": await ws.send(json.dumps({"audio": base64.b64encode(CHUNK).decode()}))
                await ws.send(json.dumps({"is_final": True})); return
            for i in m.get("inputs") or []:
                t = i["text"].strip()
                n = 5
                for k in range(n):
                    if MODE[0] == "mute": break
                    if MODE[0] == "breaks" and k == 2: await ws.close(); return
                    part = t[len(t) * k // n: len(t) * (k + 1) // n]
                    await ws.send(json.dumps({"audio": base64.b64encode(CHUNK).decode(), **({"alignment": {"chars": list(part)}} if MODE[0] in ("align", "slow", "late") else {})}))
                    SENT_AT.append(time.time())
                    await asyncio.sleep(0.25 if MODE[0] == "slow" else 0.01)
                if MODE[0] == "told": await ws.send(json.dumps({"is_final_audio_for_turn": True}))
    except websockets.ConnectionClosed: pass
    finally: c["closed"] = True
PORT = []
def serve():
    async def main():
        async with websockets.serve(voice, "127.0.0.1", 0) as s:
            PORT.append(list(s.sockets)[0].getsockname()[1]); await asyncio.Future()
    asyncio.run(main())
threading.Thread(target=serve, daemon=True).start()
while not PORT: time.sleep(.05)

import model_config as mc, elevenlabs_tts as el, eleven_stream as es, conversation as conv, phone_bridge as pb, server, agent, scheduler
scheduler.send_message = lambda t: (True, "ok")
es.URL = f"ws://127.0.0.1:{PORT[0]}/v1/text-to-dialogue/stream-input"
el.refresh_quota = lambda: None
b = io.BytesIO()
with wave.open(b, "wb") as w: w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000); w.writeframes(CHUNK)
HTTP = []; el._synth = lambda t: (HTTP.append(t), b.getvalue())[1]
el.speak.__globals__["_synth"] = el._synth

# ---- when it is used ----
ok(not es.usable(), "voice off")
mc.elevenlabs.update(enabled=True, api_key="xi-k", voice_id="V1", model="eleven_flash_v2_5")
ok(not es.usable(), "flash cannot do it")
mc.elevenlabs["model"] = "eleven_v4_turbo"; ok(es.usable(), "v4 can")
mc.elevenlabs["stream"] = False; ok(not es.usable(), "switch"); mc.elevenlabs["stream"] = True

REPLY = ["The weather is nice today, twenty degrees. ", "Take a jacket along for the evening, because it gets quite cold later on. ", "Have fun out there my friend, and tell me how it went when you are back home!"]
def fake_run(client, model, think, base, messages, on_event, cancel, **k):
    text = ""
    for r in REPLY:
        if cancel.is_set(): break
        text += r; on_event("delta", r)
    messages.append({"role": "assistant", "content": text}); return text.strip(), "", []
agent.run_stream = fake_run
def turn(source="phone", stop_after=None, tone="", stream=False):
    ev, cancel = [], threading.Event()
    def emit(e):
        ev.append((time.time(), e))
        if stop_after and sum(1 for _, x in ev if x["type"] == "audio_part") == stop_after:
            cancel.when = time.time(); cancel.set()
    HTTP.clear(); CONNS.clear(); SENT_AT.clear()
    conv.turn_job("How is the weather today please", True, emit, cancel, source=source, tone=tone, stream=stream)
    time.sleep(0.2)
    return ev, [e for _, e in ev if e["type"] == "audio_part"], [e for _, e in ev if e["type"] == "audio"]
pcm = lambda parts: b"".join(base64.b64decode(p["audio"]) for p in parts)

# ---- a whole reply: one connection, in order, all of the sound ----
for mode, ends in (("align", "letters"), ("told", "told"), ("plain", "quiet")):
    MODE[0] = mode
    ev, parts, whole = turn()
    ok(len(CONNS) == 1 and not whole and not HTTP, (mode, len(CONNS), HTTP))
    c = CONNS[0]
    ok("model_id=eleven_v4_turbo" in c["path"] and "output_format=pcm_24000" in c["path"] and c["head"]["xi-api-key"] == "xi-k" and "xi-k" not in c["path"], c["path"])
    ok(c["msgs"][0] == {"voices": ["V1"]}, c["msgs"][0])
    said = [m for m in c["msgs"] if m.get("inputs")]
    ok([m["inputs"][0]["text"].strip() for m in said] == [r.strip() for r in REPLY] and all(m["flush"] and not m["inputs"][0]["new_turn"] for m in said), said)
    ok([p["seq"] for p in parts] == sorted(p["seq"] for p in parts) and {p["seq"] for p in parts} == {0, 1, 2}, "in order")
    ok(sum(p["last"] for p in parts) >= 3, "each one ends")
    secs = len(pcm(parts)) / 48000; ok(3.0 <= secs <= 3.6, (mode, secs))
    ok(all(len(base64.b64decode(p["audio"])) % 480 == 0 for p in parts), "whole steps")
    log = conv.last_spoken["log"]; ok(len(log) == 3 and all(0.9 < e["end"] - e["start"] < 1.3 for e in log), log)
    ok(c["closed"], "hung up")
ok(el.month_chars() >= 3 * sum(len(r.strip()) for r in REPLY), "counted")

# ---- the sound starts before the sentence is finished ----
MODE[0] = "slow"; ev, parts, _ = turn()
at = next(t for t, e in ev if e["type"] == "audio_part")
ok(at < SENT_AT[4] - 0.3, ("early", at - SENT_AT[0], SENT_AT[4] - SENT_AT[0]))

# ---- sound that comes after the last sentence was thought to be over ----
MODE[0] = "late"; ev, parts, _ = turn()
ok(3.2 <= len(pcm(parts)) / 48000 <= 3.9 and parts[-1]["seq"] == 2, len(pcm(parts)) / 48000)

# ---- cut off: nothing more is sent or asked for ----
MODE[0] = "slow"; t0 = time.time(); ev, parts, whole = turn(stop_after=1)
ok(len(parts) == 1 and not whole and not HTTP and time.time() - t0 < 2, (len(parts), HTTP, time.time() - t0))
time.sleep(1.5)
ok(sum(1 for m in CONNS[0]["msgs"] if m.get("inputs")) == 1 and CONNS[0]["closed"], "only the sentence that was playing was bought")
ok(conv.pending.get("cancelled") and len(conv.pending["log"]) == 1, conv.pending)
conv.pending.clear()

# ---- it fails: the usual voice, for all sentences, and it is left alone for a while ----
for mode in ("refuse", "mute"):
    MODE[0] = mode; es._rest["until"] = 0; es.SOUND_WAIT = 1
    ev, parts, whole = turn()
    ok(not parts and len(whole) == 3 and len(HTTP) == 3 and [w["seq"] for w in whole] == [0, 1, 2], (mode, len(parts), len(whole)))
    ok(not es.usable() and el.state()[0], "only the stream rests")
    CONNS.clear(); ev, parts, whole = turn(); ok(not CONNS and len(whole) == 3, "not tried again")
mc.elevenlabs["voice_id"] = "V2"; ok(es.usable(), "new settings are tried at once")
MODE[0] = "breaks"; es._rest["until"] = 0; ev, parts, whole = turn()      # in the middle of the first sentence: what is there is played, the rest is normal
ok({p["seq"] for p in parts} == {0} and [w["seq"] for w in whole] == [1, 2] and len(HTTP) == 2, ({p["seq"] for p in parts}, [w["seq"] for w in whole]))
es._rest["until"] = 0

# ---- only the phone ----
MODE[0] = "align"; ev, parts, whole = turn(source="web"); ok(not parts and len(whole) == 3 and not CONNS, "a page that did not ask for it")
ev, parts, whole = turn(source="web", stream=True); ok(len(parts) > 3 and not whole and len(CONNS) == 1, "a call on the page")
mc.elevenlabs["stream_web"] = False; ev, parts, whole = turn(source="web", stream=True); ok(not parts and len(whole) == 3, "switched off")
mc.elevenlabs["stream_web"] = True
# ---- not far ahead of the voice: what is cut off was not bought ----
es.AHEAD = 0.5; ev, parts, _ = turn(source="web", stream=True)
begun = [next(t for t, e in ev if e["type"] == "audio_part" and e["seq"] == i) for i in range(3)]
ok(begun[1] - begun[0] > 0.4 and begun[2] - begun[1] > 0.8, begun); es.AHEAD = 6
_seen = []; _tj = conv.turn_job
from fastapi.testclient import TestClient
import live_stt
conv.turn_job = lambda *a, **k: (_seen.append(k.get("stream")), a[2]({"type": "done"}))
for q in ("", "&voice=stream"):
    with TestClient(server.app).stream("POST", "/talk/stream?final=" + live_stt._keep("hello") + q, content=b"") as r: list(r.iter_lines())
conv.turn_job = _tj; ok(_seen == [False, True], _seen)
_, parts, _ = turn(tone="whisper"); loud = np.abs(np.frombuffer(pcm(parts), dtype="<i2")).max(); ok(loud == 3000, loud)

# ---- the call: mu-law to Twilio, one mark per sentence, how far you heard ----
OUT = []
call = pb.Call.__new__(pb.Call)
call.__dict__.update(cues={}, closed=False, sid="S", speaking_until=0.0, last_active=0.0, live=None, clips=[])
call._send = OUT.append
call.run_turn(lambda emit, cancel: conv.turn_job("How is the weather", True, emit, cancel, source="phone"))
marks = [m["mark"]["name"].split(":")[1] for m in OUT if m["event"] == "mark"]
ok(sorted(set(marks)) == ["0", "1", "2"], marks)
sound = sum(len(base64.b64decode(m["media"]["payload"])) for m in OUT if m["event"] == "media")
ok(24000 <= sound <= 29000 and len(call.clips) == 3 and all(0.9 < c[2] < 1.3 for c in call.clips), (sound, call.clips))
call.on_mark(f"{call.clips[0][0]}:0"); ok(call.heard_now()[0] == 1, call.heard_now())
print("voice stream ok")
