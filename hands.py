"""Fast hands: looks at the screen and works the mouse and keyboard, many times a second. Runs on the LAPTOP (daemon-agent.py,
only with --allow screen_input), or on the server when Daemon runs on the computer you sit at (DAEMON_ALLOW_INPUT=1).

control.py (server) decides what to do, this file does it. The tool `screen_hands` has one argument `do`:
  begin   control mode starts: which apps and windows are there. Your mouse is watched from now on
  look    a picture of the screen, after it stopped changing
  ops     a list of actions, one after the other; then a picture (look=True)
  settle  only waits until the screen stops changing
  stop    drops the actions that are left (used while `ops` is still running)
  end     control mode is over

It stops by itself when you move the mouse, when ~/.daemon-pause appears (deleted again: bind a key to `touch ~/.daemon-pause`)
or while ~/.daemon-stop exists. Before a second click of the same list it checks that the place still looks as the model saw it.

The actions are also what the model writes, one per line (parse()):
  click X Y what it is | double X Y .. | right X Y .. | move X Y | drag X Y X2 Y2 | type TEXT | key ctrl+l | scroll down 5 [X Y]
  open APP | focus WINDOW | workspace N | screen NAME | wait 500
"""
import io
import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

STOP_FILE, PAUSE_FILE = Path.home() / ".daemon-stop", Path.home() / ".daemon-pause"
POINTER = ("click", "double", "right", "move", "drag")
NUM = r"(-?\d+(?:\.\d+)?)"
XY = NUM + r"\s*[, ]\s*" + NUM
# Windows whose text is private: no picture is taken while one is on the screen.
PRIVATE = re.compile(r"keepass|bitwarden|1password|seahorse|proton.?pass|enpass|polkit|pinentry|gcr-prompter|authentication required", re.I)
TERMINAL = re.compile(r"kitty|foot|alacritty|wezterm|konsole|ghostty|terminal|terminator|tilix|xterm|urxvt|rio\b|\bst\b", re.I)
CHAT = re.compile(r"signal|discord|vesktop|telegram|whatsapp|slack|element|teams|thunderbird|gmail|outlook|messenger|\bmail\b|instagram|"
                  r"/ x\b|twitter|bluesky|mastodon|reddit", re.I)


# ───────────────────────── the language ─────────────────────────
def parse(line):
    """One line -> {"op": ..., ...}, or None when it is not an action."""
    s = re.sub(r"^\s*(?:[-*>•]|\d+[.)])\s+", "", str(line)).strip().strip("`").strip()
    m = re.match(r"([a-z_]+)[:\s]*(.*)$", s, re.I | re.S)
    if not m:
        return None
    op, rest = m[1].lower(), m[2].strip()
    op = {"double_click": "double", "doubleclick": "double", "right_click": "right", "rightclick": "right", "press": "key", "launch": "open",
          "switch": "focus", "left_click": "click", "pause": "wait"}.get(op, op)
    if op in ("click", "double", "right", "move"):
        p = re.match(r"\(?\s*" + XY + r"\s*\)?[\s,:-]*(.*)$", rest, re.S)
        return {"op": op, "x": float(p[1]), "y": float(p[2]), "what": p[3].strip().strip("\"'")[:80]} if p else None
    if op == "drag":
        p = re.match(XY + r"\D+?" + XY, rest)
        return {"op": op, "x": float(p[1]), "y": float(p[2]), "x2": float(p[3]), "y2": float(p[4])} if p else None
    if op == "type":
        if len(rest) > 1 and rest[0] == rest[-1] == '"':
            rest = rest[1:-1]
        rest = rest.replace("\\n", "\n")
        return {"op": op, "text": rest[:2000]} if rest else None
    if op == "key":
        p = re.match(r"((?:[^\s,+]+\s*\+\s*)*[^\s,+]+(?:\s*,\s*(?:[^\s,+]+\s*\+\s*)*[^\s,+]+)*)\s*(.*)$", rest)
        return {"op": op, "keys": re.sub(r"\s+", "", p[1]).lower(), "what": p[2][:80]} if p else None
    if op == "scroll":
        p = re.match(r"(up|down)?\s*(\d+)?(?:\s+(?:at\s+)?" + XY + r")?", rest, re.I)
        n = max(1, min(30, int(p[2] or 5)))
        d = {"op": op, "amount": -n if (p[1] or "").lower() == "up" else n}
        return {**d, "x": float(p[3]), "y": float(p[4])} if p[3] else d
    if op in ("open", "focus", "screen"):
        return {"op": op, "name": rest.strip("\"'").rstrip(".")[:60]} if rest else None
    if op == "workspace":
        p = re.match(r"(\d{1,2})\b", rest)
        return {"op": op, "n": int(p[1])} if p else None
    if op == "wait":
        p = re.match(r"(\d+)", rest)
        return {"op": op, "ms": max(100, min(5000, int(p[1]) if p else 600))}
    return None


