"""Tools Daemon makes (mytools.py), undo (undo.py), buttons and ticks on cards, promises (promises.py)."""
import os, sys, json, time, shutil, threading, stat
sys.path[:0] = ["stubs", "."]
D = os.path.abspath("d63"); shutil.rmtree(D, ignore_errors=True); os.makedirs(D + "/files")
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
import server, llm, tools, toolguard, workspace, mytools, undo, promises, cards, agenda, memstore, inbox, triggers, scheduler, announce, jobs, model_config as mc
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
mc.available_tools[:] = [tools.available_functions[n] for n in ("make_tool", "undo", "show_card", "calendar_add", "calendar_update", "calendar_delete", "inbox_add", "inbox_delete", "remind_me", "cancel_reminder", "write_file", "send_message", "start_job")]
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

# ───── its own tools ─────
CODE = "import json\ndef run(city, days=2):\n    print('looking')\n    return f'{city} for {days} days'"
mk = dict(name="Trip", what="Plans a trip", args="city: text - where to; days: number = 2", code=CODE, test='{"city": "Izmir"}')
ev, t, seen = say("make a trip tool", [call("make_tool", **mk)], "done", answer=True)
ok("my_trip is a tool now" in t[0]["output"] and "looking\nIzmir for 2 days" in t[0]["output"], t)
ok("def run(city" in seen[0]["detail"] and "Izmir for 2 days" in seen[0]["detail"] and "my_trip" in seen[0]["args"], seen)
ok(any(e["type"] == "approve" and "def run" in e["detail"] for e in ev), "the page shows the code")
fn = mytools.tool_fns()[0]; ok(fn.schema["function"]["parameters"]["required"] == ["city"] and llm.tool_schema(fn) == fn.schema, fn.schema)
ev, t, _ = say("trip to Van", [call("my_trip", city="Van", days="3")], "ok"); ok(t[0]["output"] == "looking\nVan for 3 days", t); ok("my_trip" in ASKED[-1]["tools"], "offered")
ok(fn() == "Error: city is missing" and fn(city="x", nonsense=1).endswith("x for 2 days"), fn(city="x"))
# a new version: the old one works until you said yes; no: it stays
new = {**mk, "code": CODE.replace("looking", "v2")}
_, t, _ = say("change it", [call("make_tool", **new)], "x", answer=False); ok("not saved" in t[0]["output"] and "looking" in mytools.tool_fns()[0](city="a") and not mytools.get("trip").get("draft"), t)
_, t, _ = say("change it", [call("make_tool", **new)], "x", answer=True); ok(mytools.tool_fns()[0](city="a").startswith("v2"), t)
ev, t, _ = say("undo that", [call("undo")], "x"); ok("as it was" in t[0]["output"] and "looking" in mytools.tool_fns()[0](city="a"), t)
# no answer: a draft that waits in the settings
toolguard.ask, real = (lambda *a, **k: (False, "no answer within 1 s")), toolguard.ask
_, t, _ = say("another", [call("make_tool", **{**mk, "name": "other"})], "x"); toolguard.ask = real
ok("draft" in t[0]["output"] and len(mytools.tool_fns()) == 1, t)
v = next(x for x in c.get("/api/mytools").json()["tools"] if x["id"] == "other"); ok(not v["on"] and v["draft"]["code"] == CODE and v["now"] is None, v)
ok(c.patch("/api/mytools/other", json={"approve": 1}).status_code == 409, "only the draft that was shown"); ok(c.patch("/api/mytools/other", json={"approve": v["draft"]["made"]}, headers={"Origin": "https://evil.example"}).status_code == 403, "own page")
ok(c.patch("/api/mytools/other", json={"approve": v["draft"]["made"]}).status_code == 200 and len(mytools.tool_fns()) == 2, "approved later")
c.patch("/api/mytools/other", json={"on": False}); ok(len(mytools.tool_fns()) == 1, "off"); c.delete("/api/mytools/other"); ok(c.delete("/api/mytools/other").status_code == 404, "deleted")
for bad, why in (({"code": "def go(): pass"}, "must define run"), ({"code": "def run(:"}, "syntax"), ({"args": "x: thing"}, "cannot read"), ({"name": "a b"}, "name needs"), ({"code": "def run(city, days, more): pass"}, "needs more"),
                 ({"code": "def run(city, days): return 1/0"}, "try failed"), ({"test": "{}"}, "city is missing"), ({"what": ""}, "say what")):
    out = mytools.make_tool(**{**mk, "name": "bad", **bad}); ok(why in out and mytools.get("bad") is None, (bad, out))
