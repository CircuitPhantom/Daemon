"""Taking back what Daemon did: "undo that".

toolguard.py calls before() and after() around every tool. For tools that change Daemon's own data (calendar, reminders, inbox,
memory, triggers, its own tools) the entries that changed are remembered, for write_file the old text, for start_job the
job. undo puts exactly those back, and leaves alone what has changed again since. Things that left the house (a message,
a call, a command) cannot be taken back: they are noted too, so "undo that" never undoes something older instead.

The last 40 actions are kept for 3 days in undo.json next to config.yaml.
"""
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

KEEP, MAX_AGE = 40, 3 * 86400
# tool -> (store, which kind of change belongs to it)
WATCHED = {"calendar_add": ("calendar", "added"), "calendar_update": ("calendar", "changed"), "calendar_delete": ("calendar", "removed changed"),
           "inbox_add": ("inbox", "added"), "inbox_delete": ("inbox", "removed"), "remind_me": ("reminders", "added"),
           "cancel_reminder": ("reminders", "removed"), "remember": ("memory", "added changed"), "forget": ("memory", "removed"),
           "add_trigger": ("triggers", "added"), "remove_trigger": ("triggers", "removed"), "make_tool": ("mytools", "added removed changed"),
           "scheduled_task": ("tasks", "added removed changed")}
FINAL = {"send_message": "a message that was sent", "send_file": "a file that was sent", "call_me": "a phone call", "execute_command": "a command on the server",
         "ws_run": "a command in the workspace", "browser": "what was done on a website", "computer": "what was done on your computer",
         "open_app": "an app that was opened", "open_url": "a page that was opened", "clipboard_write": "the clipboard",
         "spotify_play": "the music", "spotify_transfer": "the music", "media_control": "the music", "volume": "the volume"}
WHERE = {"calendar": "calendar entry", "inbox": "inbox note", "reminders": "reminder", "memory": "memory", "triggers": "trigger", "mytools": "own tool", "tasks": "scheduled task"}
_lock = threading.RLock()


def path():
    import model_config
    return Path(os.environ.get("DAEMON_UNDO") or model_config.CONFIG_PATH.with_name("undo.json"))


def _log():
    try:
        d = json.loads(path().read_text(encoding="utf-8"))
        return [e for e in d if isinstance(e, dict) and time.time() - e.get("at", 0) < MAX_AGE] if isinstance(d, list) else []
    except (OSError, ValueError):
        return []


def _save(entries):
    import model_config
    model_config.atomic_write(path(), json.dumps(entries[-KEEP:], ensure_ascii=False))
    os.chmod(path(), 0o600)


# ───────────────────────── the stores ─────────────────────────
class _Store:
    """One list of entries with an id, behind the lock of its module."""

    def __init__(self, name):
        self.name = name
        if name == "calendar":
            import agenda
            s = agenda.store
            self.lock, self.read = s._lock, lambda: (s._fresh(), s._events)[1]
            self.write = lambda items: (s._events.__setitem__(slice(None), items), s._save())
        elif name == "reminders":
            import conversation
            r = conversation.rem
            self.lock, self.read, self.write = r._lock, r._read, r._write
        elif name == "tasks":
            import conversation
            s = conversation.sched
            self.lock, self.read, self.write = s._lock, lambda: s._tasks, s.put_back
        elif name == "triggers":
            import triggers
            s = triggers.store
            self.lock, self.read = s._lock, lambda: s._items
            self.write = lambda items: (s._items.__setitem__(slice(None), items), s._save())
        else:
            import inbox
            import memstore
            import mytools
            m = {"inbox": inbox, "memory": memstore, "mytools": mytools}[name]
            self.lock, self.read, self.write = m._lock, m._read, m._write

    def snapshot(self):
        with self.lock:
            return {x["id"]: json.loads(json.dumps(x)) for x in self.read()}


def _title(store, x):
    if store == "calendar":
        return f"{x.get('title')} ({x.get('date')}{' ' + x['start'] if x.get('start') else ''})"
    if store == "mytools":
        return "my_" + x["id"]
    return str(x.get("name") or x.get("title") or x.get("text") or x["id"])[:80]


