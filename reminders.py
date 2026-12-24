"""Reminders: one-off ("remind me in 10 minutes to ...") and repeated ("every tuesday 18:00").

Stored in reminders.json (override with DAEMON_REMINDERS). When one is due, it is sent to you on Signal
(and as a phone call if notify.twilio_reminders is on) and as a desktop notification if notify-send exists.
No model is involved when a reminder fires, so it is cheap and reliable. Created by the remind_me tool.

When Signal does not take it, it is tried again (after 1, 2, 4... at most 15 minutes) for a day, and after 2 minutes your
phone rings once instead, if calls are set up (notify.twilio_fallback).

A reminder with "nag" repeats every care.nag_minutes until you say it is done (on Signal: "done", or "30 min" for later), at most
care.nag_times. The model gets the tool reminder_done for it while one is open.
"""
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import model_config
import scheduler
import spoken
import twilio_call

PATH = Path(os.environ.get("DAEMON_REMINDERS") or Path(__file__).with_name("reminders.json"))
MAX_PENDING = 50
MAX_AHEAD = 366 * 86400
REPEAT_LATE = 3 * 3600      # a repeated reminder that is later than this waits for its next time
LATE_AFTER = 120            # seconds after the due time a reminder is marked as late
GIVE_UP = 86400             # overdue reminders older than this are dropped without sending
RETRY_MAX = 900             # longest wait between two tries of a reminder that could not be delivered
MIN_EVERY = 300             # shortest interval of a repeated reminder, seconds

_UNITS = {"s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1,
          "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60,
          "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600,
          "d": 86400, "day": 86400, "days": 86400}
_DUR = re.compile(r"(\d+(?:\.\d+)?)\s*([a-z]+)")
_TIME = re.compile(r"\b(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm)?\b")
_DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def parse_when(text, now):
    """'in 10 minutes', '18:30', 'tomorrow 9am', 'friday 20:00', '2026-11-02 08:00' -> aware datetime."""
    s = " ".join(str(text).lower().replace(",", " ").split())
    if not s:
        raise ValueError("when is empty")

    body = s[3:].strip() if s.startswith("in ") else s
    pairs = _DUR.findall(body)
    if pairs and _DUR.sub("", body).strip() == "" and all(u in _UNITS for _, u in pairs):
        secs = sum(float(n) * _UNITS[u] for n, u in pairs)
        return now + timedelta(seconds=secs)

    day, weekday = None, False
    m = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", s)
    if m:
        day = datetime(int(m[1]), int(m[2]), int(m[3]), tzinfo=now.tzinfo).date()
        s = s.replace(m[0], " ")
    elif "tomorrow" in s:
        day, s = (now + timedelta(days=1)).date(), s.replace("tomorrow", " ")
    elif "today" in s:
        day, s = now.date(), s.replace("today", " ")
    else:
        for i, name in enumerate(_DAYS):
            if re.search(rf"\b{name}\b", s):
                day, weekday = (now + timedelta(days=(i - now.weekday()) % 7)).date(), True
                s = re.sub(rf"\b{name}\b", " ", s)
                break

    s = re.sub(r"\b(at|on)\b", " ", s)
    m = _TIME.search(s)
    if not m:
        raise ValueError("could not understand the time")
    hour, minute, ap = int(m[1]), int(m[2] or 0), m[3]
    if ap:
        if not 1 <= hour <= 12:
            raise ValueError("bad hour")
        hour = hour % 12 + (12 if ap == "pm" else 0)
    if hour > 23 or minute > 59:
        raise ValueError("bad time")
    rest = (s[:m.start()] + " " + s[m.end():]).strip()
    if rest:
        raise ValueError(f'did not understand "{rest}"')

    base = day or now.date()
    t = datetime(base.year, base.month, base.day, hour, minute, tzinfo=now.tzinfo)
    if day is None and t <= now:
        t += timedelta(days=1)          # a bare time that already passed means tomorrow
    elif weekday and t <= now:
        t += timedelta(days=7)          # "friday 9:00" on a Friday after 9: next Friday
    return t


def _day_names(text):
    """"monday, wed and friday" -> {0, 2, 4}, or None when there is another word in it."""
    days = set()
    if re.search(r"\d", text):
        return None
    for w in re.findall(r"[a-z]+", text):
        if w in ("and", "on"):
            continue
        i = next((i for i, n in enumerate(_DAYS) if n == w.rstrip("s") or (len(w) >= 3 and n.startswith(w))), None)
        if i is None:
            return None
        days.add(i)
    return days or None


