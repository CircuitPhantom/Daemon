"""What is said in reminder and plan calls: written by the model from the facts, and the plain sentence when that does not work."""
import os, sys, shutil, time, json
sys.path[:0] = ["stubs", "."]
shutil.rmtree("home64", ignore_errors=True); os.makedirs("home64")
os.environ.update(DAEMON_CONFIG=os.path.abspath("home64/cfg.yaml"), DAEMON_CHATS="home64/chats", DAEMON_MEMORY="home64/mem.json", DAEMON_REMINDERS="home64/rem.json", DAEMON_CALENDAR="home64/cal.json")
def ok(c, m=""):
    if not c: print("FAIL", m); sys.exit(1)
import types
from datetime import datetime, timedelta
import server, model_config as mc, spoken, agenda, reminders, scheduler, twilio_call as tc, phone_bridge as pb, llm, routines
ASKED, SAID, RINGS = [], ["Hey, those RP2040 boards still want ordering. Got a minute for it now?"], []
class Fake:
    def chat(self, model=None, messages=None, **k):
        ASKED.append(messages)
        if isinstance(SAID[0], Exception): raise SAID[0]
        if callable(SAID[0]): SAID[0]()
        return types.SimpleNamespace(message=types.SimpleNamespace(content=SAID[0] if isinstance(SAID[0], str) else ""))
llm.Client = Fake
tc.place_talk_call = lambda greeting, notice="": (RINGS.append((greeting, notice)), (True, "ok"))[1]
tc.configured = lambda: True
mc.stt_cloud["language"] = "en"; mc.care["briefing_city"] = ""
now = datetime.now(scheduler.get_tz()); today = now.date().isoformat()

# ---- a reminder ----
agenda.store.add({"title": "Team meeting", "date": today, "start": "23:59"})
mc.notify["twilio_reminders"] = True
x = {"id": "a", "text": "order the RP2040 boards", "due": time.time()}
ok(reminders.Reminders._deliver(x, time.time()), "delivered")
ok(RINGS[-1] == (SAID[0], "Reminder: order the RP2040 boards"), RINGS)
sys_, facts = ASKED[-1][0]["content"], ASKED[-1][1]["content"]
ok("order the RP2040 boards" in facts and "Team meeting" in facts and now.strftime("%A") in facts and "Speak English" in sys_, facts)
# it forgot what it is about, is down, says nothing, never ends: the plain sentence
spoken.WAIT = 0.5
for bad in ("Hello! How is it going?", RuntimeError("503"), "", "boards " * 200, lambda: time.sleep(2)):
    SAID[0] = bad; t0 = time.time(); reminders.Reminders._deliver(dict(x), time.time())
    ok(RINGS[-1][0] == "Reminder. order the RP2040 boards" and time.time() - t0 < 1.5, (bad, RINGS[-1]))
spoken.WAIT = 5
SAID[0] = '"**Boards**: [cheerful] order them  now."'; reminders.Reminders._deliver(dict(x), time.time()); ok(RINGS[-1][0] == "Boards: order them now.", RINGS[-1])
# without calls for reminders nothing is asked
n = len(ASKED); mc.notify["twilio_reminders"] = False; reminders.Reminders._deliver(dict(x), time.time()); ok(len(ASKED) == n, "no call, no model")

# ---- the morning plan: the message stays exact, the call is written ----
sent = []; scheduler.send_message = lambda t: (sent.append(t), (True, "ok"))[1]
mc.calendar_cfg["briefing_call"] = True
agenda.store.add({"title": "Physics exam", "date": today, "start": "10:00", "end": "11:20", "notes": "bring the calculator"})
SAID[0] = "Morning! Exam at ten, so the calculator comes with you. Anything you want to move?"
r = agenda.store.brief()
ok(r["call"] and RINGS[-1][0] == SAID[0] and r["said"] == SAID[0], r)
ok("bring the calculator" in ASKED[-1][1]["content"] and "10:00 to 11:20" in ASKED[-1][1]["content"] and "The day after" in ASKED[-1][1]["content"], ASKED[-1][1]["content"])
ok("Physics exam" in sent[-1] and SAID[0] not in sent[-1] and "calculator" in RINGS[-1][1], (sent, RINGS[-1]))
SAID[0] = RuntimeError("down"); r = agenda.store.brief(); ok(r["call"] and "Physics exam" in RINGS[-1][0] and RINGS[-1][0].endswith("change?"), RINGS[-1])

# ---- an event whose message could not be sent: written only when it rings ----
mc.notify["twilio_fallback"] = True; SAID[0] = "The physics exam starts in ten minutes."; n = len(ASKED)
fn = lambda: spoken.write("event", "Physics exam at 10:00", "plain", "Physics exam")
ok(scheduler.urgent("x", fn) == (True, "ok") and len(ASKED) == n, "sent: no call")
scheduler.send_message = lambda t: (False, "down")
ok(scheduler.urgent("the event", fn, 10 ** 6)[0] and RINGS[-1] == (SAID[0], "the event"), RINGS[-1])

# ---- the greeting of a call is streamed, sentence by sentence ----
import eleven_stream as es, threading
OUT, SAY = [], []
class S:
    def say(self, text, cancel):
        SAY.append(text)
        if text == "Broken.": raise es.StreamError("x")
        yield b"\0" * 480
    def finish(self, cancel): return iter(())
    def close(self): SAY.append("closed")
es.usable = lambda web=False: True; es.Stream = S
c = pb.Call.__new__(pb.Call); c.__dict__.update(closed=False)
c.play_pcm = lambda pcm, rate: OUT.append(rate); c.play_wav = lambda w: OUT.append(w); pb.backend.speak = lambda t: t
c.say("Morning! Exam at ten. Broken. The rest."); ok(SAY == ["Morning!", "Exam at ten.", "Broken.", "closed"] and OUT == [24000, 24000, "Broken. The rest."], (SAY, OUT))
print("spoken ok")
