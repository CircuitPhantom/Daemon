"""In a call: news (announce.py), live cards (cards.py), only my voice (speaker.py)."""
import os, sys, json, time, shutil, io, wave
sys.path[:0] = ["stubs", "."]
D = os.path.abspath("d61"); shutil.rmtree(D, ignore_errors=True); os.makedirs(D)
os.environ.update(DAEMON_CONFIG=D + "/c.yaml", DAEMON_ENV=D + "/.env", DAEMON_CHATS=D + "/chats", DAEMON_MEMORY=D + "/m.json", DAEMON_JOBS=D + "/jobs.json",
                  DAEMON_REMINDERS=D + "/r.json", DAEMON_CALENDAR=D + "/cal.json", DAEMON_TRIGGERS=D + "/t.json", DAEMON_VOICEPRINT=D + "/vp.json", DAEMON_INBOX=D + "/inbox.json")
os.makedirs("sound", exist_ok=True)
def ok(c, m=""):
    if not c: print("FAIL", m); sys.exit(1)
def wait(cond, t=6):
    end = time.time() + t
    while time.time() < end:
        if cond(): return True
        time.sleep(0.02)
    return False
import numpy as np
from types import SimpleNamespace as N
import server, llm, announce, cards, speaker, jobs, tools, scheduler, live_stt, voice, voice_tone, toolguard, memstore, model_config as mc
from fastapi.testclient import TestClient
conv = server.conv
ASKED, REPLY = [], {"card": None}
def msg(content="", tool_calls=None): return N(message=N(content=content, thinking="", tool_calls=tool_calls, role="assistant"))
class Cloud:
    def list(self): return N(models=[])
    def chat(self, model, messages, tools=None, stream=False, think=None):
        ASKED.append({"last": dict(messages[-1]), "tools": [t.__name__ for t in tools or []], "sys": messages[0]["content"]})
        def gen():
            if REPLY["card"] and messages[-1]["role"] == "user":
                yield msg(tool_calls=[N(function=N(name="show_card", arguments=REPLY["card"]))]); return
            yield msg("All right, here it is.")
        return gen() if stream else msg("the result of the job")
llm.CLOUD = Cloud(); llm.configured = lambda: True; llm._sees_images = lambda *a: True
def wav():
    b = io.BytesIO(); w = wave.open(b, "wb"); w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000); w.writeframes(bytes(4800)); w.close(); return b.getvalue()
SOUND = [wav()]
voice.tts_wav = lambda synth, text, max_chunks=8: SOUND[0]
SENT = []
scheduler.send_message = lambda text: (SENT.append(text), (True, "ok"))[1]
mc.available_tools[:] = [tools.available_functions[n] for n in ("show_card", "start_job", "get_time")]
c = TestClient(server.app)
def turn(path, **kw):
    with c.stream("POST", path, **kw) as r: return [json.loads(x) for x in r.iter_lines() if x]
def say(text): return turn("/api/say/stream", json={"text": text, "speak": True})

# ---- cards ----
ok([cards.seconds(x) for x in ("10 min", "1h 30m", "90s", "5", "05:00", "1:00:00", "2 dakika", "1 saat 5 dk", "2.5 minutes", "soon")]
   == [600, 5400, 90, 300, 300, 3600, 120, 3900, 150, None], [cards.seconds(x) for x in ("1 saat 5 dk", "2 dakika")])
