"""What Daemon knows about itself.

A language model knows nothing about the program around it. Two things tell it:
  - prompt_block(): a few lines in the system prompt of every chat, made fresh for each message: what it is, its scheduled tasks,
    what it is working on, what it told you lately on its own
  - the tool about_yourself: the details, read from the running program. So it can answer "what did the news task find?",
    "why did you write to me at 8?", "can you ring me?" from facts

scheduled_task (switch it on under Settings > Tools) lets it make and change its own tasks. All of that can be undone.

Texts that came from outside (results of tasks, messages with web content) never stand in the system prompt: they come only through
the tool, where outside.py knows about them.
"""
import json
import os
import re
import threading
import time
from datetime import datetime
from pathlib import Path

KEEP, MAX_AGE = 30, 3 * 86400                # messages Daemon sent on its own
TASK_TOOLS = ["web_search", "fetch_url", "get_time", "calculate", "calendar_list", "list_reminders", "inbox_recent", "system_info"]
DAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
_lock = threading.Lock()


# ───────────────────────── what it sent on its own ─────────────────────────
def path():
    import model_config
    return Path(os.environ.get("DAEMON_SENT") or model_config.CONFIG_PATH.with_name("sent.json"))


def sent():
    """Newest first."""
    try:
        d = json.loads(path().read_text(encoding="utf-8"))
        return [x for x in d if isinstance(x, dict) and time.time() - x.get("at", 0) < MAX_AGE] if isinstance(d, list) else []
    except (OSError, ValueError):
        return []


def note_sent(text, ok):
    """scheduler.send_message calls this for everything that goes to Signal without being the answer in a chat."""
    import model_config
    try:
        with _lock:
            model_config.atomic_write(path(), json.dumps([{"at": time.time(), "ok": bool(ok), "text": str(text)[:1500]}] + sent()[:KEEP - 1], ensure_ascii=False))
            os.chmod(path(), 0o600)
    except Exception as e:
        print("[self] could not note the message:", type(e).__name__, e)


def _kind(text, names):
    """What a message was, in our own words: its text may come from outside."""
    m = re.match(r"Daemon · (.+)", text)
    if m:
        return f'the result of your task "{m.group(1)}"' if m.group(1) in names else "the result of a task"
    return next((v for k, v in {"📅": "the plan of the day", "🌙": "the evening summary", "⏰": "a reminder", "💡": "something you noticed yourself", "⚠️": "a warning",
                                "✅": "a good news", "📞": "the answer after a call", "🧠": "the memory check"}.items() if text.startswith(k)), "a message").replace("a good news", "an all-clear")


# ───────────────────────── words ─────────────────────────
def schedule(expr):
    """A cron line in words. What is not simple stays as it is."""
    f = str(expr).split()
    if len(f) != 5:
        return str(expr)
    mi, h, dom, mon, dow = f
    if dom == mon == dow == "*" and re.fullmatch(r"\*/\d+", mi) and h == "*":
        return f"every {mi[2:]} minutes"
    if dom == mon == dow == "*" and mi.isdigit() and h == "*":
        return f"every hour at minute {int(mi)}"
    if not (mi.isdigit() and re.fullmatch(r"\d+(,\d+)*", h) and dom == mon == "*"):
        return f"cron {expr}"
    at = " and ".join(f"{int(x):02d}:{int(mi):02d}" for x in h.split(","))
    if dow == "*":
        return "every day at " + at
    if dow == "1-5":
        return "Monday to Friday at " + at
    if re.fullmatch(r"[0-7](,[0-7])*", dow):
        return "every " + " and ".join(DAYS[int(x)] for x in dow.split(",")) + " at " + at
    return f"cron {expr}"


def _clock(ts):
    import scheduler
    t, now = datetime.fromtimestamp(ts, scheduler.get_tz()), datetime.now(scheduler.get_tz())
    return t.strftime("%H:%M") if t.date() == now.date() else t.strftime("%a %d %b %H:%M")


