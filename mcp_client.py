"""MCP: tools of other programs and services (GitHub, Notion, a database...) for the model.

An MCP server offers tools; Daemon connects to it, and its tools show up next to the built-in ones as <server>__<tool>.
Both generations of the protocol work: 2026-07-28 (no handshake, every request stands alone) and the older ones that start
with `initialize` (2024-11-05 to 2025-11-25). Two kinds of servers:

config.yaml (or Settings > MCP):
  mcp:
    enabled: true
    servers:
      github:                                   # on the web: Streamable HTTP
        url: https://api.githubcopilot.com/mcp/
        headers: {Authorization: 'Bearer ${DAEMON_MCP_GITHUB_TOKEN}'}      # the token itself is in .env
      notes:                                    # a program Daemon starts itself and talks to over stdin/stdout
        command: npx
        args: [-y, some-mcp-server]
        env: {API_KEY: '${NOTES_KEY}'}
        in_workspace: true                      # run it in Daemon's container (workspace.py) instead of on the server
        confirm: auto                           # auto: ask before tools the server does not call read-only | always | never
        off: [delete_page]                      # tools the model does not get
        background: false                       # true: background jobs may use the tools that need no approval

What a server returns is given to the model as data. A server you add can still do whatever its access allows: only add ones
you trust, give their tokens as few rights as possible. Servers that want you to sign in in the browser: mcp_oauth.py.
Not supported: the old HTTP+SSE transport of 2024.
"""
import base64
import collections
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time

import mcp_oauth
import model_config
import tools

MODERN = "2026-07-28"
LEGACY = "2025-11-25"
LEGACY_KNOWN = {"2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"}
MODERN_ERRORS = {-32020, -32021, -32022}         # only a server of the new generation answers with these
CLIENT = {"name": "daemon", "version": "1.0"}
CAN = {"extensions": {"io.modelcontextprotocol/ui": {"mimeTypes": ["text/html;profile=mcp-app"]}}}      # MCP Apps: pages in the chat
MAX_TOOLS = 80                                   # offered to the model, all servers together
START_TIMEOUT = 120                              # npx / uvx may download the server first
PROBE_TIMEOUT = 15
REFRESH = 1800                                   # tool lists are read again this often
RETRY = (30, 60, 120, 300, 900)
MAX_REPLY = 8_000_000


class McpError(Exception):
    def __init__(self, message, code=None, data=None, status=None):
        super().__init__(message)
        self.code, self.data, self.status = code, data, status
        self.challenge = None                # WWW-Authenticate of a refused request: you can sign in


def cfg():
    return model_config.mcp


def _timeout():
    return max(10, int(model_config.limits["tool_timeout"]) - 5)


def _meta(version):
    return {"io.modelcontextprotocol/protocolVersion": version, "io.modelcontextprotocol/clientInfo": CLIENT,
            "io.modelcontextprotocol/clientCapabilities": CAN}


def _pick(supported):
    """A version of the new generation we speak, from a server's list."""
    if MODERN in (supported or []):
        return MODERN
    raise McpError("the server speaks none of the protocol versions Daemon knows: " + ", ".join(map(str, supported or []))[:200])


# ───────────────────────── a web server ─────────────────────────
def _header_value(v):
    s = "true" if v is True else "false" if v is False else str(v)
    plain = all(0x20 <= ord(c) <= 0x7E for c in s) and s == s.strip() and not (s.startswith("=?base64?") and s.endswith("?="))
    return s if plain else "=?base64?" + base64.b64encode(s.encode()).decode() + "?="