ok([cards._number(x) for x in ("12.5 kg", "1.299,00 TL", "1,299.00", "3,5", "12,500", "-4 °C", "x")] == [12.5, 1299.0, 1299.0, 3.5, 12500.0, -4.0, None], "numbers")
k = cards.make("list", "Shop", "- [x] milk\n- bread\n3. eggs"); ok(k["items"] == [{"text": "milk", "done": True}, {"text": "bread", "done": False}, {"text": "eggs", "done": False}], k)
ok(cards.make("list", "shop", "a")["id"] == k["id"], "the title decides which card it is")
k = cards.make("table", "T", "| a | b |\n|---|---|\n| 1 | 2 |\n| 3 |"); ok(k["head"] == ["a", "b"] and k["rows"] == [["1", "2"], ["3", ""]], k)
k = cards.make("bars", "B", "Mon: 3\nTue: 1,5 h\nat 10:30: 4"); ok([(p["label"], p["value"], p["text"]) for p in k["points"]] == [("Mon", 3, "3"), ("Tue", 1.5, "1,5 h"), ("at 10:30", 4, "4")], k)
k = cards.make("code", "C", "```python\nprint(1)\n```"); ok((k["lang"], k["text"]) == ("python", "print(1)"), k)
for bad in (("pie", "x", "a: 1"), ("list", "", "a"), ("bars", "x", "a: 1"), ("bars", "x", "no\nnumbers"), ("timer", "x", "soon"), ("table", "x", "one")):
    try: cards.make(*bad); ok(False, bad)
    except ValueError: pass
REPLY["card"] = {"kind": "list", "title": "Shop", "content": "milk"}
ev = say("make a shopping list"); REPLY["card"] = None
got = [e["card"] for e in ev if e["type"] == "card"]; ok(got and got[0]["items"][0]["text"] == "milk", [e["type"] for e in ev])
ok(c.get("/api/chats/current").json()["chat"]["turns"][-1]["cards"][0]["title"] == "Shop", "saved with the chat")
ok("show_card" in ASKED[0]["sys"] and "start_job" in ASKED[0]["sys"], "told on spoken turns")
ok(tools.show_card("list", "x", "y").startswith("Error"), "no screen outside a web turn")
t = toolguard.current.set({"source": "phone", "emit": print, "cards": []}); ok("cannot see" in tools.show_card("timer", "x", "5 min"), "phone"); toolguard.current.reset(t)

# ---- a timer: no call -> a message; stopped -> nothing ----
card = {**cards.make("timer", "Tea", "1 s"), "seconds": 0.05}
cards.start_timer(card, conv._timer_rings); ok(wait(lambda: SENT) and "Tea" in SENT[-1], SENT)
SENT.clear(); cards.start_timer({**card, "seconds": 0.2}, conv._timer_rings); ok(c.delete("/api/timers/" + card["id"]).json() == {"stopped": True}, "stop"); time.sleep(0.3); ok(not SENT, SENT)

# ---- a job that ends during a call is told there ----
jobs.manager.start()
ok(c.post("/api/call/on", json={}).json() == {"news": False}, "in a call, nothing yet")
out = tools.start_job("compare three things", "Compare"); ok("go on talking" in out, out)
ok(wait(announce.waiting), "the result waits"); ok(not SENT, SENT)
ok(c.post("/api/call/on", json={}).json() == {"news": True}, "the page is told")
ASKED.clear(); ev = turn("/talk/news")
ok(ev[0]["type"] == "user" and ev[0]["news"] == "Compare" and any(e["type"] == "audio" for e in ev) and ev[-1]["type"] == "done", ev[:2])
ok("the result of the job" in ASKED[0]["last"]["content"] and "not from the user" in ASKED[0]["last"]["content"] and ASKED[0]["tools"] == ["show_card"], ASKED[0])
ok(c.get("/api/chats/current").json()["chat"]["turns"][-1]["news"] == "job" and not announce.waiting() and not SENT, "told once")
ok("the result of the job" in conv.messages[-2]["content"], "you can ask about it afterwards")
ok(turn("/talk/news")[-1]["user"] == "", "nothing left: an empty turn")
# it could not be said: once more, then as a message
SOUND[0] = None; announce.offer("Again", "x", lambda: SENT.append("later"))
for _ in range(2): turn("/talk/news"); ok(announce.waiting(), "kept")
turn("/talk/news"); ok(SENT == ["later"] and not announce.waiting(), SENT); SOUND[0] = wav(); SENT.clear()
# you hang up before it was said
announce.offer("Late", "x", lambda: SENT.append("late")); c.post("/api/call/off"); ok(wait(lambda: SENT == ["late"]), SENT); SENT.clear()
# no call: as before
tools.start_job("another one", "Other"); ok(wait(lambda: any("Other" in s for s in SENT)), SENT); jobs.manager.stop()

