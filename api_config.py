"""Dashboard API for what used to need an edit of config.yaml: all settings (settings_schema.py), MCP servers (mcp_client.py),
event triggers (triggers.py) with their webhooks, and restarting Daemon."""
import os
import re
import subprocess
import threading

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse
from urllib.parse import urlsplit

import auth
import mcp_client
import mcp_oauth
import model_config
import mytools
import initiative
import promises
import settings_schema
import triggers
import undo

router = APIRouter()
hooks = APIRouter()              # /hook/...: on the dashboard, and on the public app when triggers.public_hooks is on
_restart_needed = [False]


def _bad(e, status=400):
    raise HTTPException(status_code=status, detail=str(e))


def _own_page(request):
    """Another website open in your browser must not change the settings (it can send a request, but not hide where from)."""
    o = request.headers.get("origin")
    if o and urlsplit(o).netloc.lower() not in {(request.headers.get(h) or "").lower() for h in ("host", "x-forwarded-host")}:
        _bad("this request came from another website", 403)


def _pin_needed(what):
    """Settings that decide which programs run on the server: only behind the PIN lock."""
    if not auth.active():
        _bad(f"{what} can only be set here when the PIN lock is on (Settings > Security). Or put it into config.yaml.", 403)


# ───────────────────────── settings ─────────────────────────
def config_view():
    model_config.reload_if_changed()
    return {"groups": settings_schema.view(), "restart_needed": _restart_needed[0], "can_restart": bool(os.environ.get("INVOCATION_ID"))}


@router.get("/api/config")
def config_get():
    return config_view()


@router.post("/api/config")
def config_set(request: Request, body: dict = Body(...)):
    """{"section": "limits", "field": "max_rounds", "value": 10}"""
    _own_page(request)
    section, field = str(body.get("section") or ""), str(body.get("field") or "")
    f = settings_schema.find(section, field)
    if f is None:
        _bad(f"{section}.{field} cannot be changed here")
    try:
        v = settings_schema.check(section, field, body.get("value"))
    except ValueError as e:
        _bad(e)
    if section == "app_aliases":
        _pin_needed("What open_app starts")
    kind = settings_schema.kind_of(section, f)
    with model_config._lock:
        model_config.reload_if_changed()
        if kind == "secret":
            try:
                model_config.set_secret(section, field, v)
            except ValueError as e:
                _bad(e)
        else:
            target = settings_schema.live(section)
            if kind == "map":
                target.clear()
                target.update(v)
            else:
                target[field] = v
            model_config.save()
            model_config.load()                       # the same checks as for a hand edit
    if f["restart"]:
        _restart_needed[0] = True
    return config_view()