def words(o):
    """The action in a few words, for the page, the log and the model."""
    k, at = o["op"], f"{o['x']:g} {o['y']:g}" if "x" in o else ""
    if k in ("click", "double", "right", "move"):
        return f"{k} {at} {o.get('what', '')}".strip()
    if k == "drag":
        return f"drag {at} {o['x2']:g} {o['y2']:g}"
    if k == "type":
        t = o["text"].replace("\n", "\\n")
        return "type " + (t if len(t) <= 80 else t[:79] + "…")
    if k == "key":
        return f"key {o['keys']} {o.get('what', '')}".strip()
    if k == "scroll":
        return f"scroll {'up' if o['amount'] < 0 else 'down'} {abs(o['amount'])}"
    if k == "wait":
        return f"wait {o['ms']}"
    return f"{k} {o.get('name', o.get('n', ''))}".strip()


# ───────────────────────── this desktop ─────────────────────────
_lock = threading.Lock()                     # one list of actions at a time
_halt = threading.Event()
_s = {"on": False, "busy": 0.0, "user": 0.0, "watch": None, "desk": None, "apps": None, "view": None, "monitor": "", "typed": "", "front": "", "starting": {}}


def _desk():
    import screeninput as si
    if _s["desk"] is None:
        _s["desk"] = si.detect()
    return _s["desk"]


def _json(*args):
    import screeninput as si
    ok, out = si.run(["hyprctl", "-j", *args])
    try:
        return json.loads(out) if ok else None
    except ValueError:
        return None


def windows():
    """[{address, class, title, monitor, workspace}] of the open windows (Hyprland), newest use first; [] elsewhere."""
    if _desk().get("compositor") != "hyprland":
        return []
    out = [c for c in _json("clients") or [] if c.get("mapped", True) and not c.get("hidden")]
    out.sort(key=lambda c: c.get("focusHistoryID", 99))
    return [{"address": c.get("address", ""), "class": str(c.get("class") or c.get("initialClass") or ""), "title": str(c.get("title") or ""),
             "monitor": c.get("monitor"), "workspace": (c.get("workspace") or {}).get("id")} for c in out]


def active():
    import tools
    return tools._active_window()


def apps():
    """{lower-case name: name to start} of the installed programs that have a menu entry."""
    import tools
    if _s["apps"] is None:
        found = {}
        for e in tools._desktop_entries():
            for n in (e["stem"], e["stem"].split(".")[-1], e["name"]):
                found.setdefault(n.lower(), e["stem"])
        _s["apps"] = found
    return _s["apps"]


def find_window(name):
    q = re.sub(r"[^a-z0-9]+", "", name.lower())
    if not q:
        return None
    norm = lambda t: re.sub(r"[^a-z0-9]+", "", t.lower())
    ws = windows()
    for test in (lambda w: norm(w["class"]) == q or norm(w["class"].split(".")[-1]) == q, lambda w: q in norm(w["class"]), lambda w: q in norm(w["title"])):
        w = next((w for w in ws if test(w)), None)
        if w:
            return w
    return None


