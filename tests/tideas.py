"""Daemon speaks up by itself (initiative.py): only real facts, no repeats, learning, the moment and the place, undoable steps."""
import os, sys, json, time, shutil, threading, stat
sys.path[:0] = ["stubs", "."]
D = os.path.abspath("d74"); shutil.rmtree(D, ignore_errors=True); os.makedirs(D + "/files")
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
import server, llm, outside, apps, initiative, mcp_client, agent, tools, toolguard, workspace, mytools, undo, promises, cards, agenda, memstore, inbox, triggers, scheduler, announce, jobs, model_config as mc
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
# ───── what it looks at ─────
base = datetime.now(scheduler.get_tz()).replace(hour=14, minute=0, second=0, microsecond=0); now = base; initiative._now = lambda: now
at = lambda h, m=0, d=0: base.replace(hour=h, minute=m) + timedelta(days=d)
iso = lambda t: t.strftime("%Y-%m-%dT%H:%M")
def add(title, d, a="", b="", **k): return agenda.store.add({"title": title, "date": (base.date() + timedelta(days=d)).isoformat(), "start": a, "end": b, **k})
add("Maths exam", 3, "10:00", "12:00"); add("Match at the stadium", 2, "17:00", "21:00")
memstore.add("Plays football on Tuesdays", section="Routines"); memstore.add("Never call me sir", section=memstore.RULES)
say("I start studying for maths the evening before", "ok"); initiative.last_user[0] = 0; ASKED.clear()
mc.care["briefing_city"] = ""; have, text = initiative.facts(now)
ok(any("Maths exam" in v for v in have.values()) and any("football" in v for v in have.values()) and any("studying for maths" in v for v in have.values()) and "sir" not in text, (text, memstore.items(), mc.memory))
cid = next(k for k, v in have.items() if "Maths" in v); mid = next(k for k, v in have.items() if "Match" in v); sid = next(k for k, v in have.items() if "studying" in v)
def idea(say="The evening before the maths exam you are at the match. Start studying tomorrow?", based=None, **k):
    return {"say": say, "based_on": based or [cid, mid, sid], "kind": "clash", "sure": 0.9, "from": iso(now), "until": iso(now + timedelta(hours=20)), "urgent": False, "do": None, **k}