@router.post("/api/restart")
def restart(request: Request):
    """Restarts the service. Only when systemd runs Daemon (install-service.sh)."""
    _own_page(request)
    if not os.environ.get("INVOCATION_ID"):
        _bad("Daemon does not run as a service here: restart it by hand")
    unit = "daemon"
    try:
        m = re.search(r"/([^/]+)\.service\s*$", open("/proc/self/cgroup").read().strip())
        unit = m.group(1) if m else unit
    except OSError:
        pass

    def go():
        subprocess.Popen(["systemctl", "--user", "--no-block", "restart", unit], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
    threading.Timer(0.5, go).start()                  # after this answer has left
    return {"ok": True}


# ───────────────────────── MCP servers ─────────────────────────
def _mcp_change(name, conf):
    """Stores one server (None = delete) and connects it."""
    with model_config._lock:
        model_config.reload_if_changed()
        servers = model_config.mcp["servers"]
        if conf is None:
            servers.pop(name, None)
        else:
            servers[name] = conf
        model_config.save()
        model_config.load()
    mcp_client.manager.sync()


@router.get("/api/mcp")
def mcp_get():
    model_config.reload_if_changed()
    return {**mcp_client.manager.status(), "pin": auth.active(), "workspace": bool(model_config.workspace_cfg["enabled"])}


@router.post("/api/mcp")
def mcp_enable(request: Request, body: dict = Body(...)):
    _own_page(request)
    if not isinstance(body.get("enabled"), bool):
        _bad("enabled must be true or false")
    with model_config._lock:
        model_config.mcp["enabled"] = body["enabled"]
        model_config.save()
    mcp_client.manager.sync()
    return mcp_get()


@router.post("/api/mcp/servers")
def mcp_add(request: Request, body: dict = Body(...)):
    """{name, url, token} or {name, command (a whole command line), env: {NAME: value}, in_workspace}. Tokens go to .env."""
    _own_page(request)
    name = str(body.get("name") or "").strip()
    model_config.reload_if_changed()
    if any(n.lower() == name.lower() for n in model_config.mcp["servers"]):
        _bad("there is already a server with this name")
    var = "DAEMON_MCP_" + re.sub(r"[^A-Z0-9]", "_", name.upper())
    conf, secrets = {}, {}
    if str(body.get("url") or "").strip():
        conf["url"] = str(body["url"]).strip()
        if str(body.get("token") or "").strip():
            secrets[var + "_TOKEN"] = re.sub(r"^bearer\s+", "", str(body["token"]).strip(), flags=re.I)
            conf["headers"] = {"Authorization": "Bearer ${" + var + "_TOKEN}"}
    else:
        _pin_needed("A server that is a program")
        import shlex
        try:
            words = shlex.split(str(body.get("command") or ""))
        except ValueError as e:
            _bad(f"the command cannot be read: {e}")
        if not words:
            _bad("write the address or the command")
        conf.update(command=words[0], args=words[1:], in_workspace=body.get("in_workspace") is True, env={})
        for k, v in (body.get("env") or {}).items() if isinstance(body.get("env") or {}, dict) else []:
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", str(k)):
                _bad(f"{k} is not a name for an environment variable")
            secrets[f"{var}_{k}".upper()] = str(v)
            conf["env"][k] = "${" + f"{var}_{k}".upper() + "}"
    try:
        conf = model_config.clean_mcp_server(name, conf)
        for k, v in secrets.items():
            model_config.write_env(k, v)
    except ValueError as e:
        _bad(e)
    _mcp_change(name, conf)
    return mcp_get()


@router.patch("/api/mcp/servers/{name}")
def mcp_edit(request: Request, name: str, body: dict = Body(...)):
    """{enabled, confirm, background, off: [tool names]}"""
    _own_page(request)
    model_config.reload_if_changed()
    conf = model_config.mcp["servers"].get(name)
    if conf is None:
        _bad("server not found", 404)
    conf = dict(conf)
    for k, ok in (("enabled", lambda v: isinstance(v, bool)), ("background", lambda v: isinstance(v, bool)),
                  ("confirm", lambda v: v in ("auto", "always", "never")),
                  ("off", lambda v: isinstance(v, list) and all(isinstance(x, str) for x in v))):
        if k in body:
            if not ok(body[k]):
                _bad(f"bad value for {k}")
            conf[k] = body[k]
    _mcp_change(name, conf)
    return mcp_get()


@router.post("/api/mcp/servers/{name}/connect")
def mcp_connect(request: Request, name: str):
    _own_page(request)
    s = mcp_client.manager.servers.get(name)
    if s is None:
        _bad("server not found", 404)
    s.tries = 0
    s.connect()
    return mcp_get()


@router.post("/api/mcp/servers/{name}/login")
def mcp_login(request: Request, name: str, body: dict = Body(...)):
    """{origin, client_id, client_secret} -> {"url": the sign-in page}. client id and secret only when they are asked for."""
    _own_page(request)
    conf, s = model_config.mcp["servers"].get(name), mcp_client.manager.servers.get(name)
    if conf is None or not conf.get("url"):
        _bad("server not found", 404)
    origin = str(body.get("origin") or "")
    if urlsplit(origin).netloc.lower() not in {(request.headers.get(h) or "").lower() for h in ("host", "x-forwarded-host")}:
        _bad("open the settings at the address where Daemon runs")
    typed = {"id": str(body.get("client_id") or "").strip(), "secret": str(body.get("client_secret") or "").strip()}
    try:
        return {"url": mcp_oauth.begin(name, conf["url"], origin, (s.challenge if s else None) or {}, typed)}
    except mcp_oauth.NeedClient as e:
        return {"need_client": str(e)}
    except (mcp_oauth.OAuthError, ValueError) as e:
        _bad(e)


@router.post("/api/mcp/servers/{name}/logout")
def mcp_logout(request: Request, name: str):
    _own_page(request)
    conf = model_config.mcp["servers"].get(name)
    if conf is None or not conf.get("url"):
        _bad("server not found", 404)
    mcp_oauth.sign_out(name, conf["url"])
    s = mcp_client.manager.servers.get(name)
    if s is not None:
        s.tools, s.fns = [], {}
        s.connect()
    return mcp_get()


@router.get(mcp_oauth.CALLBACK)
def mcp_callback(request: Request):
    """The browser comes back from the sign-in page."""
    import html
    try:
        name = mcp_oauth.finish(dict(request.query_params))
        s = mcp_client.manager.servers.get(name)
        if s is not None:
            s.tries = 0
            s.connect()
        text, status = (f"Signed in to {name}." if s is None or s.state == "ready" else f"Signed in to {name}, but: {s.error}"), 200
    except (mcp_oauth.OAuthError, ValueError) as e:
        text, status = str(e), 400
    page = ('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>Daemon</title><style>:root{color-scheme:dark}body{margin:0;min-height:100dvh;display:flex;flex-direction:column;gap:16px;'
            'align-items:center;justify-content:center;background:#1a1c1f;color:#ebecec;font:15px system-ui,sans-serif;padding:16px;text-align:center}'
            'a{color:#1a1c1f;background:#e4e6e7;border-radius:8px;padding:12px 20px;text-decoration:none}</style></head><body>'
            f'<div>{html.escape(text)}</div><a href="/?settings=mcp">Back to Daemon</a></body></html>')
    return HTMLResponse(page, status_code=status, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                                                           "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"})