def _part(fn, default=""):
    """One broken part must not take the whole answer with it."""
    try:
        return fn()
    except Exception as e:
        print(f"[self] {getattr(fn, '__name__', '')}: {type(e).__name__}: {e}")
        return default


# ───────────────────────── in every chat ─────────────────────────
def prompt_block():
    import conversation as conv
    import jobs
    import llm
    import model_config
    import satellite
    import signal_bot
    import triggers

    def reach():
        ways = ["a web dashboard (also as an app on the phone)"]
        if signal_bot.bot.enabled():
            ways.append("Signal")
        if model_config.phone_cfg["enabled"]:
            ways.append("phone calls")
        return " and ".join(ways) if len(ways) < 3 else ", ".join(ways[:-1]) + " and " + ways[-1]

    def tasks():
        rows = conv.sched.list_tasks()
        return ("- Your scheduled tasks (you do them by yourself at these times and send the result): " + "; ".join(
            f'"{t["name"]}" ' + (schedule(t["cron"]) if t["enabled"] else "(switched off)") + (", failed last time" if (t["last"] or {}).get("status") == "error" else "") for t in rows[:15])
            + (f" and {len(rows) - 15} more" if len(rows) > 15 else "")) if rows else "- You have no scheduled tasks."

    def work():
        now = [f'the task "{conv.sched.running}"'] if conv.sched.running else []
        now += [f'the background job "{j["title"]}"' for j in jobs.manager.list(20) if j["status"] in ("running", "queued")]
        return "- Working on right now, beside this chat: " + ", ".join(now) if now else ""

    def ready():
        rows = [j for j in jobs.manager.list(5) if j["status"] in ("done", "error") and time.time() - (j["finished"] or 0) < 12 * 3600]
        return "- Background jobs that ended today: " + ", ".join(f'"{j["title"]}"' + (" (failed)" if j["status"] == "error" else "") for j in rows[:4]) if rows else ""

    def watch():
        rows = [t["name"] for t in triggers.store.items() if t["enabled"]]
        return "- You watch for these events: " + ", ".join(f'"{n}"' for n in rows[:10]) if rows else ""

    def told():
        names = {t["name"] for t in conv.sched.list_tasks()}
        rows = [x for x in sent() if x["ok"] and time.time() - x["at"] < 12 * 3600][:4]
        return "- You wrote to them on Signal by yourself: " + ", ".join(f"{_clock(x['at'])} {_kind(x['text'], names)}" for x in rows) if rows else ""

    def laptop():
        return f"- Their laptop is {'connected' if satellite.hub.connected else 'not connected, so you cannot do anything on it now'}." if satellite.enabled() else ""
    lines = [x for x in (_part(f) for f in (tasks, work, ready, watch, told, laptop)) if x]
    return ("About yourself (true right now):\n"
            f"You are Daemon, a personal assistant that runs day and night as a program on the user's own server. They reach you through {_part(reach, 'a web dashboard')}. "
            f"You think with the model {llm.model_for('chat')}.\n" + "\n".join(lines) +
            "\nWhen they ask what you do, did, can do, how you are set up or why something happened, call about_yourself first and answer from that. "
            "Never guess about yourself, and never say you have no tasks or cannot do something before you looked. Do not talk about any of this unasked.")


# ───────────────────────── the parts of Daemon ─────────────────────────
def _on(*names):
    """These tools are switched on for the chat."""
    import model_config
    have = {f.__name__ for f in model_config.available_tools}
    return all(n in have for n in names)