workspace.ensure = lambda: "it is off"; out = mytools.make_tool(**{**mk, "name": "bad"}); ok("not about the code" in out and mytools.get("bad") is None, out); workspace.ensure = lambda: ""
ok("def run(city" in mytools.make_tool("trip", code="show") and "Error" in mytools.make_tool("nope", code="show"), "show")
ok("ZeroDivisionError" in mytools.execute("def run():\n    return 1/0", {})[1], mytools.execute("def run():\n    return 1/0", {}))
ok(mytools.execute("import time\ndef run(): time.sleep(9)", {}, 1) == (False, "Error: stopped after 1 s"), "time limit")
# when commands in the workspace need your OK, you are asked before the try, and only once
mc.security["confirm_tools"] = ["ws_run"]
_, t, seen = say("third", [call("make_tool", **{**mk, "name": "third"})], "x", answer=True); ok(len(seen) == 1 and seen[0]["detail"] == CODE and "is a tool now" in t[0]["output"], (seen, t)); mc.security["confirm_tools"] = []
mc.workspace_cfg["enabled"] = False; ok(mytools.tool_fns() == [], "no workspace, no tools"); mc.workspace_cfg["enabled"] = True

# ───── undo ─────
_, t, _ = say("add", [call("calendar_add", title="Dentist", date="tomorrow", time="10:00"), call("inbox_add", text="buy a fuse")], "x")
ok(len(agenda.store._events) == 1 and t[0]["undo"] and t[1]["undo"], t)
ok(c.get("/api/chats/current").json()["chat"]["turns"][-1]["tools"][0]["undo"] == t[0]["undo"], "kept with the chat")
_, t2, _ = say("undo that", [call("undo")], "x"); ok(not agenda.store._events and not inbox.items(), t2); ok("Dentist" in t2[0]["output"] and "fuse" in t2[0]["output"], "both of that answer")
eid = agenda.store.add({"title": "Exam", "date": "tomorrow", "start": "9:00"})["id"]
_, t, _ = say("move", [call("calendar_update", id=eid, time="11:00")], "x"); ok(agenda.store.get(eid)["start"] == "11:00", "moved")
r = c.post("/api/undo/" + t[0]["undo"], json={}).json(); ok(r["done"] and agenda.store.get(eid)["start"] == "09:00" and t[0]["undo"] not in r["open"], r); ok(c.post("/api/undo/" + t[0]["undo"], json={}).status_code == 404, "once")
_, t, _ = say("move", [call("calendar_update", id=eid, time="12:00")], "x"); agenda.store.update(eid, {"title": "Exam 2"})
r = c.post("/api/undo/" + t[0]["undo"], json={}).json(); ok(not r["done"] and "changed again" in r["text"] and agenda.store.get(eid)["title"] == "Exam 2", r)
_, t, _ = say("delete", [call("calendar_delete", id=eid)], "x"); ok(not agenda.store._events, "deleted"); say("back", [call("undo")], "x"); ok(agenda.store.get(eid)["title"] == "Exam 2", "brought back")
say("remind", [call("remind_me", message="water", when="in 2 hours")], "x"); say("cancel", [call("cancel_reminder", message="water")], "x"); ok(not conv.rem.list_items(), conv.rem.list_items())
say("undo", [call("undo")], "x"); ok(conv.rem.list_items()[0]["text"] == "water", "reminder back")
say("r", [call("remember", fact="The user likes tea")], "x"); say("f", [call("forget", fact="likes tea")], "x"); ok(not memstore.items(), "gone"); say("u", [call("undo", what="memory")], "x"); ok(len(memstore.items()) == 1, "memory back")
_, t, _ = say("w", [call("write_file", file="a.txt", content="one")], "x"); say("w", [call("write_file", file="a.txt", content="two")], "x"); say("u", [call("undo")], "x"); ok(open(D + "/files/a.txt").read() == "one", "old text")
r = c.post("/api/undo/" + t[0]["undo"], json={}).json(); ok(r["done"] and not os.path.exists(D + "/files/a.txt"), r)
# what cannot be undone never makes it undo something older
say("a", [call("inbox_add", text="keep me")], "x"); say("m", [call("send_message", text="hello")], "x")
_, t, _ = say("u", [call("undo")], "x"); ok("annot be undone" in t[0]["output"] and "keep me" in t[0]["output"] and len(inbox.items()) == 1, t)
_, t, _ = say("u", [call("undo", what="the note keep me")], "x"); ok(not inbox.items(), t); _, t, _ = say("u", [call("undo", what="unicorn")], "x"); ok("Nothing like that" in t[0]["output"], t)
ok(undo.undo("list") and oct(os.stat(undo.path()).st_mode & 0o777) == "0o600", "list")
# a job: cancelled. A failed tool leaves nothing to undo
_, t, _ = say("job", [call("start_job", task="x", title="Find")], "x"); r = c.post("/api/undo/" + t[0]["undo"], json={}).json(); ok(r["done"] and jobs.manager.list()[0]["status"] == "cancelled", r)
_, t, _ = say("bad", [call("calendar_add", title="", date="tomorrow")], "x"); ok("undo" not in t[0], t)