# ---- only my voice (the model is replaced: the "voice" is the mean of the samples) ----
def fake(x): v = np.array([1.0, 0.1]) if np.abs(x).max() > 0.2 else np.array([0.1, 1.0]); return (v / np.linalg.norm(v)).astype(np.float32)
speaker.vector_of_talk = fake; speaker.vector = lambda a: fake(a) if len(a) >= 16000 else None
r = 16000; tt = np.arange(r * 14) / r; hum = np.sin(2 * np.pi * 150 * tt).astype(np.float32)
me, tv = hum * 0.4, hum * 0.1
F = {"Content-Type": "application/octet-stream"}
ok(c.get("/api/speaker").json()["learned"] is False and speaker.who(me) == ("", ""), "nothing learned")
ok(c.post("/api/speaker/learn", content=me[:r * 3].tobytes(), headers=F).status_code == 400, "too short")
ok(c.post("/api/speaker/learn", content=me.tobytes(), headers={**F, "Origin": "https://evil.example"}).status_code == 403, "not from another site")
ok(c.post("/api/speaker/learn", content=me.tobytes(), headers=F).json()["learned"], "learned"); ok(os.stat(D + "/vp.json").st_mode & 0o777 == 0o600, "private file")
ok(speaker.who(tv) == ("", ""), "off until it is switched on"); mc.live_voice["only_my_voice"] = True
voice_tone.judge = lambda a, t: ""
ok(speaker.who(me[:r * 2])[0] == "me" and speaker.who(tv[:r * 2])[0] == "other" and speaker.who(tv[:4000]) == ("", ""), "me, other, too short")
heard = []; voice.transcribe = lambda a, prompt=None, lang="": (heard.append(1), "hello there")[1]
n = len(conv.cur["log"]); ASKED.clear()
ev = turn("/talk/stream", content=tv[:r * 2].tobytes(), headers=F); ok([e["type"] for e in ev] == ["other_voice", "done"] and not heard and not ASKED and len(conv.cur["log"]) == n, ev)
ev2 = turn("/talk/stream", content=me[:r * 2].tobytes(), headers=F); ok(ev2[-1]["user"] == "hello there", ev2[-1])
rel = live_stt.Relay(None); rel.begin(1); rel._keep((tv[:r * 2] * 32767).astype("<i2").tobytes()); live_stt._relay[0] = rel
d = c.post("/api/live/judge", json={"text": "and now the news at eight"}).json(); ok(d["cue"] is None and server.live_voice.early._now[0] is None and rel.whose[1][0] == "other", d); live_stt._relay[0] = None
ev = turn("/talk/stream?final=" + live_stt._keep("the news at eight", "", "other", "v1"), content=b"", headers=F); ok(ev[0] == {"type": "other_voice", "text": "the news at eight", "id": "v1"}, ev)
d = c.post("/api/live/peek?mode=barge", content=tv[:r * 2].tobytes(), headers=F).json(); ok(d.get("other") and d["backchannel"] or "skip" in d, d)
ok(c.post("/api/speaker/check", content=tv[:r * 2].tobytes(), headers=F).json() == {"who": "other"}, "check")
vid = speaker.who(tv[:r * 2])[1]; k = speaker.status()["pieces"]; ok(c.post("/api/speaker/mine/" + vid, json={}).json()["pieces"] == k + 1 and c.post("/api/speaker/mine/" + vid, json={}).status_code == 404, "that was me, once")
ok(c.delete("/api/speaker").json()["learned"] is False and not os.path.exists(D + "/vp.json") and speaker.who(tv) == ("", ""), "forgotten")

# ---- memory: "forget" needs a real match ----
memstore.add("The user's favourite robot is called Zeki"); memstore.add("The user has a cat")
ok(memstore.forget("the user has a blue bicycle").startswith("No matching"), "never a random note"); ok("Zeki" in memstore.forget("robot Zeki"), "the right one"); ok(len(memstore.items()) == 1, memstore.items())
print("ALL OK")
