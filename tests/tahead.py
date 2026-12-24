"""Thinking ahead (early.py), matching your tone (voice_tone.py) and the live camera (live_camera.py)."""
import os, sys, json, io, wave, time, shutil, threading
sys.path[:0] = ["stubs", "."]
os.environ.update(DAEMON_CONFIG="cfg60.yaml", DAEMON_ENV=os.path.abspath(".env60"), DAEMON_CHATS="chats60", DAEMON_MEMORY="mem60.json",
                  DAEMON_REMINDERS="rem60.json", DAEMON_CALENDAR="cal60.json", DAEMON_TRIGGERS="trig60.json")
for f in ("cfg60.yaml", ".env60", "mem60.json", "rem60.json", "cal60.json", "trig60.json"):
    if os.path.exists(f): os.remove(f)
shutil.rmtree("chats60", ignore_errors=True)
os.makedirs("sound", exist_ok=True)
def ok(c, m=""):
    if not c: print("FAIL", m); sys.exit(1)
def wait(cond, t=5):
    end = time.time() + t
    while time.time() < end:
        if cond(): return True
        time.sleep(0.02)
    return False
import numpy as np
from types import SimpleNamespace as N
import server, llm, early, live_camera, live_stt, live_voice as lv, voice, voice_tone as vt, model_config as mc
from fastapi.testclient import TestClient
conv = server.conv
mc.live_voice["model"] = ""

# ---- a model that writes slowly and remembers what it was asked ----
ASKED, CLOSED, GATE, MODE = [], [], threading.Event(), {"fail": 0, "break": 0, "tool": 0}
def msg(content="", tool_calls=None): return N(message=N(content=content, thinking="", tool_calls=tool_calls, role="assistant"))
class Cloud:
    def list(self): return N(models=[])
    def chat(self, model, messages, tools=None, stream=False, think=None):
        ASKED.append([dict(m) if isinstance(m, dict) else m for m in messages])
        if MODE["fail"]:
            MODE["fail"] -= 1
            raise RuntimeError("no answer")
        def gen():
            try:
                if MODE["tool"] and messages[-1]["role"] == "user":
                    yield msg(tool_calls=[N(function=N(name="get_time", arguments={}))]); return
                yield msg("Sure. ")
                if MODE["break"]: raise RuntimeError("cut")
                GATE.wait(3)
                yield msg("Here is the whole answer.")
            except GeneratorExit:
                CLOSED.append(1); raise
        return gen() if stream else msg("ok")
llm.CLOUD = Cloud(); llm.configured = lambda: True; llm._sees_images = lambda *a: True
SPOKEN = []
def wav(): 
    b = io.BytesIO(); w = wave.open(b, "wb"); w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000); w.writeframes((np.ones(2400) * 8000).astype("<i2").tobytes()); w.close(); return b.getvalue()
voice.tts_wav = lambda synth, text, max_chunks=8: (SPOKEN.append(text), wav())[1]
c = TestClient(server.app)
HDR = {"Content-Type": "application/octet-stream"}
def judge(text, frame=""): return c.post("/api/live/judge", json={"text": text, "frame": frame}).json()
def talk(text, tone="", frame=""):
    with c.stream("POST", f"/talk/stream?final={live_stt._keep(text, tone)}" + (f"&frame={frame}" if frame else ""), content=b"", headers=HDR) as r:
        return [json.loads(x) for x in r.iter_lines() if x]
def reset(): ASKED.clear(); CLOSED.clear(); SPOKEN.clear(); GATE.clear(); early.drop()

# ---- the same words: one request, made before the turn ----
reset(); GATE.set()
d = judge("what is the capital of france"); ok(wait(lambda: len(ASKED) == 1), (d, ASKED))
ev = talk("What is the capital of France?")
ok(len(ASKED) == 1 and ev[-1]["type"] == "done" and ev[-1]["reply"] == "Sure. Here is the whole answer.", (len(ASKED), ev[-1]))
ok([m["content"] for m in conv.messages[-2:]] == ["What is the capital of France?", "Sure. Here is the whole answer."], conv.messages[-2:])
ok(any(e["type"] == "audio" for e in ev), "spoken")
# the second turn: the history fits too, and a judgement that arrives twice asks once
reset(); GATE.set()
judge("And what about Spain?"); judge("And what about Spain?"); ok(wait(lambda: ASKED) and len(ASKED) == 1, ASKED)
ok(ASKED[0][-2]["content"].startswith("Sure.") and ASKED[0][0]["role"] == "system", ASKED[0][-2:])
ok(talk("And what about Spain?")[-1]["type"] == "done" and len(ASKED) == 1, len(ASKED))
# other words, or a statement that was a question: asked again, the early answer is stopped
for said, meant in (("Turn on the light.", "Turn on the light in the kitchen."), ("You are coming.", "You are coming?")):
    reset(); judge(said); ok(wait(lambda: ASKED), said); GATE.set()
    n = len(conv.cur["log"]); ev = talk(meant)
    ok(len(ASKED) == 2 and ASKED[1][-1]["content"] == meant and ev[-1]["reply"].startswith("Sure.") and len(conv.cur["log"]) == n + 1, (meant, len(ASKED)))