def features():
    """[(name, is it on, what it is, where to change it)], read from the settings as they are now."""
    import model_config as m
    import satellite
    import signal_bot
    import twilio_call
    T, S = "Settings > Tools: ", "Settings > "
    return [
        ("Scheduled tasks", True, "something you do by yourself at fixed times; the result goes to Signal", "Tasks, or ask you in the chat" if _on("scheduled_task") else "Tasks. To let you change them from the chat: " + T + "scheduled_task"),
        ("Background jobs", m.jobs["enabled"] and _on("start_job"), "longer research while the chat goes on; the result comes later", T + "start_job"),
        ("Event triggers", m.triggers["enabled"] and _on("add_trigger"), "tell or do something when a page, price, feed, repository, file or webhook changes", "Tasks > Event triggers, " + T + "add_trigger"),
        ("Reminders", _on("remind_me"), "once, repeated, or again and again until done", T + "remind_me"),
        ("Calendar", _on("calendar_add"), "events with a reminder", T + "calendar_add"),
        ("Morning plan", m.calendar_cfg["briefing"], f"the plan of the day at {m.calendar_cfg['briefing_time']}", S + "Automation"),
        ("Evening summary", m.care["evening"], f"what was, what is open, what comes, at {m.care['evening_time']}", S + "Automation"),
        ("Speaking up by yourself", m.care["ideas"] != "off", "you notice what does not fit in their plans" + (" (for now only listed in Tasks)" if m.care["ideas"] == "watch" else ""), "Tasks > What Daemon noticed by itself"),
        ("Asking about their plans", m.care["promises"], "they said they would do something: you ask that evening", S + "Automation"),
        ("Memory", m.memory["enabled"], "pages about the user, their projects and people; you learn from chats", "Memory"),
        ("Searching earlier chats", _on("search_past"), "by meaning", T + "search_past"),
        ("Inbox", _on("inbox_add"), "notes, links and files they save", T + "inbox_add"),
        ("Web", _on("web_search", "fetch_url"), "search and read pages", T + "web_search, fetch_url"),
        ("Workspace", m.workspace_cfg["enabled"] and _on("ws_run"), "your own Linux container for code and files", T + "ws_run"),
        ("Browser", m.workspace_cfg["enabled"] and _on("browser"), "you use websites; they can watch live and take over", T + "browser"),
        ("Commands on the server", _on("execute_command"), "a shell, with their OK", T + "execute_command"),
        ("Laptop", satellite.enabled(), "microphone, apps and media keys of their laptop" + ("" if not satellite.enabled() or satellite.hub.connected else " (not connected now)"), "daemon-agent on the laptop, " + S + "Connections"),
        ("Mouse and keyboard", _on("computer"), "you see and use the laptop's screen, with their OK. Control mode in a call: work while they talk", T + "computer"),
        ("Signal", signal_bot.bot.enabled(), "chat, voice messages and files; /help lists the commands", S + "Connections"),
        ("Phone calls", twilio_call.configured(), "you ring them, and they can talk to you on the phone", S + "Connections"),
        ("Live calls on the web page", True, "talk without pressing anything, camera, cards on the screen; hang up and you finish by message", "the Call button"),
        ("Apps in the chat", _on("show_app"), "interactive pages you draw, which keep their state", T + "show_app"),
        ("Tools you write yourself", m.workspace_cfg["enabled"] and _on("make_tool"), "they approve each one", T + "make_tool"),
        ("MCP servers", bool(m.mcp["enabled"] and m.mcp["servers"]), "tools of other services" + (": " + ", ".join(m.mcp["servers"]) if m.mcp["servers"] else ""), S + "MCP"),
        ("Undo", _on("undo"), "takes back what you changed", T + "undo"),
        ("Spotify", _on("spotify_play"), "music", T + "spotify_play"),
        ("Approvals", m.security["confirm"], "you ask before risky tools: " + ", ".join(m.security["confirm_tools"]), S + "Security"),
        ("Protection from text from outside", m.security["outside"], "a web page or file cannot make you act without their yes", S + "Security"),
    ]


