"""The start screen of the dashboard: your day on one line, what comes next, what Daemon did, and how it is doing.

/api/home is quick (files and memory only); /api/home/system asks the machine and may take a second.
"""
import threading
import time
from datetime import date, datetime, timedelta

from fastapi import APIRouter

import agenda
import apps
import chats
import conversation as conv
import initiative
import jobs
import model_config
import monitor
import promises
import reminders
import routines
import scheduler

router = APIRouter()
DAYS = 7                    # how far "coming up" looks
MANY = 6                    # a task that runs more often than this in a day is not drawn run by run
_wx = {"city": "", "text": "", "at": 0.0, "busy": False}


def _part(name, fn, default):
    """One broken list must not take the start screen with it."""
    try:
        return fn()
    except Exception as e:
        print(f"[home] {name}: {type(e).__name__}: {e}")
        return default


def _at(day, hhmm, tz):
    h, m = map(int, hhmm.split(":"))
    return datetime(day.year, day.month, day.day, h, m, tzinfo=tz)


def _events(now):
    out, tz = [], now.tzinfo
    for e in agenda.store.between(now.date().isoformat(), (now.date() + timedelta(days=DAYS)).isoformat()):
        d = date.fromisoformat(e["date"])
        x = {"kind": "event", "id": e["id"], "text": e["title"], "day": e["date"], "at": None, "end": None}
        if e["start"]:
            x["at"] = _at(d, e["start"], tz).timestamp()
            if e["end"]:
                x["end"] = max(x["at"], _at(d, e["end"], tz).timestamp())
        out.append(x)
    return out


def _reminders(now):
    out = []
    for r in conv.rem.list_items():
        if r.get("said"):                                     # it was due already and waits for your "done"
            out.append({"kind": "reminder", "id": r["id"], "text": r["text"] + " (not done yet)", "day": now.date().isoformat(), "at": max(r["next"], now.timestamp()), "end": None})
            continue
        t = datetime.fromtimestamp(r["due"], now.tzinfo)
        if (t.date() - now.date()).days <= DAYS:
            out.append({"kind": "reminder", "id": r["id"], "text": r["text"], "day": t.date().isoformat(), "at": r["due"], "end": None})
    return out


def _tasks(now):
    """The next run of each task, and the other runs of today."""
    out, midnight = [], datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), now.tzinfo)
    with conv.sched._lock:
        todo = [(t["id"], t["name"], conv.sched._crons[t["id"]]) for t in conv.sched.list_tasks() if t["enabled"]]
    for tid, name, cron in todo:
        t, n = cron.next_after(now), 0
        while t is not None and (n == 0 or t < midnight) and n < MANY:
            if (t.date() - now.date()).days <= DAYS:
                out.append({"kind": "task", "id": tid, "text": name, "day": t.date().isoformat(), "at": t.timestamp(), "end": None, "again": n > 0})
            t, n = cron.next_after(t), n + 1
    return out


def _promises(now):
    return [{"kind": "promise", "id": p["id"], "text": p["what"], "day": max(p["day"], now.date().isoformat()), "at": None, "end": None}
            for p in promises.items() if (date.fromisoformat(p["day"]) - now.date()).days <= DAYS]


def _run_time(run, tz):
    """When a run started: its id begins with the time (20261223-210000-...)."""
    digits = "".join(ch for ch in run["id"] if ch.isdigit())[:14]
    return datetime.strptime(digits, "%Y%m%d%H%M%S").replace(tzinfo=tz).timestamp()


def _done(now):
    out = []
    for r in conv.sched.list_runs(20):
        out.append({"kind": "run", "id": r["id"], "text": r["task_name"], "at": _run_time(r, now.tzinfo), "ok": r["status"] == "ok"})
    for j in jobs.manager.list(10):
        out.append({"kind": "job", "id": j["id"], "text": j["title"], "at": j.get("finished") or j.get("started") or j["created"],
                    "ok": j["status"] != "failed", "status": j["status"]})
    return sorted(out, key=lambda x: -x["at"])


@router.get("/api/home")
def home():
    now = datetime.now(scheduler.get_tz())
    start = datetime.combine(now.date(), datetime.min.time(), now.tzinfo)
    ahead = []
    for name, fn in (("calendar", _events), ("reminders", _reminders), ("tasks", _tasks), ("promises", _promises)):
        ahead += _part(name, lambda: fn(now), [])
    ahead.sort(key=lambda x: (x["day"], x["at"] is not None, x["at"] or 0))
    done = _part("done", lambda: _done(now), [])
    return {
        "now": now.timestamp(), "today": now.date().isoformat(), "start": start.timestamp(),
        "end": datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), now.tzinfo).timestamp(), "tz": str(scheduler.get_tz()),
        "ahead": ahead, "done": done[:6],
        "ran": [x for x in done if x["at"] >= start.timestamp() and x["kind"] == "run"],
        "apps": _part("apps", lambda: [a for a in apps.items() if a.get("kind") == "app"][:4], []),
        "ideas": _part("ideas", lambda: [{"id": x["id"], "say": x["say"]} for x in initiative.view()["items"]
                                         if x["state"] in ("shadow", "told") and not x["verdict"] and now.timestamp() - x["at"] < 86400][:2], []),
        "chats": _part("chats", lambda: [c for c in chats.listing(8) if c["turns"]][:5], []),
    }


def _weather():
    """From the last half hour, fetched in the background: the screen does not wait for it."""
    city = model_config.care["briefing_city"]
    if not city:
        return ""

    def go():
        try:
            text = routines.weather(city)
            _wx.update(city=city, text=text or (_wx["text"] if _wx["city"] == city else ""), at=time.time())
        finally:
            _wx["busy"] = False
    if not _wx["busy"] and (_wx["city"] != city or time.time() - _wx["at"] > 1800):
        _wx["busy"] = True
        threading.Thread(target=go, daemon=True, name="weather").start()
    return _wx["text"] if _wx["city"] == city else ""


@router.get("/api/home/system")
def system():
    return {"checks": _part("checks", monitor.checks, []), "uptime": monitor.health()["uptime"], "weather": _part("weather", _weather, "")}
