"""Search by meaning in what Daemon knows: saved memories, the inbox and earlier chats.

Every text becomes a vector (an "embedding") through the /embeddings API of OpenRouter (or any OpenAI-compatible service); a
question is compared with all of them, so "the thing about my bike's brakes" also finds "V-brake pads, 72 mm". The vectors
are kept in semindex.db next to config.yaml (override: DAEMON_SEMINDEX). New texts are added every few minutes in the background; what
you delete is removed from the index too. Without it (or when it fails) the search goes by words, as before.

config.yaml:
  search:
    embedding_model: auto        # auto = qwen/qwen3-embedding-8b when the llm is on OpenRouter; "off", or a model name
    embedding_base_url: ''       # empty = llm.base_url
    embedding_api_key: ''        # empty = llm.api_key
The texts go to that service, like your chats go to the model.
"""
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import urllib.request
from pathlib import Path

import numpy as np




class _Config:
    """model_config, imported when it is needed: it imports tools.py, which imports this file."""
    def __getattr__(self, name):
        import model_config as mc
        return getattr(mc, name)


model_config = _Config()
AUTO_MODEL = "qwen/qwen3-embedding-8b"
DIM = 512                        # the first numbers carry most of the meaning in these models; keeps the file small
MAX_TEXT = 2000
BATCH = 48
SYNC_EVERY = 600
MIN_SCORE = 0.32                 # below this it is not about the same thing
_lock = threading.RLock()
_syncing = threading.Lock()
_s = {"at": 0.0, "error": "", "matrix": None, "keys": []}
ASK = "Instruct: Given a question, find the notes and conversations that are about it\nQuery: "


def service():
    """(base_url, key, model) or None when it is off."""
    s, c = model_config.search, model_config.llm
    model = str(s.get("embedding_model") or "").strip()
    if model.lower() in ("", "off", "false", "none"):
        return None
    base, key = s.get("embedding_base_url") or c["base_url"], s.get("embedding_api_key") or c["api_key"]
    if model.lower() == "auto":
        import llm_usage
        if not llm_usage.is_openrouter(base):
            return None
        model = AUTO_MODEL
    return (base.rstrip("/"), key, model) if base and key else None


def _path():
    return Path(os.environ.get("DAEMON_SEMINDEX") or model_config.CONFIG_PATH.with_name("semindex.db"))


def _db():
    p = _path()
    new = not p.exists()
    db = sqlite3.connect(p, timeout=10)
    db.execute("create table if not exists items (key text primary key, hash text, model text, vec blob)")
    if new:
        os.chmod(p, 0o600)
    return db