# ───── cards: buttons and ticks ─────
ok(cards.parse_buttons("Yes | No|Yes| More => Tell me more about it") == [{"label": "Yes"}, {"label": "No"}, {"label": "More", "say": "Tell me more about it"}], cards.parse_buttons("Yes | No"))
ev, _, _ = say("list", [call("show_card", kind="list", title="Shop", content="milk\nbread", buttons="Order it | Not now")], "x")
card = next(e["card"] for e in ev if e["type"] == "card"); ok(card["buttons"][0]["label"] == "Order it", card)
ok(c.post(f"/api/cards/{card['id']}/tick", json={"index": 1, "done": True}).status_code == 200 and c.post(f"/api/cards/{card['id']}/tick", json={"index": 9, "done": True}).status_code == 404 and c.post("/api/cards/nope/tick", json={"index": 0, "done": True}).status_code == 404, "tick")
turn = next(t for t in reversed(c.get("/api/chats/current").json()["chat"]["turns"]) if t.get("cards")); ok(turn["cards"][0]["items"][1]["done"] is True, "saved")
say("what is left?"); last = ASKED[-1]["messages"][-1]["content"]; ok('ticked "bread"' in last and last.endswith("what is left?"), last); ok(c.get("/api/chats/current").json()["chat"]["turns"][-1]["user"] == "what is left?", "you do not see the note")
say("and now?"); ok("ticked" not in ASKED[-1]["messages"][-1]["content"], "told once")
import chats; ok(any("[ ] milk; [x] bread" in str(m.get("content")) for m in chats.context_messages(conv.cur)), "known when the chat is opened again")

# ───── promises ─────
now = datetime(2026, 12, 22, 14, 0, tzinfo=scheduler.get_tz()); promises._now = lambda: now
ASKED.clear(); ok(promises.look("What time is it?") == [] and not ASKED, "the model is not asked about everything")
ok(promises.look("I'll do it tomorrow", ["remind_me"]) == [] and not ASKED, "a reminder is set already")
Cloud.reply = 'Sure: {"items": [{"what": "check the antenna", "day": "2026-12-23", "question": "Did you get to the antenna?"}]}'
p = promises.look("I'll check the antenna tomorrow"); ok(p[0]["day"] == "2026-12-23" and "2026-12-24" in ASKED[-1]["messages"][0]["content"], (p, ASKED))
Cloud.reply = Cloud.reply.replace("2026-12-23", "2026-12-24"); promises.look("I will check the antenna on thursday then"); ok(len(promises.items()) == 1 and promises.items()[0]["day"] == "2026-12-24", promises.items())
SENT.clear(); d = lambda day, h, m=0: datetime(2026, 12, day, h, m, tzinfo=scheduler.get_tz())
ok(not promises.tick(d(23, 20)) and not promises.tick(d(24, 19, 29)) and not SENT, "not yet")
real = time.time; ok(promises.tick(d(24, 19, 30)) == "Did you get to the antenna?" and SENT == ["Did you get to the antenna?"] and not promises.tick(d(24, 19, 31)) and not promises.items(), "asked once")
x = promises._read(); x[0]["asked"] = int(time.time()); promises._write(x); ok("Did you get to the antenna?" in conv.system_msg()["content"], "it knows what it asked")
Cloud.reply = '{"items": [{"what": "call grandma", "day": "2026-12-22", "question": "Did you call her?"}]}'; now = d(22, 21); promises.look("bugün ararım, yarın ararım"); ok(promises.items()[0]["day"] == "2026-12-23", "said in the evening: asked tomorrow")
announce.present("web"); SENT.clear(); promises.tick(d(23, 20)); ok(announce.waiting() and not SENT, "in a call it is said there")
with c.stream("POST", "/talk/news") as r: ev = [json.loads(x) for x in r.iter_lines() if x]
ok(ev[0]["kind"] == "promise" and "call grandma" in ASKED[-1]["messages"][-1]["content"], ev[0]); announce.gone("web")
Cloud.reply = '{"items": [{"what": "old thing", "day": "2026-12-22", "question": "?"}, {"what": "", "day": "x"}, 5]}'; now = d(22, 10); promises.look("I will do the old thing"); SENT.clear(); promises.tick(d(28, 20)); ok(not SENT and not promises.items(), "too late: not asked")
Cloud.reply = "no json"; ok(promises.look("I will see") == [], "no answer")
Cloud.reply = '{"items": [{"what": "fix the lamp", "day": "2026-12-25", "question": "Lamp?"}]}'; say("I will fix the lamp on friday"); ok(wait(promises.items), "found after a message")
pid = c.get("/api/promises").json()["items"][0]["id"]; ok(c.delete("/api/promises/" + pid).json()["items"] == [] and c.delete("/api/promises/" + pid).status_code == 404, "deleted")
mc.care["promises"] = False; ok(promises.look("I will fix the lamp tomorrow") == [], "off")
print("ALL OK")