def param_headers(schema):
    """[(header name, path of properties)] for x-mcp-header in a tool's schema. ValueError when it breaks the rules."""
    out, seen = [], set()

    def walk(node, path, ok):
        if isinstance(node, list):
            for x in node:
                walk(x, path, False)
        if not isinstance(node, dict):
            return
        if "x-mcp-header" in node:
            h = node["x-mcp-header"]
            if not ok or not path or not isinstance(h, str) or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", h) \
                    or h.lower() in seen or node.get("type") not in ("string", "integer", "boolean"):
                raise ValueError(f"bad x-mcp-header {h!r}")
            seen.add(h.lower())
            out.append((h, path))
        for k, v in node.items():
            if k == "properties" and isinstance(v, dict):
                for name, sub in v.items():
                    walk(sub, path + (name,), ok)
            elif k not in ("default", "enum", "const", "examples"):
                walk(v, path, False)

    walk(schema, (), True)
    return out


class Http:
    def __init__(self, conf, name=""):
        self.name = name
        self.url = conf["url"]
        self.headers = {str(k): str(v) for k, v in (conf.get("headers") or {}).items()}
        self.era = self.version = None
        self.session = ""
        self.n = 0
        self.lock = threading.Lock()

    def close(self):
        if self.session:
            try:
                import requests
                requests.delete(self.url, headers={**self.headers, **self._sign_in(), "Mcp-Session-Id": self.session, "MCP-Protocol-Version": self.version}, timeout=5)
            except Exception:
                pass
            self.session = ""

    def _sign_in(self, refused=""):
        """The Authorization header of a server you signed in to. A token in the settings goes first."""
        if any(k.lower() == "authorization" for k in self.headers):
            return {}
        try:
            t = mcp_oauth.token(self.name, self.url, renew=refused)
        except mcp_oauth.OAuthError as e:
            raise McpError(f"could not renew the sign-in: {e}") from None
        return {"Authorization": "Bearer " + t} if t else {}

    def _post(self, msg, timeout, extra=None):
        access = self._sign_in()
        try:
            return self._post_once(msg, timeout, {**(extra or {}), **access})
        except McpError as e:
            if e.status != 401 or not access:
                raise
        again = self._sign_in(access["Authorization"][7:])          # refused although it looked valid: renew it once
        return self._post_once(msg, timeout, {**(extra or {}), **again})

    def _post_once(self, msg, timeout, extra=None):
        """Sends one message. Returns the JSON-RPC answer (None for a notification)."""
        import requests
        h = {**self.headers, "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
             "User-Agent": "daemon/1.0", **(extra or {})}
        end = time.monotonic() + timeout
        try:
            r = requests.post(self.url, data=json.dumps(msg).encode(), headers=h, timeout=(10, timeout), stream=True, allow_redirects=False)
        except requests.RequestException as e:
            raise McpError(f"cannot reach the server ({type(e).__name__})") from None
        with r:
            if r.is_redirect:                         # never follow: the token would go to another address
                raise McpError(f"the address moved to {r.headers.get('location', '?')[:200]}: put that into the settings", status=r.status_code)
            if r.headers.get("mcp-session-id"):
                self.session = r.headers["mcp-session-id"]
            ctype = r.headers.get("content-type", "").lower()
            if r.ok and "text/event-stream" in ctype:
                return self._events(r, msg.get("id"), end)
            body = b""
            try:
                for chunk in r.iter_content(65536):
                    body += chunk
                    if len(body) > MAX_REPLY:
                        raise McpError("the answer is too large")
                    if time.monotonic() > end:
                        raise McpError(f"no answer within {timeout} s")
            except requests.RequestException as e:
                raise McpError(f"the connection broke ({type(e).__name__})") from None
        try:
            d = json.loads(body) if body.strip() else None
        except ValueError:
            d = None
        d = d[0] if isinstance(d, list) and d else d
        if isinstance(d, dict) and ("result" in d or isinstance(d.get("error"), dict)):
            d["_status"] = r.status_code
            return d
        if r.ok and "id" not in msg:
            return None
        if r.status_code in (401, 403):
            ch = mcp_oauth.parse_challenge(r.headers.get("www-authenticate", ""))
            own = any(k.lower() == "authorization" for k in self.headers)
            more = r.status_code == 403 and ch.get("error") == "insufficient_scope"
            e = McpError("the token is wrong or lacks rights" if own else "it wants more rights than you gave it: sign in again" if more
                         else "the server refuses this" if r.status_code == 403 else "you have to sign in", status=r.status_code)
            if not own and (r.status_code == 401 or more):
                e.challenge = ch
            raise e
        raise McpError(f"HTTP {r.status_code}" + (f": {body[:200].decode('utf-8', 'replace')}" if body.strip() and b"<html" not in body[:300].lower() else ""),
                       status=r.status_code)

    def _events(self, r, rid, end):
        import requests
        data, size = [], 0
        try:
            for line in r.iter_lines(chunk_size=1024):
                size += len(line)
                if size > MAX_REPLY:
                    raise McpError("the answer is too large")
                if time.monotonic() > end:
                    raise McpError("no answer in time")
                if line.startswith(b"data:"):
                    data.append(line[5:].lstrip(b" "))
                elif not line and data:
                    try:
                        m = json.loads(b"\n".join(data))
                    except ValueError:
                        m = None
                    data = []
                    for x in m if isinstance(m, list) else [m]:
                        if isinstance(x, dict) and x.get("id") == rid and ("result" in x or "error" in x):
                            return x
        except requests.RequestException as e:
            raise McpError(f"the connection broke ({type(e).__name__})") from None
        raise McpError("the server ended the stream without an answer")

    def _request(self, method, params, timeout, era, version, schema=None):
        with self.lock:
            self.n += 1
            rid = self.n
        params = dict(params or {})
        h = {}
        if era == "modern":
            params["_meta"] = _meta(version)
            h = {"MCP-Protocol-Version": version, "Mcp-Method": method}
            if method == "tools/call":
                h["Mcp-Name"] = _header_value(params["name"])
                for name, path in param_headers(schema or {}):
                    v = params.get("arguments") or {}
                    for p in path:
                        v = v.get(p) if isinstance(v, dict) else None
                    if v is not None:
                        h["Mcp-Param-" + name] = _header_value(v)
        elif method != "initialize":
            h = {"MCP-Protocol-Version": version, **({"Mcp-Session-Id": self.session} if self.session else {})}
        return self._post({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}, timeout, h)

    def connect(self):
        self.session, self.era = "", None
        try:
            d = self._request("server/discover", {}, 30, "modern", MODERN)
            err = d.get("error")
            if not err:
                self.era, self.version = "modern", _pick(d["result"].get("supportedVersions") or [MODERN])
                return
            if err.get("code") in MODERN_ERRORS:
                self.era, self.version = "modern", _pick((err.get("data") or {}).get("supported"))
                return
        except McpError as e:
            if e.status in (401, 403) or e.status is None:
                raise
        self._initialize()

    def _initialize(self):
        self.session = ""
        d = self._request("initialize", {"protocolVersion": LEGACY, "capabilities": CAN, "clientInfo": CLIENT}, 30, "legacy", LEGACY)
        if d.get("error"):
            raise McpError(str(d["error"].get("message"))[:300], d["error"].get("code"))
        v = d["result"].get("protocolVersion")
        if v not in LEGACY_KNOWN:
            raise McpError(f"the server wants protocol version {v}, which Daemon does not know")
        self.era, self.version = "legacy", v
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, 15,
                   {"MCP-Protocol-Version": v, **({"Mcp-Session-Id": self.session} if self.session else {})})

    def request(self, method, params=None, timeout=60, schema=None):
        for again in (True, False):
            try:
                d = self._request(method, params, timeout, self.era, self.version, schema)
            except McpError as e:
                if again and self.era == "legacy" and self.session and e.status in (400, 404):       # the session is over (404; some servers say 400)
                    self._initialize()
                    continue
                raise
            if d.get("_status") in (400, 404) and again and self.era == "legacy" and self.session:
                self._initialize()
                continue
            return d


