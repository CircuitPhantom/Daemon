"""The start screen (home.py): what it says about today, what comes next, what was done, and that one broken part does not take it down."""
import os, sys, shutil, json, time
sys.path[:0] = ["stubs", "."]
shutil.rmtree("home63", ignore_errors=True); os.makedirs("home63")      # tasks and runs live next to config.yaml: none of the other tests'
os.environ.update(DAEMON_CONFIG=os.path.abspath("home63/cfg63.yaml"), DAEMON_CHATS="chats63", DAEMON_MEMORY="mem63.json", DAEMON_REMINDERS="rem63.json", DAEMON_CALENDAR="cal63.json")
for f in ("mem63.json", "rem63.json", "cal63.json"):
    if os.path.exists(f): os.remove(f)
shutil.rmtree("chats63", ignore_errors=True)
def ok(c, m=""):
    if not c: print("FAIL", m); sys.exit(1)
from datetime import datetime, timedelta
import server, model_config as mc, home, scheduler, chats, jobs, promises, monitor, routines
from fastapi.testclient import TestClient
mc.care["briefing_city"] = ""
now = datetime.now(scheduler.get_tz())
D = lambda n: (now.date() + timedelta(days=n)).isoformat()
with TestClient(server.app) as c:
    e = c.get("/api/home").json()
    ok(e["ahead"] == [] and e["done"] == [] and e["chats"] == [] and e["today"] == D(0), e)
    ok(e["start"] <= e["now"] < e["end"] and 23 * 3600 <= e["end"] - e["start"] <= 25 * 3600, e)
    c.post("/api/calendar", json={"title": "Exam", "date": D(1), "start": "09:00", "end": "10:30"})
    c.post("/api/calendar", json={"title": "Holiday", "date": D(1)})
    c.post("/api/calendar", json={"title": "Far away", "date": D(30)})
    c.post("/api/reminders", json={"text": "charge the station", "when": "in 2 days"})
    ok(c.post("/api/tasks", json={"name": "News", "prompt": "news", "cron": "0 8 * * *"}).status_code == 200, "task")
    ok(c.post("/api/tasks", json={"name": "Often", "prompt": "x", "cron": "* * * * *"}).status_code == 200, "task")
    real = promises.items; promises.items = lambda: [{"id": "p1", "what": "look at the roof", "day": D(1)}, {"id": "p2", "what": "later", "day": D(20)}]
    server.conv.sched._runs.insert(0, {"id": now.strftime("%Y%m%d-000000-ab12"), "task_id": "t", "task_name": "News", "status": "error"})
    ch = chats.new("PCB layout"); chats.add_turn(ch, "hi", "hello", "", []); chats.save(ch)
    e = c.get("/api/home").json()
    names = [x["text"] for x in e["ahead"]]
    ok("Far away" not in names and "later" not in names, names)
    d1 = [x["text"] for x in e["ahead"] if x["day"] == D(1) and x["kind"] != "task"]
    ok(d1 == ["Holiday", "look at the roof", "Exam"] or d1 == ["look at the roof", "Holiday", "Exam"], ("without a time first", d1))
    ex = next(x for x in e["ahead"] if x["text"] == "Exam")
    ok(datetime.fromtimestamp(ex["at"], now.tzinfo).strftime("%H:%M") == "09:00" and ex["end"] - ex["at"] == 5400, ex)
    ok(names.count("News") >= 1 and 1 <= names.count("Often") <= home.MANY and sum(x["text"] == "Often" and not x["again"] for x in e["ahead"]) == 1, names)
    ok("charge the station" in names, names)
    ok(e["ran"][0]["at"] == e["start"] and e["ran"][0]["ok"] is False and e["done"][0]["text"] == "News", e["ran"])
    ok([x["title"] for x in e["chats"]] == ["PCB layout"], e["chats"])
    promises.items = lambda: 1 / 0
    ok("Exam" in [x["text"] for x in c.get("/api/home").json()["ahead"]], "one broken part")
    promises.items = real
    s = c.get("/api/home/system").json()
    ok(any(x["key"] == "disk" for x in s["checks"]) and s["uptime"] >= 0 and s["weather"] == "", s)
    routines.weather = lambda city: "Istanbul: Clear +9°C"; mc.care["briefing_city"] = "Istanbul"
    c.get("/api/home/system"); time.sleep(0.3)
    ok(c.get("/api/home/system").json()["weather"] == "Istanbul: Clear +9°C", "weather comes in the background")
page = open("index.html", encoding="utf8").read()
ok("VOICE_EXAMPLES" not in page and "/api/home" in page, "the page uses it")
print("home ok")