def _dispatch(classic, lua):
    """Hyprland before 0.55 wants the classic words, later ones Lua. The one that worked is tried first the next time."""
    import screeninput as si
    order = [lua, classic] if si._hypr["classic"] is False else [classic, lua]
    out = ""
    for c in order:
        ok, out = si.run(["hyprctl", "dispatch", *(c if isinstance(c, list) else [c])])
        if ok and not si._bad(out):
            si._hypr["classic"] = c is classic
            return
    raise RuntimeError(f"Hyprland refused it: {out[:100]}")


def focus(w):
    _dispatch(["focuswindow", "address:" + w["address"]], 'hl.dsp.focus({ window = "address:%s" })' % w["address"])


# ───────────────────────── looking ─────────────────────────
def _grab(box, scale=0.0):
    """The area (x, y, w, h) of the screen as a picture. box None: everything."""
    from PIL import Image
    if shutil.which("grim") and _desk()["session"] == "wayland":
        cmd = ["grim", "-t", "ppm"] + (["-s", str(scale)] if scale else [])
        if box:
            cmd += ["-g", "%d,%d %dx%d" % tuple(int(round(v)) for v in box)]
        r = subprocess.run(cmd + ["-"], capture_output=True, timeout=5)
        if r.returncode:
            raise RuntimeError("grim: " + (r.stderr or b"").decode("utf-8", "replace").strip()[:120])
        return Image.open(io.BytesIO(r.stdout)).convert("RGB")
    from PIL import ImageGrab
    im = ImageGrab.grab()
    return im.crop((box[0], box[1], box[0] + box[2], box[1] + box[3])) if box else im.convert("RGB")


def _where():
    """(x, y, w, h, name) of the screen we work on: the one the model chose, else the one with the focus."""
    import screeninput as si
    return si.monitor_box(_desk(), _s["monitor"])


def _differs(a, b, level=12):
    """The part of the pixels (0..1) that changed between two small grey pictures."""
    from PIL import ImageChops
    if a.size != b.size:
        return 1.0
    h = ImageChops.difference(a, b).histogram()
    return sum(h[level:]) / max(1, a.size[0] * a.size[1])


def settle(most=0.8, least=0.12):
    """Waits until two pictures in a row are the same (a video or a blinking cursor does not hold it up for longer than `most`)."""
    t0, old = time.monotonic(), None
    while time.monotonic() - t0 < most and not _halt.is_set():
        w = _where()
        im = _grab(w[:4] if w else None, 0.25).convert("L").resize((160, 90))
        if old is not None and _differs(old, im) < 0.004 and time.monotonic() - t0 >= least:
            break
        old = im
        time.sleep(0.03)
    return time.monotonic() - t0


def _private():
    if PRIVATE.search(active() or ""):
        return True
    w = _where()
    if not w or _desk().get("compositor") != "hyprland":
        return False
    import screeninput as si
    m = next((m for m in si.monitors(_desk()) if m["name"] == w[4]), None)
    return bool(m) and any(PRIVATE.search(c["class"]) for c in windows() if c["monitor"] == m["id"] and c["workspace"] == m.get("ws"))


def _wait_for_change(most=1.2):
    """Until the screen looks different from the last picture, then until it is quiet again."""
    t0 = time.monotonic()
    while _s["view"] is not None and time.monotonic() - t0 < most and not _halt.is_set():
        w = _where()
        im = _grab(w[:4] if w else None, 0.25).convert("L").resize((160, 90))
        if _differs(_s["view"].resize((160, 90)), im, 20) >= 0.01:
            settle(0.6)
            return
        time.sleep(0.05)