# ───────────────────────── a program ─────────────────────────
class Stdio:
    def __init__(self, conf):
        self.conf = conf
        self.p = None
        self.era = self.version = None
        self.n = 0
        self.lock = threading.Lock()
        self.wait = {}                       # id -> [Event, answer]
        self.err = collections.deque(maxlen=15)

    def _command(self):
        """(argv, environment). The program does not get Daemon's own keys, only what `env` lists."""
        c = self.conf
        env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "LC_ALL", "USER", "LOGNAME", "TZ", "XDG_RUNTIME_DIR", "TMPDIR") if k in os.environ}
        extra = {str(k): str(v) for k, v in (c.get("env") or {}).items()}
        argv = [c["command"], *map(str, c.get("args") or [])]
        if c.get("in_workspace"):
            import workspace
            why = workspace.ensure()
            if why:
                raise McpError(why)
            names = [x for k in extra for x in ("-e", k)]            # only the names: the values must not show up in `ps`
            return [workspace._engine(), "exec", "-i", *names, model_config.workspace_cfg["container"], *argv], {**env, **extra}
        exe = shutil.which(argv[0], path=extra.get("PATH") or env.get("PATH"))
        if not exe:
            raise McpError(f"{argv[0]} is not installed on the server")
        return [exe, *argv[1:]], {**env, **extra}

    def _send(self, msg):
        try:
            with self.lock:
                self.p.stdin.write(json.dumps(msg).encode() + b"\n")
                self.p.stdin.flush()
        except (OSError, ValueError, AttributeError):
            raise McpError("the program is not running" + self._why()) from None

    def _why(self):
        return (": " + " | ".join(list(self.err)[-3:])[:300]) if self.err else ""

    def _read(self, p):
        for line in p.stdout:
            try:
                m = json.loads(line)
            except ValueError:
                continue                                  # a log line where it does not belong
            for x in m if isinstance(m, list) else [m]:
                if not isinstance(x, dict):
                    continue
                if "method" in x and "id" in x:           # older servers may ask the client something
                    ans = {"result": {}} if x["method"] == "ping" else {"error": {"code": -32601, "message": "not supported"}}
                    try:
                        self._send({"jsonrpc": "2.0", "id": x["id"], **ans})
                    except McpError:
                        pass
                elif x.get("id") in self.wait:
                    box = self.wait[x["id"]]
                    box[1] = x
                    box[0].set()
        for box in list(self.wait.values()):
            box[0].set()

    def _read_err(self, p):
        for line in p.stderr:
            t = line.decode("utf-8", "replace").strip()
            if t:
                self.err.append(t[:300])

    def alive(self):
        return self.p is not None and self.p.poll() is None

    def _ask(self, method, params):
        with self.lock:
            self.n += 1
            rid = self.n
        self.wait[rid] = [threading.Event(), None]
        self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        return rid

    def _answer(self, rid, timeout):
        box = self.wait[rid]
        box[0].wait(timeout)
        if box[1] is None and not self.alive():
            time.sleep(0.2)                               # its last words on stderr
            self.wait.pop(rid, None)
            raise McpError("the program ended" + self._why())
        return box[1]

    def connect(self):
        self.close()
        argv, env = self._command()
        self.err.clear()
        self.wait.clear()
        try:
            self.p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, start_new_session=True)
        except OSError as e:
            raise McpError(f"could not start it: {e}") from None
        threading.Thread(target=self._read, args=(self.p,), daemon=True).start()
        threading.Thread(target=self._read_err, args=(self.p,), daemon=True).start()
        probe = self._ask("server/discover", {"_meta": _meta(MODERN)})
        d = self._answer(probe, PROBE_TIMEOUT)
        init = None
        if d is None or not self._modern(d):              # an older server, or one that is still being downloaded
            init = self._ask("initialize", {"protocolVersion": LEGACY, "capabilities": CAN, "clientInfo": CLIENT})
            end = time.monotonic() + START_TIMEOUT
            late = d is None
            while True:
                if late and self.wait[probe][1] is not None:
                    late = False
                    if self._modern(self.wait[probe][1]):
                        break
                a = self._answer(init, 0.25)
                if a is not None and not (late and a.get("error")):
                    if a.get("error"):
                        raise McpError(str(a["error"].get("message"))[:300], a["error"].get("code"))
                    v = a["result"].get("protocolVersion")
                    if v not in LEGACY_KNOWN:
                        raise McpError(f"the server wants protocol version {v}, which Daemon does not know")
                    self.era, self.version = "legacy", v
                    self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
                    break
                if time.monotonic() > end:
                    raise McpError(f"no answer within {START_TIMEOUT} s" + self._why())
        self.wait.pop(probe, None)
        if init:
            self.wait.pop(init, None)

    def _modern(self, d):
        err = d.get("error")
        if not err:
            self.era, self.version = "modern", _pick((d.get("result") or {}).get("supportedVersions") or [MODERN])
            return True
        if err.get("code") in MODERN_ERRORS:
            self.era, self.version = "modern", _pick((err.get("data") or {}).get("supported"))
            return True
        return False

    def request(self, method, params=None, timeout=60, schema=None):
        if not self.alive():
            raise McpError("the program is not running" + self._why())
        params = dict(params or {})
        if self.era == "modern":
            params["_meta"] = _meta(self.version)
        rid = self._ask(method, params)
        d = self._answer(rid, timeout)
        self.wait.pop(rid, None)
        if d is None:
            try:
                self._send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": rid, "reason": "timeout"}})
            except McpError:
                pass
            raise McpError(f"no answer within {timeout} s")
        return d

    def close(self):
        p, self.p = self.p, None
        if p is None:
            return
        try:
            p.stdin.close()
        except OSError:
            pass
        for stop in (None, p.terminate, p.kill):
            if stop:
                stop()
            try:
                p.wait(2)
                return
            except subprocess.TimeoutExpired:
                continue