def parse_repeat(text):
    """The rule of a repeated reminder: "daily", "weekdays", "monday and friday", "weekly", "monthly", "2 hours" -> dict.
    {} = no repeat. {"weekly": True} / {"month": 0} take the day from the first date."""
    s = " ".join(str(text or "").lower().replace(",", " ").split())
    s = re.sub(r"^(every|each)\s+", "", s)
    if s in ("", "no", "none", "never", "once"):
        return {}
    if s in ("day", "daily", "days"):
        return {"days": list(range(7))}
    if s in ("weekday", "weekdays", "workday", "workdays"):
        return {"days": [0, 1, 2, 3, 4]}
    if s in ("weekend", "weekends"):
        return {"days": [5, 6]}
    if s in ("week", "weekly"):
        return {"weekly": True}
    if s in ("month", "monthly"):
        return {"month": 0}
    if s in ("hour", "hourly"):
        return {"secs": 3600}
    m = re.fullmatch(r"(\d+)\s*([a-z]+)", s)
    if m and m[2] in _UNITS:
        secs = int(m[1]) * _UNITS[m[2]]
        if secs < MIN_EVERY:
            raise ValueError(f"a reminder can repeat every {MIN_EVERY // 60} minutes at most")
        return {"secs": secs}
    days = _day_names(s)
    if days:
        return {"days": sorted(days)}
    raise ValueError(f'did not understand the repeat "{text}"')


_EVERY = re.compile(r"^(?:every|each)\s+(.+?)(?:\s+(?:at\s+)?(\d{1,2}(?:[:.]\d{2})?\s*(?:am|pm)?))?$")


def parse(when, repeat, now):
    """(first time, rule). `when` may hold the repeat itself: "every tuesday 18:00", "every day at 9am", "every 2 hours"."""
    s = " ".join(str(when).lower().replace(",", " ").split())
    m = _EVERY.match(s)
    if m and not str(repeat or "").strip():
        try:
            rule, clock = parse_repeat(s), None              # "every 2 hours": the number is not a time of day
        except ValueError:
            rule, clock = parse_repeat(m[1]), m[2]
        if "secs" in rule:
            return now + timedelta(seconds=rule["secs"]), rule
        if not clock:
            raise ValueError("say at what time")
        first = parse_when(clock, now)
    else:
        rule = parse_repeat(repeat)
        first = parse_when(when, now)
    if rule.get("weekly"):
        rule = {"days": [first.weekday()]}
    if "month" in rule:
        rule = {"month": first.day}
    if rule.get("days") and first.weekday() not in rule["days"]:
        first = next_time(rule, first)
    return first, rule