def look(px=1280, quality=72):
    """-> (what is on it, JPEG). The coordinates of the next actions refer to this picture."""
    import screeninput as si
    import tools
    if _private():
        return {"private": True, "window": "a private window"}, b""
    w, _s["front"] = _where(), _front()
    im = _grab(w[:4] if w else None)
    real = im.size
    if max(im.size) > px:
        im.thumbnail((px, px))
    box = w[:4] if w else None
    tools.grab_geometry.update(real=real, view=im.size, box=box, at=time.time())
    old, _s["view"] = _s["view"], im.convert("L")
    same = old is not None and old.size == im.size and _differs(old.resize((320, 180)), _s["view"].resize((320, 180)), 20) < 0.002
    pos = si.pointer_position(_desk())
    im = tools._mark_pointer(im, tools._to_view(pos, box or (0, 0, *real), im.size), r=7)
    out = io.BytesIO()
    im.save(out, "JPEG", quality=quality)
    info = {"size": list(im.size), "window": active()[:160], **({"same": True} if same else {})}
    if w:
        shown = si.screen_windows(_desk())
        info.update(screen=w[4], screens={n: shown.get(n, []) for n in [m["name"] for m in si.monitors(_desk())]})
    return info, out.getvalue()


def _same_place(x, y):
    """Does the screen around (x, y) still look like the picture the model chose the place on?"""
    import tools
    view, (vw, vh), box = _s["view"], tools.grab_geometry["view"], tools.grab_geometry.get("box")
    if view is None or not box:
        return True
    x0, y0 = max(0, min(vw - 90, int(x) - 45)), max(0, min(vh - 50, int(y) - 25))
    kx, ky = box[2] / vw, box[3] / vh
    now = _grab((box[0] + x0 * kx, box[1] + y0 * ky, 90 * kx, 50 * ky)).convert("L").resize((90, 50))
    return _differs(view.crop((x0, y0, x0 + 90, y0 + 50)), now, 40) < 0.25


# ───────────────────────── your hand on the mouse ─────────────────────────
def _watch():
    """You move the mouse yourself: everything stops. A jump (a program moved the pointer) is not a hand, a hand moves on and on."""
    import screeninput as si
    old, run_ = None, 0
    while _s["on"]:
        time.sleep(0.05)
        try:
            pos = si.pointer_position(_desk())
        except Exception:
            pos = None
        if time.monotonic() < _s["busy"] or pos is None:
            old, run_ = pos, 0
            continue
        run_ = run_ + 1 if old is not None and pos != old else 0
        old = pos
        if run_ >= 4:
            _s["user"], run_ = time.monotonic(), 0
            _halt.set()


def _stopped():
    if STOP_FILE.exists():
        return "brake"
    if PAUSE_FILE.exists():
        try:
            PAUSE_FILE.unlink()
        except OSError:
            pass
        _halt.set()
        return "key"
    if time.monotonic() - _s["user"] < 1.0:
        return "mouse"
    return "stop" if _halt.is_set() else ""


# ───────────────────────── doing ─────────────────────────
class Need(Exception):
    """Not without your OK."""


def _input(**args):
    import tools
    out = tools.screen_input(**args)
    if not out.startswith("OK "):
        raise RuntimeError(out.replace("Error: ", "", 1)[:200])


def _open(name):
    q = name.lower().strip()
    w = find_window(q)
    if w:
        focus(w)
        return
    import tools
    exe = (q if q in tools._app_aliases() else "") or apps().get(q) or apps().get(q.replace(" ", "-")) or apps().get(q.replace(" ", ""))
    if not exe:
        near = [n for n in apps() if q in n]
        if len({apps()[n] for n in near}) != 1:
            raise RuntimeError(f"there is no app called {name}" + (f" (similar: {', '.join(sorted(near)[:5])})" if near else ""))
        exe = apps()[near[0]]
    before = {w["address"] for w in windows()}
    if time.monotonic() - _s["starting"].get(exe, -99) > 15:              # else it is still starting: wait for it, not a second one
        out = tools.open_app(exe)
        if out.startswith("Error"):
            raise RuntimeError(out[7:200])
        _s["starting"][exe] = time.monotonic()
    end = time.monotonic() + (8 if _desk().get("compositor") == "hyprland" else 1.5)
    while time.monotonic() < end and not _halt.is_set():                 # until its window is there
        time.sleep(0.05)
        if _desk().get("compositor") == "hyprland" and {w["address"] for w in windows()} - before:
            _s["starting"].pop(exe, None)
            break