# ───────────────────────── one server and its tools ─────────────────────────
def _clean_schema(s):
    """What model APIs accept, and not too long."""
    if isinstance(s, list):
        return [_clean_schema(x) for x in s]
    if not isinstance(s, dict):
        return s
    out = {}
    for k, v in s.items():
        if k in ("$schema", "$id", "x-mcp-header", "title", "examples") and not isinstance(v, dict):
            continue
        if k == "properties" and isinstance(v, dict):
            out[k] = {n: _clean_schema(x) for n, x in v.items()}
        elif k == "description" and isinstance(v, str):
            out[k] = v if len(v) <= 240 else v[:239] + "…"
        else:
            out[k] = _clean_schema(v)
    return out


ORIGIN = re.compile(r"^(?:https|wss)://(?:\*\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)+(?::\d{1,5})?$", re.I)


def _origins(x):
    """Addresses a page may load from: only plain https origins, nothing that could break out of the rule."""
    return [o.rstrip("/") for o in x if isinstance(o, str) and ORIGIN.match(o.rstrip("/"))][:20] if isinstance(x, list) else []


def _ui(t):
    """MCP Apps: {"resourceUri", "visibility"} of a tool, or {}."""
    m = t.get("_meta") if isinstance(t.get("_meta"), dict) else {}
    ui = dict(m["ui"]) if isinstance(m.get("ui"), dict) else {}
    if not ui.get("resourceUri") and isinstance(m.get("ui/resourceUri"), str):
        ui["resourceUri"] = m["ui/resourceUri"]
    return ui