def next_time(rule, after):
    """The first time after `after` (an aware datetime that is itself on the clock time of the reminder)."""
    if "secs" in rule:
        return after + timedelta(seconds=rule["secs"])
    d = after.replace(tzinfo=None)                           # wall-clock steps: 9:00 stays 9:00 when the clocks change
    for _ in range(62):
        d += timedelta(days=1)
        last = (d.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        if d.weekday() in rule.get("days", ()) or ("month" in rule and d.day == min(rule["month"], last.day)):
            break
    return d.replace(tzinfo=after.tzinfo)


DONE = re.compile(r"^\W*(?:(?:ok|okay|yes|yep|tamam|evet)\W+)?(?:done|did it|did that|finished|it'?s done|i did(?: it)?|yaptım|bitti|hallettim|tamamdır)\W*$", re.I)
LATER = re.compile(r"^\W*(?:(?:later|snooze|remind me(?: again)?|again)\W+)?(?:in\s+)?(\d{1,3}\s*(?:m|min|mins|minutes?|h|hours?|dk|dakika|saat))(?:\s+later)?\W*$", re.I)
_TR = {"dk": "min", "dakika": "min", "saat": "h"}


def quick(rem, text):
    """"done" or "30 min" on Signal while a reminder waits for it -> the answer, else None."""
    if not rem.open():
        return None
    m = LATER.match(text or "")
    if m:
        s = re.sub(r"[a-z]+$", lambda u: _TR.get(u[0], u[0]), m[1].lower())
        try:
            x, due = rem.done("", s)
        except ValueError:
            return None
        return f"Okay, again {scheduler.fmt(due)}: {x['text']}"
    if DONE.match(text or ""):
        x, _ = rem.done()
        left = rem.open()
        return f"✅ {x['text']}" + (f"\nStill open: {left[0]['text']}" if left else "")
    return None


def repeat_text(rule):
    if not rule:
        return ""
    if "secs" in rule:
        n = rule["secs"]
        for size, unit in ((86400, "day"), (3600, "hour"), (60, "minute")):
            if n % size == 0:
                return f"every {n // size} {unit}s" if n != size else f"every {unit}"
        return f"every {n} s"
    if "month" in rule:
        return f"every month on day {rule['month']}"
    days = rule["days"]
    if len(days) == 7:
        return "every day"
    return "every weekday" if days == [0, 1, 2, 3, 4] else "every " + ", ".join(_DAYS[i].capitalize() for i in days)


class Reminders:
    def __init__(self):
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread = None

    # ── storage ──
    def _read(self):
        try:
            d = json.loads(PATH.read_text(encoding="utf-8"))
            return [x for x in d if isinstance(x, dict) and "due" in x and x.get("text")]
        except (FileNotFoundError, ValueError):
            return []

    def _write(self, items):
        model_config.atomic_write(PATH, json.dumps(items, ensure_ascii=False, indent=1))

    # ── API used by the tools ──
    def add(self, text, when, repeat="", nag=False):
        text = " ".join(str(text).split())[:300]
        if not text:
            raise ValueError("the reminder text is empty")
        tz = scheduler.get_tz()
        now = datetime.now(tz)
        due, rule = parse(when, repeat, now)
        if due <= now + timedelta(seconds=5):
            raise ValueError("that time is in the past")
        if (due - now).total_seconds() > MAX_AHEAD:
            raise ValueError("that is more than a year away")
        with self._lock:
            items = self._read()
            if len(items) >= MAX_PENDING:
                raise ValueError("too many pending reminders")
            items.append({"id": secrets.token_hex(3), "text": text, "due": due.timestamp(), "tries": 0, **({"repeat": rule} if rule else {}), **({"nag": True} if nag else {})})
            self._write(items)
        return due

    def list_items(self):
        with self._lock:
            return sorted(self._read(), key=lambda x: x["due"])

    def delete(self, item_id):
        with self._lock:
            items = self._read()
            rest = [x for x in items if x["id"] != item_id]
            if len(rest) == len(items):
                raise KeyError(item_id)
            self._write(rest)

    def cancel(self, words):
        w = {x for x in re.findall(r"\w+", words.lower()) if len(x) > 2 and x not in ("the", "and", "for", "reminder", "remind")}
        with self._lock:
            items = self._read()
            if not w and len(items) == 1:
                w = set(re.findall(r"\w+", items[0]["text"].lower()))      # "cancel the reminder" with only one pending
            best, score = None, 0
            for x in items:
                s = len(w & set(re.findall(r"\w+", x["text"].lower())))
                if s > score:
                    best, score = x, s
            if not best or score * 2 < min(len(w), 4):      # enough of the words must match: never cancel a random one
                return None
            self._write([x for x in items if x["id"] != best["id"]])
            return best

    # ── until done ──
    def open(self):
        """The ones that were said and wait for your "done", the last one first."""
        with self._lock:
            return sorted((x for x in self._read() if x.get("said")), key=lambda x: -x.get("at", 0))

    def done(self, words="", later=""):
        """-> (the reminder, the new time or None). words: some words of it, or its id; empty = the last one."""
        with self._lock:
            waiting = self.open()
            if not waiting:
                return None, None
            w = {x for x in re.findall(r"\w+", str(words).lower()) if len(x) > 2}
            x = next((x for x in waiting if x["id"] == str(words).strip()), None) or \
                (max(waiting, key=lambda x: len(w & set(re.findall(r"\w+", x["text"].lower())))) if w else waiting[0])
            if w and x["id"] != str(words).strip() and not w & set(re.findall(r"\w+", x["text"].lower())):
                if len(waiting) > 1:
                    return None, None
            due = None
            if str(later).strip():
                now = datetime.now(scheduler.get_tz())
                s = str(later).strip()
                due = parse_when("in " + s if re.fullmatch(r"\d+\s*[a-z]+", s, re.I) else s, now)
                if due <= now:
                    raise ValueError("that time is in the past")
            items = [y for y in self._read() if y["id"] != x["id"]]
            if due:
                items.append({"id": x["id"], "text": x["text"], "due": due.timestamp(), "tries": 0, "nag": True})
            self._write(items)
            return x, due

    # ── delivery ──
    def start(self):
        self._thread = threading.Thread(target=self._loop, daemon=True, name="reminders")
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        while not self._stop.wait(5):
            try:
                self.fire_due()
            except Exception as e:
                print("[reminders] error:", e)

    def fire_due(self, now=None):
        now = now or time.time()
        with self._lock:
            items = self._read()
            due = [x for x in items if max(x["due"], x.get("next", 0)) <= now]
            if not due:
                return 0
            keep = [x for x in items if x not in due]
            for x in due:
                if x.get("repeat"):                          # the next one is planned first; this one is delivered as its own item
                    keep.append({**x, "due": self._next_due(x, now), "tries": 0})
                    keep = [y for y in keep if not (y.get("said") and y["text"] == x["text"])]        # yesterday's is over
                    x = {"id": secrets.token_hex(3), "text": x["text"], "due": x["due"], "tries": 0, **({"nag": True} if x.get("nag") else {})}
                    if now - x["due"] > REPEAT_LATE:
                        print(f"[reminders] skipped a repeated reminder that is {int((now - x['due']) / 3600)} h late: {x['text']}")
                        continue
                if now - x["due"] > GIVE_UP:
                    print(f"[reminders] dropped an old reminder: {x['text']}")
                    continue
                x.setdefault("failed", now)
                if not self._deliver(x, now):
                    x["tries"] = x.get("tries", 0) + 1
                    x["next"] = now + min(RETRY_MAX, 60 * 2 ** (x["tries"] - 1))       # 1, 2, 4... minutes
                    keep.append(x)
                elif x.get("nag"):
                    x["said"], x["at"], x["tries"] = x.get("said", 0) + 1, now, 0
                    x.pop("failed", None)
                    x["next"] = now + 60 * model_config.care["nag_minutes"]
                    if x["said"] < model_config.care["nag_times"]:
                        keep.append(x)
                    else:
                        print(f"[reminders] the last time, not repeated any more: {x['text']}")
            self._write(keep)
        return len(due)

    @staticmethod
    def _next_due(x, now):
        tz = scheduler.get_tz()
        t = datetime.fromtimestamp(x["due"], tz)
        for _ in range(100000):
            t = next_time(x["repeat"], t)
            if t.timestamp() > now:
                break
        return t.timestamp()

    @staticmethod
    def _deliver(x, now):
        tz = scheduler.get_tz()
        said, care = x.get("said", 0), model_config.care
        late = now - x["due"] > LATE_AFTER and not said
        text = "⏰ Reminder: " + x["text"]
        if x.get("nag"):
            last = said + 1 >= care["nag_times"]
            text = ("⏰ " + ("Still open: " if said else "Reminder: ") + x["text"] +
                    ("\nThis was the last time." if last else '\nAnswer "done", or for example "30 min" for later.'))
        if late:
            text += f"\n(was due {datetime.fromtimestamp(x['due'], tz).strftime('%a %H:%M')})"
        ok = False
        if scheduler.channels_configured():
            sent, info = scheduler.send_message(text)
            ok = ok or sent
            if not sent:
                print("[reminders] message failed:", info)
        fallback = (not ok and now - x.get("failed", now) >= scheduler.CALL_AFTER and model_config.notify.get("twilio_fallback")
                    and twilio_call.configured())
        ring = said + 1 == care["nag_call"] and twilio_call.configured() if said else twilio_call.reminders_enabled()
        if fallback or (not late and not x.get("tries") and ring):
            plain = "Reminder. " + x["text"]
            t = datetime.fromtimestamp(now, tz)
            rest = spoken.today_lines(t)
            facts = f"What they asked to be reminded of: {x['text']}" + (f"\nIt was due at {datetime.fromtimestamp(x['due'], tz).strftime('%a %H:%M')}, so it is late."
                                                                         if late else "") + (
                f"\nThey were reminded {said} times already and have not said that it is done. Stay friendly." if said else "") + (f"\nThe rest of their day:\n{rest}" if rest else "")
            rang, info = twilio_call.place_talk_call(spoken.write("reminder", facts, plain, x["text"]), "Reminder: " + x["text"])
            ok = ok or rang
            if not rang:
                print("[reminders] phone call failed:", info)
        if shutil.which("notify-send"):
            try:
                subprocess.run(["notify-send", "-u", "critical", "Daemon reminder", x["text"]],
                               timeout=5, stdin=subprocess.DEVNULL, capture_output=True)
                ok = True
            except Exception:
                pass
        print(f"[reminders] {'sent' if ok else 'NOT delivered'}: {x['text']}")
        return ok