@router.delete("/api/mcp/servers/{name}")
def mcp_delete(request: Request, name: str):
    _own_page(request)
    if name not in model_config.mcp["servers"]:
        _bad("server not found", 404)
    if model_config.mcp["servers"][name].get("url"):
        mcp_oauth.sign_out(name, model_config.mcp["servers"][name]["url"])
    _mcp_change(name, None)
    var = "DAEMON_MCP_" + re.sub(r"[^A-Z0-9]", "_", name.upper()) + "_"
    others = tuple("DAEMON_MCP_" + re.sub(r"[^A-Z0-9]", "_", n.upper()) + "_" for n in model_config.mcp["servers"])
    for k in [k for k in list(model_config._env_set) if k.startswith(var) and not k.startswith(others or ("\0",))]:
        model_config.write_env(k, None)
    return mcp_get()


# ───────────────────────── tools Daemon made for itself ─────────────────────────
@router.get("/api/mytools")
def mytools_get():
    return {"tools": mytools.view(), "workspace": bool(model_config.workspace_cfg["enabled"])}


@router.patch("/api/mytools/{name}")
def mytools_edit(request: Request, name: str, body: dict = Body(...)):
    """{"on": bool}, {"approve": when that draft was made} or {"reject": true}"""
    _own_page(request)
    try:
        if "approve" in body:
            mytools.approve(name, body["approve"])
        elif body.get("reject") is True:
            mytools.reject(name)
        elif isinstance(body.get("on"), bool):
            mytools._change(name, lambda t: t.update(on=body["on"]))
        else:
            _bad("on, approve or reject")
    except KeyError:
        _bad("tool not found", 404)
    except ValueError as e:
        _bad(e, 409)
    return mytools_get()


@router.delete("/api/mytools/{name}")
def mytools_delete(request: Request, name: str):
    _own_page(request)
    try:
        mytools._change(name, lambda t: False)
    except KeyError:
        _bad("tool not found", 404)
    return mytools_get()


# ───────────────────────── undo, card ticks, promises ─────────────────────────
@router.get("/api/undo")
def undo_get():
    return {"open": undo.open_ids()}


@router.post("/api/undo/{uid}")
def undo_one(request: Request, uid: str):
    _own_page(request)
    try:
        did, text = undo.take_back(uid)
    except KeyError:
        _bad("this cannot be undone any more", 404)
    return {"done": did, "text": text, "open": undo.open_ids()}


@router.post("/api/cards/{cid}/tick")
def card_tick(request: Request, cid: str, body: dict = Body(...)):
    _own_page(request)
    import conversation
    if not isinstance(body.get("index"), int) or not conversation.tick_card(cid, body["index"], body.get("done") is True):
        _bad("this card is not there any more", 404)
    return {"ok": True}


@router.get("/api/workspace/view")
def workspace_view(since: int = 0):
    """The browser of the workspace, live. Waits up to a few seconds for the next picture."""
    import workspace
    return workspace.view(since)