def _enter_asks(o, ok):
    """Enter runs a command in a terminal and sends a message in a chat."""
    if ok:
        return
    win = active() or ""
    if TERMINAL.search(win.split(":")[0]):
        raise Need(f"run this in the terminal: {_s['typed'][-200:] or '(what is written there)'}")
    if CHAT.search(win):
        raise Need(f"press enter in {win[:50]}" + (f": {_s['typed'][-200:]}" if _s["typed"] else ""))


def _one(o, ok):
    import screeninput as si
    k = o["op"]
    if k in ("click", "double", "right", "move"):
        _input(action={"double": "double_click", "right": "right_click"}.get(k, k), x=o["x"], y=o["y"])
        _s["typed"] = ""
    elif k == "drag":
        _input(action="drag", x=o["x"], y=o["y"], x2=o["x2"], y2=o["y2"])
    elif k == "type":
        if "\n" in o["text"]:
            _enter_asks(o, ok)
        old, si.TYPE_DELAY = si.TYPE_DELAY, 5
        try:
            for part in re.findall(r"[^\n]{1,60}|\n", o["text"]):         # in pieces, so "stop" does not have to wait for the end
                if _stopped():
                    return
                _input(action="type", text=part)
        finally:
            si.TYPE_DELAY = old
        _s["typed"] = (_s["typed"] + o["text"])[-400:]
    elif k == "key":
        if re.search(r"(^|,|\+)(enter|return)(,|$)", o["keys"]):
            _enter_asks(o, ok)
            _s["typed"] = ""
        _input(action="key", keys=o["keys"])
    elif k == "scroll":
        _input(action="scroll", amount=o["amount"], x=int(o.get("x", 0)), y=int(o.get("y", 0)))
    elif k == "open":
        _open(o["name"])
    elif k == "focus":
        w = find_window(o["name"])
        if not w:
            raise RuntimeError(f"there is no window {o['name']}. Open: {', '.join(dict.fromkeys(w['class'] for w in windows())) or 'unknown'}")
        focus(w)
    elif k == "workspace":
        _dispatch(["workspace", str(o["n"])], 'hl.dsp.focus({ workspace = "%d" })' % o["n"])
    elif k == "screen":
        import screeninput as si2
        names = [m["name"] for m in si2.monitors(_desk())]
        hit = next((n for n in names if n.lower() == o["name"].lower()), None)
        if not hit:
            raise RuntimeError(f"there is no screen {o['name']} (there are: {', '.join(names)})")
        _s["monitor"] = hit
    elif k == "wait":
        _halt.wait(o["ms"] / 1000)
    if k in ("open", "focus", "workspace"):
        _s["monitor"], _s["typed"] = "", ""                               # work where that window is


def _front():
    w = _json("activewindow") if _desk().get("compositor") == "hyprland" else None
    return str(w.get("address") or "") if isinstance(w, dict) else ""


def _back_to_work():
    """You said yes, maybe with the mouse on Daemon's own page: that hand is not a "stop", and the window from before gets the focus."""
    _s["user"] = 0.0
    if _s["front"] and _front() != _s["front"] and any(w["address"] == _s["front"] for w in windows()):
        focus({"address": _s["front"]})
        time.sleep(0.12)


