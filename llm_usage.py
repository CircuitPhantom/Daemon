"""What the model costs, and what the service says about a model (OpenRouter).

  - every answer of OpenRouter says what it cost: the sums per day, model and kind of work are kept in llm_usage.json next to
    config.yaml (override: DAEMON_LLM_USAGE; the newest KEEP_DAYS days). Other services give tokens only.
  - account(): how much is spent today / this month on the key, and what is left. OpenRouter shows the balance of the whole
    account only to a management key (openrouter.ai > Settings > Management keys): put it in .env as
    DAEMON_LLM_MANAGEMENT_KEY. Without one, "left" is known only when the key itself has a credit limit.
  - model_info(): name, price, and whether the model looks at pictures, from OpenRouter's model list.
"""
import json
import os
import re
import threading
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

import model_config

KEEP_DAYS = 62
_lock = threading.RLock()
_models = {"at": 0.0, "tried": 0.0, "base": "", "by": {}}
_acc = {"at": 0.0, "key": "", "data": None}


def is_openrouter(base=None):
    host = urlparse(model_config.llm["base_url"] if base is None else base).hostname or ""
    return host == "openrouter.ai" or host.endswith(".openrouter.ai")


def _path():
    return Path(os.environ.get("DAEMON_LLM_USAGE") or model_config.CONFIG_PATH.with_name("llm_usage.json"))


def _read():
    try:
        d = json.loads(_path().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def add(kind, model, usage):
    """One answer: `usage` as the API sent it ({prompt_tokens, completion_tokens, cost, ...})."""
    if not isinstance(usage, dict):
        return
    num = lambda v: v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0
    cost, tin, tout = num(usage.get("cost")), num(usage.get("prompt_tokens")), num(usage.get("completion_tokens"))
    cached = num((usage.get("prompt_tokens_details") or {}).get("cached_tokens"))
    day = time.strftime("%Y-%m-%d")
    try:
        with _lock:
            d = _read()
            rows = d.setdefault(day, {})
            r = rows.setdefault(f"{kind}|{model}", {"calls": 0, "in": 0, "cached": 0, "out": 0, "cost": 0.0})
            r["calls"] += 1
            r["in"] += tin
            r["cached"] += cached
            r["out"] += tout
            r["cost"] = round(r["cost"] + cost, 8)
            for k in sorted(d)[:-KEEP_DAYS]:
                del d[k]
            model_config.atomic_write(_path(), json.dumps(d))
    except Exception as e:
        print("[llm] could not save the usage:", e)


def _sum(rows):
    out = {"calls": 0, "in": 0, "cached": 0, "out": 0, "cost": 0.0}
    for r in rows:
        for k in out:
            out[k] += r.get(k, 0)
    out["cost"] = round(out["cost"], 6)
    return out


def summary():
    """{"today", "month", "kinds"}: the answers Daemon got from the model API (speech services are not in it)."""
    with _lock:
        d = _read()
    today, month = time.strftime("%Y-%m-%d"), time.strftime("%Y-%m")
    rows = [(k, r) for day, v in d.items() if day.startswith(month) for k, r in v.items()]
    kinds = {}
    for k, r in rows:
        kinds.setdefault(k.split("|", 1)[0], []).append(r)
    models = {}
    for k, r in rows:
        models.setdefault(k.split("|", 1)[1], []).append(r)
    return {"today": _sum(d.get(today, {}).values()), "month": _sum(r for _, r in rows),
            "kinds": {k: _sum(v) for k, v in kinds.items()}, "models": {k: _sum(v) for k, v in models.items()}}


# ── asking OpenRouter ──
def _get(path, key, timeout=8):
    req = urllib.request.Request(model_config.llm["base_url"].rstrip("/") + path, headers={
        "Authorization": "Bearer " + key, "User-Agent": "daemon/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def account(max_age=600):
    """{"spent_today", "spent_month", "left", "left_of"} in dollars (left: None = not known), or None when not on OpenRouter."""
    c = model_config.llm
    if not is_openrouter() or not c["api_key"]:
        return None
    ident = c["api_key"] + "|" + c.get("management_key", "")
    with _lock:
        if _acc["key"] == ident and time.time() - _acc["at"] < max_age:
            return _acc["data"]
        old = _acc["data"] if _acc["key"] == ident else None
        _acc.update(at=time.time(), key=ident, data=old)              # one question at a time
    data = {"spent_today": None, "spent_month": None, "left": None, "left_of": ""}
    try:
        k = _get("/key", c["api_key"]).get("data") or {}
        data.update(spent_today=k.get("usage_daily"), spent_month=k.get("usage_monthly"))
        if isinstance(k.get("limit_remaining"), (int, float)):
            data.update(left=k["limit_remaining"], left_of="key")
    except Exception as e:
        print("[llm] could not read the key's usage:", type(e).__name__, str(e)[:100])
        data = dict(old or data)
    if c.get("management_key"):
        try:
            b = _get("/credits", c["management_key"]).get("data") or {}
            left = float(b["total_credits"]) - float(b["total_usage"])
            if data["left"] is None or left < data["left"]:
                data.update(left=left, left_of="account")
        except Exception as e:
            print("[llm] could not read the balance:", type(e).__name__, str(e)[:100])
    with _lock:
        _acc.update(at=time.time(), data=data)
    return data


def base_name(model):
    """The model without its routing suffix: "x/y:nitro" -> "x/y"."""
    return re.sub(r":(nitro|floor|online|exacto|extended|thinking|free)$", "", str(model or "").strip())


def _load_models(timeout=8):
    c = model_config.llm
    with _lock:
        _models["tried"] = time.time()
    by = {}
    for m in _get("/models", c["api_key"], timeout).get("data") or []:
        for name in (m.get("id"), m.get("canonical_slug")):
            if name:
                by.setdefault(name, m)
    if by:
        with _lock:
            _models.update(at=time.time(), base=c["base_url"], by=by)


def model_info(model, wait=True):
    """What OpenRouter lists for `model`, or None (another service, not listed, or the list could not be read)."""
    if not is_openrouter() or not model:
        return None
    with _lock:
        fresh = _models["base"] == model_config.llm["base_url"] and time.time() - _models["at"] < 86400
        may_try = time.time() - _models["tried"] > 300
    if not fresh and may_try:
        if wait:
            try:
                _load_models()
            except Exception as e:
                print("[llm] could not read the model list:", type(e).__name__, str(e)[:100])
        else:
            threading.Thread(target=lambda: model_info(model), daemon=True).start()
    with _lock:
        by = _models["by"]
        return by.get(model) or by.get(base_name(model))


def sees_images(model):
    """True / False from the model list, or None when it does not say."""
    m = model_info(model)
    mods = ((m or {}).get("architecture") or {}).get("input_modalities")
    return ("image" in mods) if isinstance(mods, list) and mods else None
