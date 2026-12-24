"""What you said you would do: "I'll look at it tomorrow" -> on that evening Daemon asks once whether you did.

After a message that sounds like a plan of your own, a small request to the model picks out what you said you would do and when (not
what you asked Daemon to do, not what it already set a reminder for). On the day itself, at care.promise_time, it asks: in
the call when one is on, else on Signal. Once, never again. They are listed in the Tasks drawer, where you can delete them.

promises.json next to config.yaml. Off: care.promises: false.
"""
import json
import os
import re
import secrets
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import announce
import llm
import model_config

MAX_OPEN, PER_DAY = 30, 40                   # open promises; requests to the model a day
LATE_DAYS = 3                                # older than this: not asked any more
_lock = threading.RLock()
_calls = {"day": "", "n": 0}

# Only messages that look like it are given to the model.
PLAN = re.compile(
    r"\b(?:i['’]?ll|i will|i['’]?m (?:going to|gonna)|i (?:should|must|need to|have to|gotta|plan to|want to)|we['’]?ll|let me \w+ (?:it |that )?(?:later|tomorrow))\b"
    r"|\b\w{2,}(?:aca[gğ][ıi]m|ece[gğ]im|[ıiuü]c[ae]m|(?:mal[ıi]|meli)y[ıi]m|m[ae]m laz[ıi]m)\b"
    r"|\b(?:yar[ıi]n|ak[sş]am|sonra|hafta ?sonu|haftaya)\b.*\w{2,}[ae]?r[ıiuü]m\b", re.I)
SET = {"remind_me", "calendar_add", "calendar_update", "add_trigger"}      # Daemon already takes care of it

PROMPT = """You read one message a user sent to their assistant. Does the user say they will do something THEMSELVES later (not right now)?
Count: "I'll check the antenna tomorrow", "yarın bakarım", "I need to call the dentist this week".
Do not count: what the assistant should do, questions, wishes and maybes ("I might"), habits, what happens in the next hour, anything vague
without a concrete action, stories about others.
Today is {today}. Reply with JSON only: {{"items": [{{"what": "short, their words", "day": "YYYY-MM-DD", "question": "one short friendly question
asked on that evening, in the language of the message, like: Did you get to the antenna today?"}}]}}
day: the day they mean; "tonight" or today = today; no day said = {later}; "this week" = the Friday, "weekend" = the Sunday. At most 2 items. Nothing: {{"items": []}}"""


def path():
    return Path(os.environ.get("DAEMON_PROMISES") or model_config.CONFIG_PATH.with_name("promises.json"))


def _read():
    try:
        d = json.loads(path().read_text(encoding="utf-8"))
        return [p for p in d if isinstance(p, dict) and p.get("id") and p.get("what")] if isinstance(d, list) else []
    except (OSError, ValueError):
        return []


def _write(items):
    model_config.atomic_write(path(), json.dumps(items, ensure_ascii=False, indent=1))


def _now():
    import scheduler
    return datetime.now(scheduler.get_tz())


def items():
    """The open ones, the next first."""
    with _lock:
        return sorted((p for p in _read() if not p.get("asked")), key=lambda p: p["day"])


def delete(pid):
    with _lock:
        cur = _read()
        rest = [p for p in cur if p["id"] != pid]
        if len(rest) == len(cur):
            raise KeyError(pid)
        _write(rest)


def _words(s):
    return set(re.findall(r"\w{3,}", s.lower()))


def look(text, used=()):
    """After a message: is there something you said you would do? Runs in its own thread."""
    c = model_config.care
    if not c["promises"] or not text or len(text) > 3000 or set(used) & SET or not PLAN.search(text):
        return []
    now = _now()
    with _lock:
        if _calls["day"] != now.date().isoformat():
            _calls.update(day=now.date().isoformat(), n=0)
        if _calls["n"] >= PER_DAY or len(items()) >= MAX_OPEN:
            return []
        _calls["n"] += 1
    kind = llm.kind.set("summary")
    try:
        r = llm.Client().chat(model=llm.model_for("summary"), messages=[
            {"role": "system", "content": PROMPT.format(today=now.strftime("%A, %Y-%m-%d, %H:%M"), later=(now.date() + timedelta(days=2)).isoformat())},
            {"role": "user", "content": text}])
        m = re.search(r"\{.*\}", r.message.content or "", re.S)
        found = json.loads(m.group(0)).get("items") if m else []
    except Exception as e:
        print("[promises] not checked:", type(e).__name__, str(e)[:120])
        return []
    finally:
        llm.kind.reset(kind)
    added = []
    for x in (found if isinstance(found, list) else [])[:2]:
        try:
            what, day = " ".join(str(x["what"]).split())[:160], date.fromisoformat(str(x["day"]))
        except (KeyError, TypeError, ValueError):
            continue
        hh, mm = map(int, c["promise_time"].split(":"))
        if day <= now.date() and (now.hour, now.minute) >= (hh, mm):
            day = now.date() + timedelta(days=1)                      # said this evening: asked tomorrow
        day = max(day, now.date())
        if not what or (day - now.date()).days > 60:
            continue
        q = " ".join(str(x.get("question") or "").split())[:200] or f"You wanted to: {what}. Did you get to it?"
        with _lock:
            cur = _read()
            w = _words(what)
            same = next((p for p in cur if not p.get("asked") and w and len(w & _words(p["what"])) / len(w | _words(p["what"])) >= 0.6), None)
            if same:                                                  # said again, maybe for another day
                same.update(day=day.isoformat(), question=q)
            else:
                p = {"id": secrets.token_hex(3), "what": what, "day": day.isoformat(), "question": q, "said": int(time.time())}
                cur.append(p)
                added.append(p)
            _write(cur)
        print(f"[promises] {what} ({day})")
    return added


def tick(now=None):
    """Asks about what is due (called every half minute by routines.py). Returns the text that was sent, or ""."""
    c = model_config.care
    if not c["promises"]:
        return ""
    now = now or _now()
    hh, mm = map(int, c["promise_time"].split(":"))
    if (now.hour, now.minute) < (hh, mm) or now.hour >= 23:
        return ""
    with _lock:
        cur = _read()
        today = now.date()
        due = [p for p in cur if not p.get("asked") and date.fromisoformat(p["day"]) <= today and p.get("retry", 0) <= now.timestamp()]
        if not due:
            return ""
        fresh = [p for p in due if (today - date.fromisoformat(p["day"])).days <= LATE_DAYS][:3]
        text = fresh[0]["question"] if len(fresh) == 1 else "Some things you wanted to do:\n" + "\n".join("• " + p["question"] for p in fresh)
        ok = True
        if fresh:
            import scheduler
            send = lambda: scheduler.send_message(text)
            if not announce.offer("; ".join(p["what"] for p in fresh), text, send, kind="promise"):
                ok, info = send()
                if not ok:
                    print("[promises] not asked:", info)
        for p in due:
            if p in fresh and not ok:
                p["retry"] = now.timestamp() + 900
            else:
                p["asked"] = int(now.timestamp())
        _write([p for p in cur if not p.get("asked") or now.timestamp() - p["asked"] < 7 * 86400])
    return text if fresh and ok else ""


def prompt_block():
    """For the system prompt: what was asked today, so an answer like "yes, done" makes sense."""
    if not model_config.care["promises"]:
        return ""
    new = [p["question"] for p in _read() if p.get("asked") and time.time() - p["asked"] < 20 * 3600]
    return ("Earlier today you asked the user, outside this chat: " + " / ".join(new) +
            " If they answer that, react in a few words. Do not ask again.") if new else ""