# you go on: thrown away, and the request is closed
reset(); judge("Tell me about the history of this city"); ok(wait(lambda: ASKED), "started")
lv.decide, real = (lambda t, r="": (False, None, False)), lv.decide
judge("Tell me about the history of this city please"); ok(early._now[0] is None, "dropped"); GATE.set(); ok(wait(lambda: CLOSED), "closed"); lv.decide = real
# plainly unfinished: nothing is started
reset(); judge("I was thinking that we could go to the"); judge("So, first of all,"); time.sleep(0.1); ok(not ASKED, ASKED)
# a chat that changed in between does not fit
reset(); GATE.set(); judge("How are you today?"); wait(lambda: ASKED); conv.messages.append({"role": "assistant", "content": "x"}); talk("How are you today?"); ok(len(ASKED) == 2, len(ASKED))
# a turn that runs is not disturbed
reset(); conv.lock.acquire(); judge("What time is it?"); conv.lock.release(); time.sleep(0.05); ok(not ASKED, "a turn is running")
# switched off
reset(); mc.live_voice["early"] = False; judge("What time is it?"); time.sleep(0.05); ok(not ASKED, "off"); mc.live_voice["early"] = True
# it fails before the first word: asked again; it breaks in the middle: what was said stays, with a note
early._starts.clear()
reset(); GATE.set(); MODE["fail"] = 1; judge("Is it raining?"); wait(lambda: early._now[0] and early._now[0].done)
ok(talk("Is it raining?")[-1]["reply"].startswith("Sure.") and len(ASKED) == 2, "failed early")
reset(); MODE["break"] = 1; judge("Is it snowing?"); wait(lambda: early._now[0].done); MODE["break"] = 0; GATE.set()
ok(talk("Is it snowing?")[-1]["reply"] == "Sure. Here is the whole answer." and len(ASKED) == 2, "broken before the turn: not used")
# no tool runs early; the tool call in the early answer runs in the turn
mc.available_tools[:] = [server.tools.available_functions["get_time"]] if isinstance(mc.available_tools, list) else mc.available_tools
ran = []; import toolguard; tr = toolguard.run
toolguard.run = lambda name, *a, **k: (ran.append(name), "12:00")[1]
reset(); GATE.set(); MODE["tool"] = 1; judge("What time is it now?"); wait(lambda: early._now[0].done); ok(not ran, ran)
ev = talk("What time is it now?"); MODE["tool"] = 0; toolguard.run = tr
ok(ran == ["get_time"] and len(ASKED) == 2 and ev[-1]["reply"].startswith("Sure."), (ran, len(ASKED), ev[-1]))
# a reply you cut off: "go on" speaks the rest, no early answer
conv.pending.update(turn=1, reply="One. Two.", log=[], when=time.time(), heard=None, cancelled=True, complete=False, at=time.time(), turns=0, noted=False, msg=None)
reset(); GATE.set(); judge("No, something else please."); ok(wait(lambda: ASKED), "started"); ok("interrupted your previous reply" in ASKED[0][-1]["content"], ASKED[0][-1])
talk("No, something else please."); ok(len(ASKED) == 1, "the note about the cut is the same in both")