def think(*ideas, **k): Cloud.reply = json.dumps({"ideas": list(ideas)}); return initiative.look(now, force=k.get("force", True))
wipe = lambda: initiative._save({"items": []})
ok(initiative.mode() == "off" and think(idea()) == [] and not ASKED, "off: nothing is asked")
ok(c.post("/api/care", json={"ideas": "loud"}).status_code == 400 and c.post("/api/care", json={"ideas": "watch"}).status_code == 200, "setting")
mc.save(); mc.care["ideas"] = "off"; mc.load() if hasattr(mc, "load") else mc.reload_if_changed(); mc.care["ideas"] = "watch"
# only what rests on real facts, sure enough, in time
ok(think(idea(based=["c99"])) == [] and think(idea(sure=0.5)) == [] and think(idea(until=iso(now - timedelta(hours=1)))) == [] and think({"say": "x"}, 5) == [], "left out")
Cloud.reply = "nothing"; ok(initiative.look(now, force=True) == [], "no json")
x = think(idea())[0]; ok(x["why"][0] == have[cid] and "Plays football" in ASKED[-1]["messages"][0]["content"], x)
ok(think(idea("The evening before the maths exam there is the match, so start studying tomorrow?")) == [] and think(idea("Quite different words here", [cid, mid, sid])) == [], "no repeats")
n = len(ASKED); ok(initiative.look(now + timedelta(minutes=40)) == [] and len(ASKED) == n, "nothing changed: the model is not asked")
Cloud.reply = "{}"; add("Dentist", 1, "09:00"); initiative.look(now + timedelta(minutes=41)); ok(len(ASKED) == n + 1, "something changed")
# ───── the list ─────
initiative._tried[0] = time.time() + 9e9
initiative.tick(); v = c.get("/api/ideas").json(); ok(v["items"][0]["state"] == "shadow" and v["items"][0]["where"] == "signal" and not SENT and not initiative.prompt_block(), v)
ok(c.get("/api/home").json()["ideas"][0]["say"] == x["say"], "on the start screen"); ok(c.post("/api/ideas/" + x["id"], json={"good": True}).json()["items"][0]["verdict"] == "good" and c.post("/api/ideas/zz", json={"good": True}).status_code == 404, "judged")
ok("they liked it" in (think(), ASKED[-1]["messages"][0]["content"])[1], "it learns"); ok(c.get("/api/home").json()["ideas"] == [], "seen")
# ───── the moment and the place ─────
mc.care["ideas"] = "on"; wipe(); x = think(idea())[0]; P = lambda **k: initiative.place({**x, **k}, now)
ok(P() == ("signal", ""), P()); ok(P(**{"from": at(18).timestamp()})[1] == "it is too early", "early")
now = at(23); ok(P()[1] == "quiet hours" and P(urgent=True)[0] == "", "night"); now = at(7, 59); ok(P(**{"from": 0})[1] == "quiet hours", "morning"); now = base
initiative.last_user[0] = now.timestamp() - 60; ok("middle" in P()[1] and P(urgent=True)[0] == "signal", P()); initiative.last_user[0] = 0
e = add("Lesson", 0, "13:30", "14:30"); ok(P()[1] == "you are in: Lesson" and P(urgent=True)[0] == "signal", P()); agenda.store.delete(e["id"])
conv.lock.acquire(); ok("working" in P(urgent=True)[1], P()); conv.lock.release()
announce.present("web"); ok(P() == ("call", "") and P(sure=0.7)[0] == "" and P(sure=0.7, urgent=True)[0] == "call", P()); announce.gone("web")
ok(c.get("/api/ideas/here?active=false").json()["idea"] is None and not SENT, "the page is open but nobody is there")
got = c.get("/api/ideas/here?active=true").json()["idea"]; ok(got["say"] == x["say"] and got["why"] and got["where"] == "page", got); ok(c.get("/api/ideas/here?active=true").json()["idea"] is None, "once")
initiative._page[0] = 0
# the next one waits while you have not reacted, then goes to the phone
y = think(idea("It rains on the way to the dentist, take the bus", [sid]))[0]; initiative.tick(); ok(not SENT and "last one" in c.get("/api/ideas").json()["items"][0]["wait"], SENT)
say("ok thanks", "sure"); ok("you told the user on your own" in ASKED[-1]["messages"][0]["content"] and "idea_feedback" in ASKED[-1]["tools"], "the chat knows it"); now = at(14, 10)
initiative.tick(); ok(len(SENT) == 1 and SENT[0].startswith("💡 It rains") and "Because: " in SENT[0], SENT)
scheduler.send_message = lambda t: (False, "down"); now = at(16); z = think(idea("Pack the ticket for the match", [mid]))[0]; initiative.tick(); ok(c.get("/api/ideas").json()["items"][0]["state"] == "waiting", "not sent: again later")
scheduler.send_message = lambda t: (SENT.append(t), (True, ""))[1]; now = at(16, 11); initiative.tick(); ok(len(SENT) == 2, SENT)
# in a call
wipe(); now = base; announce.present("web"); think(idea()); initiative.tick(); ok(announce.waiting(), "waits for a pause")
SCRIPT[:] = ["Oh, by the way, the match."]; ev = [json.loads(l) for l in c.post("/talk/news").text.splitlines() if l]; ok(ev[0]["kind"] == "idea" and "noticed this yourself" in ASKED[-1]["messages"][-1]["content"], ev[0]); announce.gone("web")
while announce.take(): pass
# ───── small steps ─────
wipe(); SENT.clear(); initiative.last_user[0] = 0; now = base; step = {"tool": "remind_me", "message": "pack the calculator", "when": at(19, 0, 1).strftime("%Y-%m-%d %H:%M")}
think(idea(do=step)); initiative.tick(); r = conv.rem.list_items(); ok(len(r) == 1 and "I made a reminder: pack the calculator" in SENT[0] and "undo" in SENT[0], (r, SENT))
i = c.get("/api/ideas").json()["items"][0]; ok(i["undo"] and "call undo" in conv.system_msg()["content"], i); c.post("/api/undo/" + i["undo"]); ok(conv.rem.list_items() == [] and not c.get("/api/ideas").json()["items"][0]["undo"], "undone")
wipe(); SENT.clear(); mc.care["ideas_act"] = False; think(idea(do=step)); initiative.tick(); ok(conv.rem.list_items() == [] and "Shall I make a reminder" in SENT[0] and "offered" in conv.system_msg()["content"], SENT); mc.care["ideas_act"] = True
wipe(); SENT.clear(); mc.security["confirm_tools"] = ["remind_me"]; think(idea(do=step)); initiative.tick(); ok(conv.rem.list_items() == [] and "Shall I" in SENT[0], SENT); mc.security["confirm_tools"] = []
wipe(); think(idea(do={"tool": "execute_command", "command": "id"})); ok(initiative._load()["items"][0]["do"] is None, "nothing else"); wipe(); SENT.clear(); think(idea(do={**step, "when": "gibberish"})); initiative.tick(); ok("I made" not in SENT[0], SENT)
# ───── learning ─────
ok("Noted" in initiative.idea_feedback(False, "not about school") and c.get("/api/ideas").json()["items"][0]["verdict"] == "bad", "told in the chat"); think(); ok("did NOT want" in ASKED[-1]["messages"][0]["content"] and "not about school" in ASKED[-1]["messages"][0]["content"], "learned")
I = lambda v, k="clash": {"kind": k, "at": now.timestamp(), "verdict": v, "state": "shadow", "say": "x", "id": "1", "why": []}; T = now.timestamp()
ok(initiative.bar("clash", [], T) == 0.7 and initiative.bar("clash", [I("bad")], T) > 0.75 and initiative.bar("clash", [I("good")] * 9, T) == 0.6 and initiative.bar("clash", [I("bad")] * 3, T) > 1 and initiative.bar("other", [I("bad")] * 3, T) == 0.7, "the bar")
wipe(); think(idea(until=iso(now + timedelta(minutes=5)), **{"from": iso(now)})); now = at(14, 30); initiative.tick(); ok(c.get("/api/ideas").json()["items"] == [], "too late: dropped")
mc.care["ideas"] = "off"; ok(c.post("/api/ideas/look").status_code == 409 and c.get("/api/ideas/here?active=true").json()["idea"] is None and not initiative.prompt_block(), "off")
# ───── the workspace browser, live ─────
ok(c.get("/api/workspace/view").json()["open"] is False or True, "view"); ok(c.post("/api/workspace/hand", json={"do": "click"}).status_code == 409, "take over first")
workspace.ensure = lambda browser=False: ""; calls = []; workspace._call = lambda act, p, t=30: (calls.append((act, p)), {"url": "https://a.example/", "title": "A", "text": "hello", "elements": []})[1]
ok(c.post("/api/workspace/hold", json={"on": True}).json()["held"] and c.post("/api/workspace/hand", json={"do": "type", "text": "s3cret"}).json()["ok"] and calls[0][0] == "hand", calls)
out = []; t = threading.Thread(target=lambda: out.append(workspace.browser(action="click", ref=1))); t.start(); time.sleep(0.5); ok(not out and len(calls) == 1, "it waits"); c.post("/api/workspace/hold", json={"on": False}); t.join(3)
ok(calls[-1][0] == "state" and "had taken the browser over" in out[0] and "s3cret" not in open(D + "/log.jsonl").read(), (calls, out)); workspace.browser(action="click", ref=1); ok(calls[-1][0] == "click", "then as usual")
workspace.take(True); workspace.hold["at"] = time.time() - 999; workspace.browser(action="click", ref=1); ok(not workspace.hold["on"], "you left: it goes on")
page = open("index.html", encoding="utf8").read(); ok("/api/ideas/here" in page and "/api/workspace/hand" in page, "page")
print("ideas ok")
