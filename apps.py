"""Small apps Daemon draws itself: the show_app tool puts an interactive page into the chat (a planner with sliders, a quiz, a
calculator, a game), and Daemon knows what you did in it.

The model writes the HTML. The page (index.html) runs it in a closed frame: no address of its own, so it cannot see the dashboard, its
cookies or your data, and no network at all, so nothing it was given can leave. What it may do goes through a few messages:
  daemon.save(state)   keeps what you chose (here, and the model reads it with your next message)
  daemon.ask(text)     sends a message for you, only right after you tapped something in the app
  daemon.data          what the model gave it; daemon.onData(fn) when it sends new data
The same title again changes that app. Apps are kept in apps/ next to config.yaml, and are on the start screen.

Apps of MCP servers (MCP Apps, _meta.ui.resourceUri) use the same frame: record() below, mcp_client.py, and the bridge in index.html.
They may load what their server declares, nothing else.
"""
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path

import model_config

MAX_HTML, MAX_STATE, MAX_DATA, KEEP = 120_000, 20_000, 60_000, 60
TOLD = 1500                                     # characters of an app's state the model reads
_lock = threading.RLock()
_ID = re.compile(r"^[0-9a-f]{12}$")
changed = {}                                    # id -> what the model does not know yet: "state" | "error: ..."


def folder():
    return Path(os.environ.get("DAEMON_APPS") or model_config.CONFIG_PATH.with_name("apps"))


def ident(title):
    return uuid.uuid5(uuid.NAMESPACE_URL, "app:" + title.lower()).hex[:12]


def load(aid):
    if not _ID.match(str(aid or "")):
        raise KeyError(aid)
    try:
        return json.loads((folder() / f"{aid}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise KeyError(aid) from None


def _save(a):
    folder().mkdir(parents=True, exist_ok=True)
    model_config.atomic_write(folder() / f"{a['id']}.json", json.dumps(a, ensure_ascii=False))


def items():
    """Newest first, without the pages themselves."""
    out = []
    for p in folder().glob("*.json"):
        try:
            a = json.loads(p.read_text(encoding="utf-8"))
            out.append({k: a.get(k) for k in ("id", "title", "kind", "server", "created", "updated", "used")})
        except (OSError, ValueError):
            continue
    return sorted(out, key=lambda a: -(a.get("used") or a.get("updated") or 0))


def delete(aid):
    with _lock:
        load(aid)
        (folder() / f"{aid}.json").unlink()
        changed.pop(aid, None)


def _tidy():
    for a in items()[KEEP:]:
        try:
            delete(a["id"])
        except (KeyError, OSError):
            pass


def _data(data):
    if data in ("", None):
        return None
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError as e:
            raise ValueError(f"data must be JSON: {e}") from None
    if len(json.dumps(data)) > MAX_DATA:
        raise ValueError("the data is too long")
    return data


def _edit(html, edit):
    """<<<<\\nold\\n====\\nnew\\n>>>>  one or more times."""
    blocks = re.findall(r"<{4,}[ \t]*\n(.*?)\n?={4,}[ \t]*\n(.*?)\n?>{4,}", edit, re.S)
    if not blocks:
        raise ValueError("write an edit as <<<<, a line break, the old text, ====, the new text, >>>>")
    for old, new in blocks:
        n = html.count(old)
        if n != 1 or not old:
            raise ValueError(f"the old text must be in the app exactly once, it is there {n} times: {old[:80]!r}. Send the whole html instead if unsure")
        html = html.replace(old, new)
    return html


def make(title, html="", data="", edit="", outside=False, chat=""):
    """Makes an app or changes the one with that title. -> (the app, "new" | "changed" | "data")"""
    title = " ".join(str(title or "").split())[:80]
    if not title:
        raise ValueError("the app needs a title")
    aid, html, now = ident(title), str(html or "").strip(), time.time()
    html = re.sub(r"^```(?:html)?\n|\n```$", "", html)
    new_data = _data(data)
    with _lock:
        try:
            a, how = load(aid), "changed"
        except KeyError:
            a, how = {"id": aid, "title": title, "kind": "app", "created": now, "html": "", "data": None, "state": None, "version": 0}, "new"
        if how == "new" and (not html or html.startswith("(left out: ")):
            raise ValueError("there is no app with this title yet: send its html")
        if html.startswith("(left out: "):
            html = ""
        if html:
            a["html"] = html
        if edit:
            a["html"] = _edit(a["html"], str(edit))
        if len(a["html"]) > MAX_HTML:
            raise ValueError(f"the app is too long ({len(a['html'])} characters, at most {MAX_HTML})")
        if re.search(r"<(?:script|link|img|iframe)\b[^>]*\b(?:src|href)\s*=\s*[\"']?(?:https?:)?//", a["html"], re.I):
            raise ValueError("an app has no network: put all code, styles and pictures (as svg or data:) into the html")
        if new_data is not None:
            a["data"] = new_data
        if html or edit:
            a["version"] += 1
        else:
            how = "data" if how != "new" else how
        a.update(updated=now, used=now, chat=chat or a.get("chat", ""), outside=bool(outside or (a.get("outside") and not html)))
        _save(a)
        changed.pop(aid, None)
        if how == "new":
            _tidy()
    return a, how


def record(server, tool, uri, page, meta, args, result):
    """The app of an MCP tool call: every call gets its own, so an older one in the chat stays as it was."""
    now = time.time()
    a = {"id": uuid.uuid4().hex[:12], "title": f"{tool} ({server})", "kind": "mcp", "server": server, "tool": tool, "uri": uri, "created": now, "updated": now,
         "used": now, "html": page, "meta": meta, "args": args, "result": result, "state": None, "data": None, "version": 1, "outside": True}
    if len(page) > 5_000_000:
        raise ValueError("the app is too large")
    with _lock:
        _save(a)
        _tidy()
    return a


def set_state(aid, state):
    """You changed something in the app."""
    if len(json.dumps(state)) > MAX_STATE:
        raise ValueError("the state is too long")
    with _lock:
        a = load(aid)
        if a.get("state") == state:
            return False
        a.update(state=state, used=time.time())
        _save(a)
        changed[aid] = "state"
    return True


def failed(aid, error):
    a = load(aid)
    changed[aid] = "error: " + " ".join(str(error).split())[:300]
    print(f"[app] {a['title']}: {changed[aid]}")


def note():
    """For the model, with your next message: what happened in the apps since it last heard of them."""
    out = []
    for aid, what in list(changed.items()):
        try:
            a = load(aid)
        except KeyError:
            changed.pop(aid, None)
            continue
        if what.startswith("error"):
            out.append(f'The app "{a["title"]}" does not work, {what}.')
        else:
            s = json.dumps(a.get("state"), ensure_ascii=False)
            out.append(f'In the app "{a["title"]}" the user has now: {s if len(s) <= TOLD else s[:TOLD] + "…"}')
    return " ".join(out)


def told():
    changed.clear()


def card(a):
    """What stands in the chat: the page asks for the rest."""
    return {"id": a["id"], "kind": "app", "title": a["title"], "version": a["version"], **({"server": a["server"]} if a.get("server") else {})}