# ---- tone ----
rate = 16000
t = np.arange(rate * 3) / rate
syl = (np.sin(2 * np.pi * 2.2 * t) > -0.6).astype(np.float32)                         # about two words a second
rng = np.random.default_rng(1)
buzz = sum(np.sin(2 * np.pi * 120 * k * t) / k for k in range(1, 20)) * syl * 0.1
hiss = np.convolve(rng.normal(0, 1, t.size), [0.3, 0.4, 0.3], "same") * syl * 0.03
speech, whisper = ((x + rng.normal(0, 0.0006, t.size)).astype(np.float32) for x in (buzz, hiss))
ok(vt.judge(speech, "a short text") == "" and vt.judge(whisper, "a short text") == "whisper", (vt.measure(speech), vt.measure(whisper)))
ok(vt.judge(whisper[:8000], "hi") == "" and vt.judge(np.zeros(48000, np.float32), "hi") == "", "too short, silence")
fast = "please tell me quickly what the next bus to the station is because it is already very late and I am running"
ok(vt.judge(speech, fast) == "hurry" and vt.judge(speech, "please tell me when the next bus is coming today") == "", vt.syllables(fast))
for _ in range(6): vt.learn(speech, fast)
ok(vt.judge(speech, fast) == "", "someone who always talks fast is not in a hurry"); vt._rates.clear()
mc.live_voice["match_tone"] = False; ok(vt.judge(whisper, "x") == "", "off"); mc.live_voice["match_tone"] = True
early._starts.clear(); conv.pending.clear(); reset(); GATE.set()
voice.voice_tags_on = lambda: True
ev = talk("Is anyone still awake?", tone="whisper")
ok(ev[0]["tone"] == "whisper" and "Whisper back" in ASKED[0][-1]["content"], (ev[0], ASKED[0][-1]))
ok(SPOKEN and all(s.startswith("[whispering]") for s in SPOKEN) and ev[-1]["reply"] == "Sure. Here is the whole answer.", (SPOKEN, ev[-1]))
import base64
with wave.open(io.BytesIO(base64.b64decode(next(e for e in ev if e["type"] == "audio")["audio"]))) as w: ok(abs(np.frombuffer(w.readframes(10), "<i2")[0] - 4000) < 2, "half as loud")
ok(conv.messages[-2]["content"] == "Is anyone still awake?", "the note is for this answer only")
reset(); GATE.set(); ev = talk("Good morning to you."); ok("tone" not in ev[0] and "[whispering]" not in " ".join(SPOKEN), "back to normal")
# from a recording (no realtime words)
voice.transcribe = lambda a, prompt=None, lang="": "Is anyone there"
reset(); GATE.set()
with c.stream("POST", "/talk/stream", content=whisper.tobytes(), headers=HDR) as r: ev = [json.loads(x) for x in r.iter_lines() if x]
ok(ev[0].get("tone") == "whisper", ev[0])
# an early answer with another tone does not fit
reset(); GATE.set(); judge("Where are my keys?"); wait(lambda: ASKED); talk("Where are my keys?", tone="hurry"); ok(len(ASKED) == 2, "tone changed")
# the relay: the same words keep their tone
r = live_stt.Relay(None); r.begin(1); r._keep((whisper * 32767).astype("<i2").tobytes()); live_stt._relay[0] = r
ok(live_stt.tone_now("Hello there") == "whisper" and r.toned[0] == ["hello", "there"], r.toned); r.kept = []; ok(r.tone("hello, there.") == "whisper", "kept"); live_stt._relay[0] = None

# ---- camera ----
JPG = b"\xff\xd8\xff\xe0" + b"0" * 500
def frame(data=JPG): return c.post("/api/live/frame", content=data, headers={"Content-Type": "image/jpeg"})
ok(frame(b"GIF89a").status_code == 400 and frame(JPG + b"0" * 3_000_000).status_code == 413, "only pictures of a sane size")
f = frame().json()["id"]
early._starts.clear(); reset(); GATE.set()
judge("What is this thing?", f); ok(wait(lambda: ASKED), "early with the picture")
last = ASKED[0][-1]; ok(last["images"] == [base64.b64encode(JPG).decode()] and "Live camera" in last["content"], last["content"])
talk("What is this thing?", frame=f); ok(len(ASKED) == 1, len(ASKED))
ok("images" not in conv.messages[-2] and conv.messages[-2]["content"] == "What is this thing?\n\n" + live_camera.AFTER, conv.messages[-2])
reset(); GATE.set(); judge("And this one here?", f); wait(lambda: ASKED); talk("And this one here?", frame=frame().json()["id"]); ok(len(ASKED) == 2, "a newer picture")
reset(); GATE.set(); talk("And now what?", frame="nope"); ok("images" not in ASKED[0][-1] and "Live camera" not in ASKED[0][-1]["content"], "unknown picture")
with c.stream("POST", "/api/say/stream", json={"text": "typed question", "speak": False, "frame": f}) as r2: list(r2.iter_lines())
ok(ASKED[-1][-1].get("images"), "typed during a call")
conv.uploads.model_sees, real = (lambda *a: False), conv.uploads.model_sees
reset(); GATE.set(); talk("What do you see?", frame=f); ok("images" not in ASKED[0][-1] and "cannot look at pictures" in ASKED[0][-1]["content"], ASKED[0][-1]["content"])
ok(c.get("/api/live/status").json()["sees"] is False, "the page is told"); conv.uploads.model_sees = real
for _ in range(12): frame()
ok(len(live_camera._frames) <= live_camera.KEEP, "old ones go")
mc.live_voice["camera"] = False; ok(frame().status_code == 409 and live_camera.get(list(live_camera._frames)[-1]) is None, "off"); mc.live_voice["camera"] = True
print("ALL OK")