# ───────────────────────── around a tool ─────────────────────────
def _target(args):
    """The file write_file is about to change, or None."""
    import tools
    base = Path(os.path.realpath(tools._files_dir()))
    p = Path(str((args or {}).get("file") or "").strip()).expanduser()
    t = Path(os.path.realpath(p if p.is_absolute() else base / p))
    return t if base in t.parents and not t.is_dir() else None


def before(name, args):
    try:
        if name in WATCHED:
            return _Store(WATCHED[name][0]).snapshot()
        if name == "write_file":
            t = _target(args)
            if t is None or (t.exists() and t.stat().st_size > 500_000):
                return None
            return {"file": str(t), "old": t.read_bytes().decode("utf-8", "surrogateescape") if t.exists() else None}
    except Exception as e:
        print("[undo] cannot remember the state:", type(e).__name__, e)
    return None


def after(name, args, state, out, ctx):
    """Notes what the tool changed. Returns the id for an Undo button, or ""."""
    out = str(out)
    e = {"id": secrets.token_hex(4), "at": time.time(), "tool": name, "source": ctx.get("source", "") if ctx else "task",
         "turn": ctx.setdefault("undo_turn", secrets.token_hex(4)) if ctx else secrets.token_hex(4)}
    try:
        if name in WATCHED and state is not None:
            store, kinds = WATCHED[name]
            new = _Store(store).snapshot()
            ch = [["added", None, new[i]] for i in new if i not in state and "added" in kinds] + \
                 [["removed", state[i], None] for i in state if i not in new and "removed" in kinds] + \
                 [["changed", state[i], new[i]] for i in state if i in new and new[i] != state[i] and "changed" in kinds]
            if not ch:
                return ""
            e.update(store=store, changes=ch, label="; ".join(f"{WHERE[store]} {k}: {_title(store, b or a)}" for k, a, b in ch)[:200])
        elif name == "write_file" and state and out.startswith("Saved"):
            e.update(file=state["file"], old=state["old"], new=Path(state["file"]).read_bytes().decode("utf-8", "surrogateescape"),
                     label=f"file {'changed' if state['old'] is not None else 'made'}: {Path(state['file']).name}")
        elif name == "start_job" and re.match(r"Job (\w+) started", out):
            e.update(job=out.split()[1], label="background job started: " + str((args or {}).get("title") or (args or {}).get("task") or "")[:80])
        elif (name in FINAL or "__" in name and not _read_only(name)) and not out.startswith(("Error", "Not run")):
            if name == "browser" and str((args or {}).get("action", "")).lower() not in ("click", "type", "select", "press"):
                return ""
            if name == "computer" and str((args or {}).get("action", "")).lower() in ("shortcuts", "zoom"):
                return ""
            e.update(final=FINAL.get(name) or f"what {name.split('__')[0]} did", label=name)
        else:
            return ""
        with _lock:
            _save(_log() + [e])
        return "" if e.get("final") else e["id"]
    except Exception as x:
        print("[undo] cannot remember the change:", type(x).__name__, x)
        return ""


def _read_only(name):
    import mcp_client
    _s, fn = mcp_client.manager.find(name)
    return fn is None or fn.read_only