def embed(texts, timeout=30):
    """Vectors (one row per text, length 1)."""
    base, key, model = service()
    req = urllib.request.Request(base + "/embeddings", data=json.dumps({"model": model, "input": texts}).encode(), method="POST", headers={
        "Authorization": "Bearer " + key, "Content-Type": "application/json", "User-Agent": "daemon/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read())
    rows = sorted(d["data"], key=lambda x: x.get("index", 0))
    if len(rows) != len(texts):
        raise ValueError("the service returned a different number of vectors")
    if d.get("usage"):
        import llm_usage
        llm_usage.add("search", model, d["usage"])
    v = np.array([x["embedding"][:DIM] for x in rows], dtype=np.float32)
    return v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-9)


def _place(chat, i):
    """Place in the log now (a very long chat loses its oldest exchanges)."""
    n = int(i) - int(chat.get("dropped") or 0)
    if n < 0:
        raise IndexError(i)
    return n


# ── what is searched: key -> text ──
def _chat_texts():
    import chats
    out = {}
    if not chats.CHAT_DIR.exists():
        return out
    for p in chats.CHAT_DIR.glob("*.json"):
        try:
            c = chats.load(p.stem)
        except KeyError:
            continue
        shift = c.get("dropped", 0)
        for i, t in enumerate(c["log"]):
            text = f"{t.get('user') or ''}\n{t.get('reply') or ''}".strip()
            if t.get("error") or len(re.findall(r"\w+", text)) < 6:         # "ok", "thanks"
                continue
            out[f"chat:{c['id']}:{shift + i}"] = text
    return out


def corpus():
    import inbox
    import memstore
    out = {f"memory:{x['id']}": x["text"] for x in memstore.items()}
    for x in inbox.items():
        text = " ".join(str(x.get(k) or "") for k in ("title", "text", "excerpt")) + " " + " ".join(x.get("tags") or []) + \
            " " + " ".join(f.get("name", "") for f in x.get("files") or [])
        if text.strip():
            out[f"inbox:{x['id']}"] = text.strip()
    out.update(_chat_texts())
    return out


def sync(limit=2000):
    """Brings the index up to date. Returns how many texts were added or changed."""
    svc = service()
    if svc is None or not _syncing.acquire(blocking=False):
        return 0
    try:
        texts = {k: " ".join(t.split())[:MAX_TEXT] for k, t in corpus().items()}
        with _lock:
            db = _db()
            have = dict((k, (h, m)) for k, h, m in db.execute("select key, hash, model from items"))
            gone = [k for k in have if k not in texts]
            db.executemany("delete from items where key = ?", [(k,) for k in gone])
            db.commit()
            db.close()
        digest = {k: hashlib.sha1(t.encode()).hexdigest() for k, t in texts.items()}
        todo = [k for k in texts if have.get(k) != (digest[k], svc[2])][:limit]
        for i in range(0, len(todo), BATCH):
            part = todo[i:i + BATCH]
            vecs = embed([texts[k] for k in part])
            with _lock:
                db = _db()
                db.executemany("insert or replace into items values (?, ?, ?, ?)",
                               [(k, digest[k], svc[2], v.astype(np.float16).tobytes()) for k, v in zip(part, vecs)])
                db.commit()
                db.close()
        if todo or gone:
            _s["matrix"] = None
            print(f"[search] index: {len(todo)} new or changed, {len(gone)} removed")
        _s.update(at=time.time(), error="")
        return len(todo)
    except Exception as e:
        _s.update(at=time.time(), error=f"{type(e).__name__}: {str(e)[:120]}")
        print("[search] the index could not be updated:", _s["error"])
        return 0
    finally:
        _syncing.release()


def tick():
    """Called often from the background loop (routines.py)."""
    if service() and time.time() - _s["at"] >= SYNC_EVERY:
        sync()


def _matrix(model):
    with _lock:
        if _s["matrix"] is None:
            db = _db()
            rows = db.execute("select key, vec from items where model = ?", (model,)).fetchall()
            db.close()
            rows = [(k, v) for k, v in rows if len(v) == DIM * 2]
            _s["keys"] = [k for k, _ in rows]
            _s["matrix"] = np.array([np.frombuffer(v, dtype=np.float16) for _, v in rows], dtype=np.float32).reshape(len(rows), -1)
        return _s["keys"], _s["matrix"]


def find(query, kinds=("memory", "inbox", "chat"), limit=8):
    """[(key, score)] best first, or None when the search by meaning is not available."""
    svc = service()
    q = " ".join(str(query).split())[:500]
    if svc is None or not q:
        return None
    try:
        keys, m = _matrix(svc[2])
        if not len(keys):
            return None
        v = embed([(ASK if "qwen3-embedding" in svc[2].lower() else "") + q], timeout=8)[0]
        if m.shape[1] != len(v):
            return None
        score = m @ v
    except Exception as e:
        print("[search] by words, the meaning search failed:", type(e).__name__, str(e)[:120])
        return None
    out = []
    for i in np.argsort(-score):
        if score[i] < MIN_SCORE or len(out) >= limit:
            break
        if keys[i].split(":", 1)[0] in kinds:
            out.append((keys[i], float(score[i])))
    return out


def chat_hits(query, limit=30):
    """Earlier chats about `query`: rows like chats.search(), each chat once."""
    import chats
    out, seen = [], set()
    for key, score in find(query, ("chat",), limit * 3) or []:
        _, cid, i = key.split(":")
        if cid in seen:
            continue
        seen.add(cid)
        try:
            c = chats.load(cid)
            t = c["log"][_place(c, i)]
        except (KeyError, IndexError):
            continue
        out.append({"id": cid, "title": c["title"] or "Untitled", "updated": c["updated"], "turns": len(c["log"]), "task": bool(c.get("run")),
                    "snippet": " ".join((t.get("user") or t.get("reply") or "").split())[:140], "hits": 1, "score": round(score, 3)})
        if len(out) >= limit:
            break
    return out


def status():
    svc = service()
    n = 0
    if svc:
        try:
            with _lock:
                db = _db()
                n = db.execute("select count(*) from items").fetchone()[0]
                db.close()
        except sqlite3.Error:
            pass
    return {"on": bool(svc), "model": svc[2] if svc else "", "items": n, "error": _s["error"]}


# ── the tool ──
def search_past(query: str) -> str:
    """
    Search the user's earlier chats, saved memories and inbox by meaning. Use it when they refer to something from before

    Args:
      query: What to look for, in a few words or a sentence, e.g. "which brake pads fit my bike"

    Returns:
      results: The best matching pieces with their date
    """
    import chats
    import inbox
    import memstore
    hits = find(query, limit=8)
    lines = []
    if hits is None:                                         # by words
        low = {w for w in re.findall(r"\w{3,}", str(query).lower())}
        lines += [f"Memory ({x['page']}): " + x["text"] for x in memstore.items() if low & set(re.findall(r"\w{3,}", x["text"].lower()))][:4]
        lines += ["Inbox: " + inbox.line(x) for x in inbox.search(query, 4)]
        for w in [query] + sorted(low, key=len, reverse=True)[:3]:
            for c in chats.search(w, 4):
                line = f"Chat {time.strftime('%Y-%m-%d', time.localtime(c['updated']))} \"{c['title']}\": {c['snippet']}"
                if line not in lines:
                    lines.append(line)
    else:
        mem = {x["id"]: f"({x['page']}): " + x["text"] for x in memstore.items()}
        for key, _score in hits:
            kind, rest = key.split(":", 1)
            if kind == "memory" and rest in mem:
                lines.append("Memory " + mem[rest])
            elif kind == "inbox":
                x = inbox.get(rest)
                if x:
                    lines.append("Inbox: " + inbox.line(x, True))
            elif kind == "chat":
                cid, _, i = rest.partition(":")
                try:
                    c = chats.load(cid)
                    t = c["log"][_place(c, i)]
                except (KeyError, IndexError, ValueError):
                    continue
                day = time.strftime("%Y-%m-%d", time.localtime(c["updated"]))
                lines.append(f"Chat {day} \"{c['title']}\"\n  User: {' '.join((t.get('user') or '').split())[:300]}\n"
                             f"  You: {' '.join((t.get('reply') or '').split())[:450]}")
    return "\n".join(lines[:12]) or "Nothing from before matches that."


TOOLS = {"search_past": search_past}