def tool_id(server, tool):
    n = re.sub(r"[^A-Za-z0-9_-]", "_", f"{server}__{tool}")
    return n if len(n) <= 64 else n[:55] + "_" + hashlib.sha1(n.encode()).hexdigest()[:8]


class Server:
    def __init__(self, name, conf):
        self.name, self.conf = name, conf
        self.link = Http(conf, name) if conf.get("url") else Stdio(conf)
        self.tools = []                    # as the server lists them
        self.pages = {}                    # ui:// address -> (html, what it may load)
        self.fns = {}                      # id -> function for the model
        self.state, self.error = "starting", ""
        self.lock = threading.Lock()       # connecting
        self.challenge = None              # not None: the server wants a sign-in (or a new one with more rights)
        self.tries, self.next_try, self.listed = 0, 0.0, 0.0

    def connect(self):
        with self.lock:
            try:
                self.link.connect()
                self._list()
                self.state, self.error, self.tries, self.challenge = "ready", "", 0, None
                print(f"[mcp] {self.name}: {len(self.tools)} tool(s), protocol {self.link.version}")
            except Exception as e:
                why = str(e) if isinstance(e, McpError) else f"{type(e).__name__}: {e}"
                if self.error != why:
                    print(f"[mcp] {self.name}: {why}")
                self.state, self.error, self.challenge = "error", why[:400], getattr(e, "challenge", None)
                self.next_try = time.time() + RETRY[min(self.tries, len(RETRY) - 1)]
                self.tries += 1
                if isinstance(self.link, Stdio):
                    self.link.close()
        return self.state == "ready"

    def _result(self, d):
        err = d.get("error")
        if err:
            raise McpError(str(err.get("message") or "error")[:500], err.get("code"), err.get("data"))
        return d.get("result") or {}

    def _list(self):
        found, cursor = [], None
        for _ in range(20):
            r = self._result(self.link.request("tools/list", {"cursor": cursor} if cursor else {}, 30))
            found += [t for t in r.get("tools") or [] if isinstance(t, dict) and isinstance(t.get("name"), str)]
            cursor = r.get("nextCursor")
            if not cursor:
                break
        good, fns = [], {}
        for t in found:
            if "model" not in _ui(t).get("visibility", ["model"]):         # only for the server's own app (MCP Apps)
                good.append(t)
                continue
            schema = t.get("inputSchema") if isinstance(t.get("inputSchema"), dict) else {"type": "object"}
            try:
                if isinstance(self.link, Http):
                    param_headers(schema)
            except ValueError as e:
                print(f"[mcp] {self.name}: left out the tool {t['name']}: {e}")
                continue
            tid = tool_id(self.name, t["name"])
            if tid not in fns:
                good.append(t)
                fns[tid] = self._function(tid, t, schema)
        self.tools, self.fns, self.listed = good, fns, time.time()
        self.pages.clear()

    def _function(self, tid, t, schema):
        def fn(**args):
            return self.call(t["name"], args, schema)
        desc = " ".join(str(t.get("description") or t.get("title") or t["name"]).split())
        fn.__name__ = tid
        fn.__doc__ = desc
        fn.server, fn.tool = self.name, t["name"]
        fn.read_only = bool((t.get("annotations") or {}).get("readOnlyHint"))
        params = _clean_schema(schema)
        if params.get("type") != "object":
            params["type"] = "object"
        params.setdefault("properties", {})
        fn.schema = {"type": "function", "function": {
            "name": tid, "description": f"[{self.name}] " + (desc if len(desc) <= 400 else desc[:399] + "…"), "parameters": params}}
        return fn

    def call(self, tool, args, schema):
        if self.state != "ready" or (isinstance(self.link, Stdio) and not self.link.alive()):
            if not self.connect():
                raise McpError(f"{self.name} is not available: {self.error}")
        try:
            r = self._result(self.link.request("tools/call", {"name": tool, "arguments": args}, _timeout(), schema))
        except McpError as e:
            if e.challenge is not None:
                self.challenge = e.challenge
                if e.status == 401:
                    self.state, self.error, self.next_try = "error", str(e), time.time() + RETRY[-1]
                raise McpError(f"{self.name}: {e}. The user can do that on the dashboard: Settings, MCP, Sign in") from None
            raise
        if r.get("resultType") == "input_required":
            asks = [str((q.get("params") or {}).get("message") or q.get("method")) for q in (r.get("inputRequests") or {}).values() if isinstance(q, dict)]
            return f"Error: {self.name} needs an answer from the user that Daemon cannot pass on: " + "; ".join(asks)[:600]
        shown = self._app(tool, args, r) if not r.get("isError") else ""
        return ("Error: " if r.get("isError") else "") + self._text(r) + shown

    def _app(self, tool, args, r):
        """MCP Apps: this tool has a page for its result. It goes into the chat (conversation.show_mcp_app)."""
        t = next((t for t in self.tools if t["name"] == tool), None)
        uri, show = str(_ui(t or {}).get("resourceUri") or ""), tools._hook("show_mcp_app")
        if not uri.startswith("ui://") or not show:
            return ""
        try:
            page, meta = self.page(uri)
            ok = show(self.name, tool, uri, page, meta, args, {k: r[k] for k in ("content", "structuredContent", "_meta", "isError") if k in r})
            return "\n(Shown to the user as an interactive page. Do not repeat what they can see there.)" if ok else ""
        except Exception as e:
            print(f"[mcp] {self.name}: the page {uri} could not be shown: {e}")
            return ""

    def page(self, uri):
        """-> (html, {"csp", "permissions"}) of a ui:// resource."""
        if uri not in self.pages:
            r = self._result(self.link.request("resources/read", {"uri": uri}, 30))
            c = next((c for c in r.get("contents") or [] if isinstance(c, dict)), {})
            if not str(c.get("mimeType", "")).startswith("text/html"):
                raise McpError(f"a page of type {c.get('mimeType')!r} is not supported")
            page = c.get("text") if isinstance(c.get("text"), str) else base64.b64decode(c.get("blob") or "").decode("utf-8", "replace")
            ui = ((c.get("_meta") or {}).get("ui")) or {}
            csp = ui.get("csp") if isinstance(ui.get("csp"), dict) else {}
            self.pages[uri] = (page, {"csp": {k: _origins(csp.get(k)) for k in ("connectDomains", "resourceDomains")}})
        return self.pages[uri]

    def from_app(self, tool, args):
        """The server's own page calls one of its tools. -> the result as the server sent it."""
        t = next((t for t in self.tools if t["name"] == tool), None)
        if t is None or "app" not in _ui(t).get("visibility", ["app"]):
            raise McpError(f"the app may not use {tool}")
        if tool in set(self.conf.get("off") or []):
            raise McpError(f"{tool} is switched off in Daemon's settings")
        return self._result(self.link.request("tools/call", {"name": tool, "arguments": args}, _timeout(), t.get("inputSchema") or {}))

    def read(self, uri):
        return self._result(self.link.request("resources/read", {"uri": uri}, 30))

    def _text(self, r):
        parts = []
        for c in r.get("content") or []:
            kind = c.get("type") if isinstance(c, dict) else None
            if kind == "text":
                parts.append(str(c.get("text") or ""))
            elif kind == "image":
                box, see = tools.shots.get(), tools._hook("vision")
                if box is not None and see and see() and len(str(c.get("data"))) < 8_000_000:
                    box.append(str(c["data"]))
                    parts.append("(a picture, shown in the next message)")
                else:
                    parts.append("(a picture that cannot be shown)")
            elif kind == "resource_link":
                parts.append(f"{c.get('name') or 'link'}: {c.get('uri')}")
            elif kind == "resource":
                res = c.get("resource") or {}
                parts.append(str(res.get("text") or f"(file {res.get('uri')})"))
            elif kind:
                parts.append(f"({kind})")
        if not any(p.strip() for p in parts) and r.get("structuredContent") is not None:
            parts = [json.dumps(r["structuredContent"], ensure_ascii=False)]
        return "\n".join(p for p in parts if p) or "(no output)"

    def close(self):
        self.state = "off"
        self.link.close()