# ───────────────────────── taking it back ─────────────────────────
def _revert(e):
    """-> (did something, what to say)"""
    if e.get("job"):
        import jobs
        try:
            return (True, "cancelled the job") if jobs.manager.cancel(e["job"]) else (False, "the job is already over")
        except KeyError:
            return False, "the job is gone"
    if "file" in e:
        p = Path(e["file"])
        now = p.read_bytes().decode("utf-8", "surrogateescape") if p.exists() else None
        if now != e["new"]:
            return False, f"{p.name} has changed again since, so it was left alone"
        if e["old"] is None:
            p.unlink()
            return True, f"removed the file {p.name}"
        tmp = p.with_name(f".{p.name}.tmp")
        tmp.write_bytes(e["old"].encode("utf-8", "surrogateescape"))
        os.replace(tmp, p)
        return True, f"put the old text of {p.name} back"
    s, said, did = _Store(e["store"]), [], False
    with s.lock:
        items = [x for x in s.read()]
        for kind, old, new in e["changes"]:
            what = f"{WHERE[e['store']]} \"{_title(e['store'], old or new)}\""
            i = next((i for i, x in enumerate(items) if x["id"] == (old or new)["id"]), None)
            if kind == "added":
                if i is None:
                    said.append(f"the {what} is already gone")
                    continue
                items.pop(i)
                said.append(f"removed the {what}")
            elif kind == "removed":
                if i is not None:
                    said.append(f"the {what} is there again already")
                    continue
                if e["store"] == "reminders" and not old.get("repeat") and old["due"] <= time.time():
                    said.append(f"the time of the {what} has passed, so it was not set again")
                    continue
                items.append(old)
                said.append(f"brought back the {what}")
            else:
                if i is None or items[i] != new:
                    said.append(f"the {what} has changed again since, so it was left alone")
                    continue
                items[i] = old
                said.append(f"put the {what} back as it was")
            did = True
        if did:
            s.write(items)
    return did, "; ".join(said)


def take_back(uid):
    """One action by its id. -> (did something, what to say). KeyError when it is not there (any more)."""
    with _lock:
        log = _log()
        e = next((x for x in log if x["id"] == uid and not x.get("final")), None)
        if e is None or e.get("undone"):
            raise KeyError(uid)
        did, text = _revert(e)
        if did:
            e["undone"] = True
            e.pop("old", None), e.pop("new", None)
            _save(log)
    print(f"[undo] {text}")
    return did, text


def open_ids():
    return [e["id"] for e in _log() if not e.get("undone") and not e.get("final")]


def _line(e):
    return time.strftime("%a %H:%M", time.localtime(e["at"])) + " " + e["label"]


# ───────────────────────── for the model ─────────────────────────
def undo(what: str = "") -> str:
    """
    Take back what you did last (calendar, reminders, inbox, memory, triggers, files, jobs). Only when the user asks for it

    Args:
      what: Empty = everything you did in your last answer that changed something. A few words = that action. "list" = show what can be undone
    """
    log = [e for e in _log() if not e.get("undone")]
    can = [e for e in log if not e.get("final")]
    w = str(what or "").strip().lower()
    if w == "list":
        return "\n".join(_line(e) for e in reversed(can[-12:])) or "Nothing to undo."
    if w and w not in ("last", "that", "it", "the last one"):
        words = {x for x in re.findall(r"\w+", w) if len(x) > 2 and x not in ("the", "that", "undo", "last", "back")}
        best = max(reversed(can), key=lambda e: len(words & set(re.findall(r"\w+", (e["label"] + " " + e["tool"]).lower()))), default=None)
        if best is None or not words & set(re.findall(r"\w+", (best["label"] + " " + best["tool"]).lower())):
            return "Nothing like that can be undone. " + ("Possible:\n" + "\n".join(_line(e) for e in reversed(can[-6:])) if can else "")
        group = [best]
    else:
        mine = [e for e in log if e["source"] != "task"]
        if not mine:
            return "Nothing to undo."
        group = [e for e in mine if e["turn"] == mine[-1]["turn"]]
    done, final = [], [e["final"] for e in group if e.get("final")]
    for e in reversed([e for e in group if not e.get("final")]):
        try:
            done.append(take_back(e["id"])[1])
        except KeyError:
            pass
        except Exception as x:
            done.append(f"could not undo {e['label']}: {x}")
    if final:
        done.append("cannot be undone: " + ", ".join(dict.fromkeys(final)))
        older = [e for e in can if e not in group]
        if len(done) == 1 and older:
            done.append("The one before that could be: " + _line(older[-1]) + " (ask the user first, then undo it by its words)")
    return ". ".join(x[:1].upper() + x[1:] for x in done) + "."


TOOLS = {"undo": undo}
