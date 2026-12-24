"""The dashboard's side of the apps in the chat (apps.py): their pages, what you did in them, and the calls of MCP apps."""
import time

from fastapi import APIRouter, Body, HTTPException, Request

import apps
import mcp_client
import toolguard
from api_config import _own_page

router = APIRouter()


def _app(aid):
    try:
        return apps.load(aid)
    except KeyError:
        raise HTTPException(status_code=404, detail="this app is not there any more") from None


@router.get("/api/apps")
def listing():
    return {"apps": apps.items()}


@router.get("/api/apps/{aid}")
def one(aid: str):
    a = _app(aid)
    return {k: a.get(k) for k in ("id", "title", "kind", "server", "tool", "html", "data", "state", "meta", "args", "result", "version")}


@router.post("/api/apps/{aid}/state")
def state(request: Request, aid: str, body: dict = Body(...)):
    _own_page(request)
    _app(aid)
    try:
        return {"changed": apps.set_state(aid, body.get("state"))}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None


@router.post("/api/apps/{aid}/error")
def error(request: Request, aid: str, body: dict = Body(...)):
    _own_page(request)
    _app(aid)
    apps.failed(aid, body.get("error", ""))
    return {"ok": True}


@router.delete("/api/apps/{aid}")
def delete(request: Request, aid: str):
    _own_page(request)
    _app(aid)
    apps.delete(aid)
    return {"ok": True}


def _server(a):
    s = mcp_client.manager.servers.get(a.get("server") or "")
    if s is None or s.state != "ready":
        raise HTTPException(status_code=409, detail=f"{a.get('server')} is not connected")
    return s


@router.post("/api/apps/{aid}/call")
def call(request: Request, aid: str, body: dict = Body(...)):
    """The page of an MCP server calls a tool of that same server. A tool that changes something asks you first, like from the model."""
    _own_page(request)
    a = _app(aid)
    s, tool, args = _server(a), str(body.get("name") or ""), body.get("arguments") or {}
    if not isinstance(args, dict):
        raise HTTPException(status_code=400, detail="arguments must be an object")
    t = next((t for t in s.tools if t["name"] == tool), {})
    how, reads = s.conf.get("confirm", "auto"), bool((t.get("annotations") or {}).get("readOnlyHint"))
    tid, t0 = mcp_client.tool_id(s.name, tool), time.monotonic()
    if toolguard.cfg()["confirm"] and (how == "always" or how == "auto" and not reads and body.get("tapped") is not True):
        ok, why = toolguard.ask({"source": "web", "emit": lambda ev: None}, tid, toolguard.summary(tid, args), why=f"the page of {s.name} wants this by itself")
        if not ok:
            toolguard.record(tid, args, "Not run", "refused: " + why, time.monotonic() - t0, "app")
            return {"error": f"not allowed: {why}"}
    try:
        r = s.from_app(tool, args)
    except mcp_client.McpError as e:
        toolguard.record(tid, args, f"Error: {e}", "auto", time.monotonic() - t0, "app")
        return {"error": str(e)[:400]}
    toolguard.record(tid, args, s._text(r), "auto" if reads else "approved", time.monotonic() - t0, "app")
    return {"result": r}


@router.post("/api/apps/{aid}/read")
def read(request: Request, aid: str, body: dict = Body(...)):
    _own_page(request)
    try:
        return {"result": _server(_app(aid)).read(str(body.get("uri") or ""))}
    except mcp_client.McpError as e:
        return {"error": str(e)[:400]}