# ───────────────────────── all servers ─────────────────────────
class Manager:
    def __init__(self):
        self.servers = {}
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if self._thread:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="mcp")
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._thread = None
        with self._lock:
            gone, self.servers = list(self.servers.values()), {}
        for s in gone:
            s.close()

    def sync(self):
        """Servers as the settings say. Changed or removed ones are closed; the new ones connect in the background."""
        c = cfg()
        want = {n: s for n, s in c["servers"].items() if c["enabled"] and s.get("enabled", True)}
        link = lambda s: {k: v for k, v in s.items() if k in ("url", "headers", "command", "args", "env", "in_workspace")}
        old = []
        with self._lock:
            for n in list(self.servers):
                if n not in want or link(self.servers[n].conf) != link(want[n]):
                    old.append(self.servers.pop(n))
                else:
                    self.servers[n].conf = want[n]
            new = [Server(n, dict(s)) for n, s in want.items() if n not in self.servers]
            for s in new:
                self.servers[s.name] = s
        for s in old:
            threading.Thread(target=s.close, daemon=True).start()
        for s in new:
            threading.Thread(target=s.connect, daemon=True, name=f"mcp-{s.name}").start()

    def _loop(self):
        while not self._stop.is_set():
            try:
                self.sync()
                with self._lock:
                    servers = list(self.servers.values())
                now = time.time()
                for s in servers:
                    if s.state == "error" and now >= s.next_try:
                        s.connect()
                    elif s.state == "ready" and isinstance(s.link, Stdio) and not s.link.alive():
                        s.state, s.error, s.next_try = "error", "the program ended", now
                    elif s.state == "ready" and now - s.listed > REFRESH:
                        s.connect() if isinstance(s.link, Http) else s._list()
            except Exception as e:
                print("[mcp]", type(e).__name__, e)
            self._stop.wait(5)

    def functions(self, background=False):
        """The tools the model gets now. background: only from servers allowed for jobs, without those that ask you first."""
        out = []
        with self._lock:
            servers = [self.servers[n] for n in sorted(self.servers)]
        for s in servers:
            if background and not s.conf.get("background"):
                continue
            off = set(s.conf.get("off") or [])
            out += [f for f in s.fns.values() if f.tool not in off and not (background and needs_approval(f.__name__))]
        if len(out) > MAX_TOOLS:
            print(f"[mcp] {len(out)} tools are too many for one request, only the first {MAX_TOOLS} are used: switch some off")
        return out[:MAX_TOOLS]

    def find(self, tid):
        with self._lock:
            for s in self.servers.values():
                if tid in s.fns:
                    return s, s.fns[tid]
        return None, None

    def status(self):
        c, out = cfg(), []
        with self._lock:
            live = dict(self.servers)
        for n, conf in c["servers"].items():
            s = live.get(n)
            off = set(conf.get("off") or [])
            out.append({"name": n, "enabled": bool(conf.get("enabled", True)), "kind": "web" if conf.get("url") else "program",
                        "target": conf.get("url") or " ".join([conf.get("command", ""), *map(str, conf.get("args") or [])]),
                        "in_workspace": bool(conf.get("in_workspace")), "confirm": conf.get("confirm", "auto"), "background": bool(conf.get("background")),
                        "login": bool(s and s.challenge is not None), "signed_in": bool(conf.get("url")) and mcp_oauth.signed_in(n, conf["url"]),
                        "state": s.state if s else "off", "error": s.error if s else "", "protocol": (s.link.version or "") if s else "",
                        "tools": [{"name": t["name"], "on": t["name"] not in off, "read_only": bool((t.get("annotations") or {}).get("readOnlyHint")),
                                   "desc": " ".join(str(t.get("description") or t.get("title") or "").split())[:200]} for t in s.tools] if s else []})
        return {"enabled": c["enabled"], "servers": out}


manager = Manager()


def tool_fns(background=False):
    try:
        return manager.functions(background)
    except Exception as e:
        print("[mcp]", type(e).__name__, e)
        return []


def changes(name):
    """Whether an MCP tool may change something (it does not say that it only reads)."""
    _s, fn = manager.find(name)
    return fn is None or not fn.read_only


def needs_approval(name):
    """None: not an MCP tool. Else whether you are asked before it runs (while security.confirm is on)."""
    s, fn = manager.find(name)
    if fn is None:
        return None
    how = s.conf.get("confirm", "auto")
    return how == "always" or (how == "auto" and not fn.read_only)