def ops(todo, ok=False):
    """Does the actions in order. -> {"done": how many, and what ended it: "stopped" | "need" | "error" | "changed"}"""
    moved = False
    if ok:
        _back_to_work()
    for i, o in enumerate(todo):
        why = _stopped()
        if why:
            return {"done": i, "stopped": why}
        _s["busy"] = time.monotonic() + 30
        try:
            if o["op"] in POINTER and (moved or o.get("after")):         # after: an action came between the picture and this one
                settle(0.35, 0.05)
                if not _same_place(o["x"], o["y"]):
                    return {"done": i, "changed": True}
            _one(o, ok)
        except Need as e:
            _s["front"] = _front()
            return {"done": i, "need": str(e)}
        except Exception as e:
            return {"done": i, "error": f"{e}"[:240] or type(e).__name__}
        finally:
            _s["busy"] = time.monotonic() + 0.25
        moved = moved or o["op"] not in ("move", "wait")
        why = _stopped()
        if why:
            return {"done": i + 1, "stopped": why}
    _s["front"] = _front()
    return {"done": len(todo)}


SLOW = ("open", "focus", "workspace", "screen")


def screen_hands(do="look", ops_=None, look_=True, ok=False, px=1280, most=0.8, aliases=None, changed=False):
    """What the server calls. -> (JSON text, JPEG or b"")"""
    try:
        if do == "stop":
            _halt.set()
            return json.dumps({"stopped": "stop"}), b""
        if do == "end":
            _s["on"] = False
            _halt.set()
            return "{}", b""
        with _lock:
            _halt.clear()
            if do == "begin":
                import screeninput as si
                import tools
                if aliases:
                    tools.hooks.setdefault("app_aliases", lambda: aliases)
                _s.update(desk=None, apps=None, monitor="", typed="", user=0.0, starting={}, view=None)
                d = _desk()
                if d["missing"] or not d["move"]:
                    return json.dumps({"error": "this desktop cannot be controlled yet, missing: " + (", ".join(d["missing"]) or "a way to move the pointer")}), b""
                if STOP_FILE.exists():
                    return json.dumps({"error": f"the emergency brake is on: delete {STOP_FILE}"}), b""
                PAUSE_FILE.unlink(missing_ok=True)
                try:
                    import PIL  # noqa: F401
                except ImportError:
                    return json.dumps({"error": "Pillow is missing on the laptop: agent-venv/bin/pip install pillow"}), b""
                if not _s["on"]:
                    _s["on"] = True
                    _s["watch"] = threading.Thread(target=_watch, daemon=True, name="hand-watch")
                    _s["watch"].start()
                if shutil.which("notify-send"):
                    subprocess.Popen(["notify-send", "-a", "Daemon", "Daemon can use this computer now", "Move the mouse or say stop to stop it."],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                info, jpg = look(px)
                return json.dumps({**info, "apps": sorted(apps())[:600], "desktop": si.describe(d).splitlines()[0]}), jpg
            if do == "settle":
                return json.dumps({"waited": round(settle(most), 2)}), b""
            res, t0 = {}, time.monotonic()
            if do == "ops":
                res = ops(ops_ or [], ok)
                res["took"] = round(time.monotonic() - t0, 3)
                if res.get("stopped") or res.get("need"):
                    return json.dumps(res), b""
                if look_ and ops_:
                    slow = any(o["op"] in SLOW or o["op"] == "key" and "enter" in o["keys"] for o in ops_)
                    settle(most * (1.5 if slow else 1), 0.25 if slow else 0.12)
            why = _stopped()
            if why:
                return json.dumps({**res, "stopped": why}), b""
            if not look_:
                return json.dumps(res), b""
            if changed:
                _wait_for_change()
            elif do == "look":
                settle(0.4, 0.05)
            info, jpg = look(px)
            return json.dumps({**res, **info, "all": round(time.monotonic() - t0, 3)}), jpg
    except Exception as e:
        return json.dumps({"error": f"{type(e).__name__}: {e}"[:300]}), b""