def _features(word=""):
    rows = features()
    if word:
        w = {x for x in re.findall(r"\w{3,}", word.lower())}
        rows = [r for r in rows if w & set(re.findall(r"\w{3,}", (r[0] + " " + r[2] + " " + r[3]).lower().replace("_", " ")))] or []
    return "\n".join(f"{'ON ' if on else 'OFF'} {name}: {what}. Where: {where}" for name, on, what, where in rows)


def _find_task(name):
    import conversation as conv
    rows, q = conv.sched.list_tasks(), " ".join(str(name or "").lower().split())
    exact = [t for t in rows if q in (t["name"].lower(), t["id"])]
    words = set(re.findall(r"\w{3,}", q)) - {"task", "the", "görev", "görevi"}
    hits = exact or [t for t in rows if q and q in t["name"].lower()] or [t for t in rows if words & set(re.findall(r"\w{3,}", t["name"].lower()))]
    return hits, rows


def _task_line(t):
    last = t["last"]
    return (f'"{t["name"]}": ' + (f"{schedule(t['cron'])}, next {t['next']}" if t["enabled"] else f"switched off ({schedule(t['cron'])})")
            + (f"; last run {last['when']}: {'ok' if last['status'] == 'ok' else 'FAILED'}, message {last['notified'] or '-'}" if last else "; never ran"))


def _task_detail(t):
    import conversation as conv
    out = [_task_line(t), "What it does: " + t["prompt"], "Its tools: " + (", ".join(t["tools"]) or "none")]
    for i, r in enumerate(conv.sched.list_runs(3, t["id"])):
        try:
            run = conv.sched.get_run(r["id"])
        except (KeyError, ValueError):
            continue
        out.append(f"Result of {run['when']}" + (" (failed)" if run["status"] != "ok" else "") + ": " + (run["error"] or run["reply"] or "(nothing)")[:2500 if i == 0 else 500])
    return "\n".join(out)


def about_yourself(topic: str = "") -> str:
    """Facts about you, Daemon: your scheduled tasks and their results, jobs, what you did and sent, which of your features are on and where to change them.
    Call it for every question about yourself instead of guessing

    Args:
        topic: tasks | jobs | triggers | messages (what you sent by yourself) | actions (the tools you used lately) | features (all, on or off) | health | cost, or the name of one task, or words of a feature ("evening summary"). Empty = overview
    """
    import conversation as conv
    import jobs
    import toolguard
    import triggers
    q = " ".join(str(topic or "").lower().split())
    tasks = lambda: "\n".join(_task_line(t) for t in conv.sched.list_tasks()) or "No scheduled tasks. The user makes them in Tasks" + (", or you with scheduled_task." if _on("scheduled_task") else ".")
    job = lambda: "\n".join(f"{j['id']} \"{j['title']}\": {j['status']}, started {jobs.ago(j['created'])} ago" + (f", now: {j['last_step']}" if j["status"] == "running" and j["last_step"] else "")
                            + (f". Result: {j['result']}" if j["result"] else "") + (f". Error: {j['error']}" if j["error"] else "") for j in jobs.manager.list(8)) or "No background jobs."
    if q in ("tasks", "task", "scheduled tasks"):
        return tasks()
    if q in ("jobs", "job", "background jobs"):
        return job()
    if q in ("triggers", "trigger", "event triggers"):
        return triggers.list_triggers()
    if q in ("messages", "message", "sent"):
        return "\n\n".join(f"[{_clock(x['at'])}{'' if x['ok'] else ', NOT delivered'}]\n{x['text']}" for x in sent()[:12]) or "You sent nothing by yourself in the last three days."
    if q in ("actions", "action", "log", "tools used"):
        return "\n".join(f"{_clock(e['ts'])} ({e['source']}) {e['tool']} {e['args']} -> {e['decision']}" + (", it failed" if e['result'].startswith('Error') else '') for e in toolguard.recent(25)) or "Nothing yet."
    if q in ("features", "feature", "settings", "abilities", "help", "tools"):
        return _features()
    if q in ("health", "status"):
        import monitor
        return monitor.report()
    if q in ("cost", "costs", "usage"):
        return conv.signal_cost()
    if q in ("", "overview", "all"):
        off = [r[0] for r in features() if not r[1]]
        return "\n\n".join(x for x in ("Scheduled tasks:\n" + _part(tasks), "Background jobs:\n" + _part(lambda: "\n".join(f'"{j["title"]}": {j["status"]}' for j in jobs.manager.list(5)) or "none"),
                                       "Event triggers:\n" + _part(triggers.list_triggers), "Switched off: " + (", ".join(off) or "nothing"), "Ask again with a topic for details.") if x)
    hits, _ = _find_task(q)
    if len(hits) == 1:
        return _task_detail(hits[0])
    found = _features(q)
    if hits:
        return "Several tasks fit, ask for one by its name:\n" + "\n".join(_task_line(t) for t in hits) + ("\n\n" + found if found else "")
    return found or f'Nothing about "{topic}". Topics: tasks, jobs, triggers, messages, actions, features, health, cost.'