@router.post("/api/workspace/hold")
def workspace_hold(request: Request, body: dict = Body(...)):
    _own_page(request)
    import workspace
    try:
        workspace.take(body.get("on") is True)
    except ValueError as e:
        _bad(str(e), 409)
    return {"held": workspace.hold["on"]}


@router.post("/api/workspace/hand")
def workspace_hand(request: Request, body: dict = Body(...)):
    """Your mouse and keyboard, while you have the browser. What you type is not logged and not shown to the model."""
    _own_page(request)
    import workspace
    try:
        workspace.hand(body)
    except ValueError as e:
        _bad(str(e), 409)
    except OSError as e:
        _bad(f"the browser did not answer ({type(e).__name__})", 502)
    return {"ok": True}


@router.get("/api/ideas")
def ideas_get():
    """What Daemon noticed by itself (initiative.py)."""
    return initiative.view()


@router.get("/api/ideas/here")
def ideas_here(active: bool = False):
    """An open dashboard: is there something to say now?"""
    return {"idea": initiative.for_page(active)}


@router.post("/api/ideas/look")
def ideas_look(request: Request):
    _own_page(request)
    if initiative.mode() == "off":
        _bad("it is switched off", 409)
    n = len(initiative.look(force=True))
    return {**initiative.view(), "found": n}


@router.post("/api/ideas/{iid}")
def ideas_judge(request: Request, iid: str, body: dict = Body(...)):
    _own_page(request)
    if not isinstance(body.get("good"), bool):
        _bad("good must be true or false")
    try:
        initiative.judge(iid, body["good"])
    except KeyError:
        _bad("not found", 404)
    return initiative.view()


@router.get("/api/promises")
def promises_get():
    return {"on": bool(model_config.care["promises"]), "items": promises.items()}


@router.delete("/api/promises/{pid}")
def promises_delete(request: Request, pid: str):
    _own_page(request)
    try:
        promises.delete(pid)
    except KeyError:
        _bad("not found", 404)
    return promises_get()


# ───────────────────────── triggers ─────────────────────────
def trigger_view():
    c = model_config.triggers
    base = (model_config.notify["base_url"] or "").rstrip("/")
    public = model_config.phone_cfg["public_url"].rstrip("/") if c["public_hooks"] and model_config.phone_cfg["enabled"] else ""
    return {"enabled": c["enabled"], "triggers": triggers.store.items(), "base": base, "public": public}


@router.get("/api/triggers")
def triggers_get():
    model_config.reload_if_changed()
    return trigger_view()


@router.post("/api/triggers")
def triggers_add(request: Request, body: dict = Body(...)):
    _own_page(request)
    try:
        t = triggers.store.add(body)
    except ValueError as e:
        _bad(e)
    if t["kind"] not in ("webhook", "file", "laptop"):
        triggers.store.check(t["id"])                 # the first look: shows at once whether it can be read
    return trigger_view()


@router.put("/api/triggers/{tid}")
def triggers_edit(request: Request, tid: str, body: dict = Body(...)):
    _own_page(request)
    try:
        triggers.store.update(tid, body)
    except ValueError as e:
        _bad(e)
    except KeyError:
        _bad("trigger not found", 404)
    return trigger_view()


@router.delete("/api/triggers/{tid}")
def triggers_delete(request: Request, tid: str):
    _own_page(request)
    try:
        triggers.store.delete(tid)
    except KeyError:
        _bad("trigger not found", 404)
    return trigger_view()


@router.post("/api/triggers/{tid}/{what}")
def triggers_run(request: Request, tid: str, what: str):
    """what = check: look now. what = test: act as if it had happened."""
    _own_page(request)
    try:
        if what == "check":
            got = triggers.store.check(tid)
            return {**trigger_view(), "info": got or "nothing new"}
        if what == "test":
            ok, info = triggers.store.fire(tid, "This is a test: the event did not really happen.")
            return {**trigger_view(), "info": info if ok else "failed: " + info}
    except KeyError:
        _bad("trigger not found", 404)
    _bad("check or test")


@hooks.post("/hook/{tid}/{secret}")
async def hook(request: Request, tid: str, secret: str):
    from starlette.concurrency import run_in_threadpool
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > 1_000_000:
            return PlainTextResponse("too large", status_code=413)
    status, text = await run_in_threadpool(triggers.store.hook, tid, secret, body, request.headers.get("content-type", ""))
    return PlainTextResponse(text, status_code=status)
