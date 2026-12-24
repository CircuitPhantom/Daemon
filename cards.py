"""Live cards: what is easier to see than to hear shows up in the chat while Daemon talks (the show_card tool).

  timer   "10 min"                          counts down; when it ends you hear it in the call, else you get a message
  list    one entry per line, "[x] milk" = done
  table   a markdown table, or lines like  a | b | c  (the first line is the head)
  bars / line   lines like  Monday: 12.5
  code    the code (a first line ```python names the language)
  note    short text
Any card can have buttons ("Yes | No"): a tap sends that answer. Ticks on a list are told to the model with your next message.
A card with a title that is already on the screen replaces the old one, so a list can grow while you talk.
"""
import re
import threading
import time
import uuid

KINDS = ("timer", "list", "table", "bars", "line", "code", "note")
MAX_TIMER = 24 * 3600
_timers = {}                                 # id -> threading.Timer
_lock = threading.Lock()


def seconds(text):
    """ "10 min", "1h 30m", "90", "05:00" -> seconds, or None. A bare number is minutes."""
    t = str(text).strip().lower()
    m = re.fullmatch(r"(?:(\d+):)?(\d{1,2}):(\d{2})", t)
    if m:
        return int(m.group(1) or 0) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
    if re.fullmatch(r"\d+(?:[.,]\d+)?", t):
        return round(float(t.replace(",", ".")) * 60)
    parts = re.findall(r"(\d+(?:[.,]\d+)?)\s*(hours?|hrs?|h|saat|sa|minutes?|mins?|m|dakika|dk|seconds?|secs?|s|saniye|sn)(?![a-zçğıöşü])", t)
    if not parts:
        return None
    unit = lambda u: 3600 if u[0] == "h" or u in ("saat", "sa") else 60 if u[0] == "m" or u in ("dakika", "dk") else 1
    return round(sum(float(n.replace(",", ".")) * unit(u) for n, u in parts))


def _number(s):
    s = re.sub(r"[^\d.,\-]", "", s)
    if "," in s and "." in s:                                # the last one is the decimal sign
        s = s.replace("." if s.rfind(",") > s.rfind(".") else ",", "")
    if s.count(",") == 1 and len(s.split(",")[1]) != 3:
        s = s.replace(",", ".")
    try:
        return float(s.replace(",", ""))
    except ValueError:
        return None


def _row(line):
    return [c.strip()[:200] for c in line.strip().strip("|").split("|")]


def parse_buttons(text):
    """ "Yes | No | More => Tell me more about it" -> [{"label", "say"}]"""
    out = []
    for x in re.split(r"[|\n]", str(text or "")):
        label, _, say = (p.strip() for p in x.partition("=>"))
        label = re.sub(r"^[-*•]\s*", "", label).strip("[]\"' ")[:40]
        if label and all(b["label"] != label for b in out):
            out.append({"label": label, **({"say": say[:300]} if say else {})})
    return out[:8]


def describe(c):
    """The card in words, for the model when a chat is opened again."""
    k = c["kind"]
    if k == "app":
        return f"an app you made: \"{c['title']}\"" if not c.get("server") else f"the app of {c['server']}: \"{c['title']}\""
    if k == "list":
        body = "; ".join(("[x] " if i["done"] else "[ ] ") + i["text"] for i in c["items"])
    elif k == "table":
        body = " / ".join(" | ".join(r) for r in [c["head"], *c["rows"]])
    elif k in ("bars", "line"):
        body = "; ".join(f"{p['label']}: {p['text']}" for p in c["points"])
    elif k == "timer":
        body = f"{c['seconds']} s, ends {time.strftime('%H:%M', time.localtime(c['ends']))}"
    else:
        body = c["text"]
    return f"{k} \"{c['title']}\": {body[:600]}"


def make(kind, title, content, buttons=""):
    """-> the card as the page draws it. ValueError says what is wrong (the model reads it)."""
    kind = {"bar": "bars", "chart": "bars", "todo": "list", "checklist": "list", "text": "note"}.get(str(kind).strip().lower(), str(kind).strip().lower())
    title, text = " ".join(str(title).split())[:80], str(content or "").strip()[:6000]
    if kind not in KINDS:
        raise ValueError("kind must be one of " + ", ".join(KINDS))
    if not title:
        raise ValueError("the card needs a title")
    card = {"id": uuid.uuid5(uuid.NAMESPACE_URL, title.lower()).hex[:12], "kind": kind, "title": title}
    b = parse_buttons(buttons)
    if b:
        card["buttons"] = b
    lines = [x for x in text.splitlines() if x.strip()]
    if kind == "timer":
        s = seconds(text)
        if s is None or not 0 <= s <= MAX_TIMER:
            raise ValueError('write how long, like "10 min" (0 stops it, at most 24 hours)')
        return {**card, "seconds": s, "ends": time.time() + s}
    if not lines:
        raise ValueError("the content is empty")
    if kind == "list":
        items = []
        for x in lines[:60]:
            m = re.match(r"\s*(?:[-*•]|\d+[.)])?\s*(?:\[([ xX])\])?\s*(.+)", x)
            items.append({"text": m.group(2).strip()[:300], "done": (m.group(1) or " ") in "xX"})
        return {**card, "items": items}
    if kind == "table":
        rows = [_row(x) for x in lines if not re.fullmatch(r"[\s|:\-]+", x)][:41]
        wide = max(map(len, rows))
        if wide < 2 or len(rows) < 2:
            raise ValueError("a table needs a head and rows, with | between the cells")
        rows = [(r + [""] * wide)[: min(wide, 8)] for r in rows]
        return {**card, "head": rows[0], "rows": rows[1:]}
    if kind in ("bars", "line"):
        points = []
        for x in lines[:60]:
            m = re.match(r"\s*(?:[-*•]\s*)?(.+?)\s*[:=|]\s*([^:=|]*\d[^:=|]*)$", x)
            v = _number(m.group(2)) if m else None
            if v is None:
                raise ValueError(f'write every value as "label: number"; this line is not: {x.strip()[:60]}')
            points.append({"label": m.group(1)[:40], "value": v, "text": m.group(2).strip()[:20]})
        if len(points) < 2:
            raise ValueError("a chart needs at least two values")
        return {**card, "points": points}
    if kind == "code":
        m = re.match(r"```([\w+#-]*)\n(.*?)(?:\n```)?\s*$", text, re.S)
        return {**card, "lang": (m.group(1) if m else "")[:20], "text": m.group(2) if m else text}
    return {**card, "text": text}


def start_timer(card, rings):
    """Rings when it ends, on the server, so it also works with the page closed. The same title sets it again."""
    stop_timer(card["id"])
    if card["seconds"] <= 0:
        return

    def go():
        with _lock:
            _timers.pop(card["id"], None)
        rings(card)
    t = threading.Timer(card["seconds"], go)
    t.daemon = True
    with _lock:
        _timers[card["id"]] = t
    t.start()


def stop_timer(cid):
    with _lock:
        t = _timers.pop(cid, None)
    if t:
        t.cancel()
    return bool(t)