# ───────────────────────── its own tasks ─────────────────────────
def scheduled_task(action: str, name: str, what: str = "", when: str = "", notify: str = "", new_name: str = "") -> str:
    """
    Make or change one of your scheduled tasks: things you do by yourself at fixed times. Only when the user asks for it. For a plain "remind me" use remind_me

    Args:
      action: add | change | on | off | run (once, now) | delete
      name: Name of the task, short for a new one: "Morning news"
      what: For add and change: the instruction you will get then, complete, because you will not see this chat
      when: For add and change: a cron line "minute hour day month weekday", e.g. "0 8 * * *" = every day 08:00, "30 18 * * 1-5" = weekdays 18:30
      notify: always (default) | unless_quiet (only when there is something to report) | off
      new_name: Only to rename

    Returns:
      result: What was done, and when it runs next
    """
    import conversation as conv
    act, name = str(action or "").strip().lower(), " ".join(str(name or "").split())
    data = {k: v for k, v in {"prompt": str(what or "").strip(), "cron": str(when or "").strip(), "notify": str(notify or "").strip().lower()}.items() if v}
    hits, rows = _find_task(name)
    try:
        if act in ("add", "create", "new"):
            if any(t["name"].lower() == name.lower() for t in rows):
                return f'Error: there is a task "{name}" already. Use change'
            if len(rows) >= 50:
                return "Error: there are 50 tasks already"
            import tools
            t = conv.sched.create({**data, "name": name, "tools": [x for x in TASK_TOOLS if x in tools.available_functions]})
            return "Made: " + _line_of(t["id"]) + ". It can search the web and read the calendar; other tools are added in Tasks."
        if len(hits) != 1:
            return ("Error: which one? " if hits else "Error: no task has that name. Tasks: ") + ("; ".join(f'"{t["name"]}"' for t in hits or rows) or "none")
        t = hits[0]
        if act == "run":
            return f'"{t["name"]}" runs now, the result comes as a message.' if conv.sched.trigger(t["id"], manual=True) else f'"{t["name"]}" is running already.'
        if act in ("delete", "remove"):
            conv.sched.delete(t["id"])
            return f'Deleted the task "{t["name"]}".'
        if act in ("on", "off"):
            data = {"enabled": act == "on"}
        elif act == "change":
            if new_name:
                data["name"] = " ".join(str(new_name).split())
            if not data:
                return "Error: say what to change: what, when, notify or new_name"
        else:
            return "Error: action must be add, change, on, off, run or delete"
        conv.sched.update(t["id"], data)
        return "Now: " + _line_of(t["id"])
    except ValueError as e:
        return f"Error: {e}"


def _line_of(tid):
    import conversation as conv
    return _task_line(next(t for t in conv.sched.list_tasks() if t["id"] == tid))


TOOLS = {"scheduled_task": scheduled_task}
