"""Tools Daemon makes for itself: "have a tool for that".

The model writes a small Python function (the make_tool tool). It is tried out in the workspace (workspace.py), then you see the
code and the result and say yes or no. Only what you approved becomes a tool, called my_<name>, and it stays exactly that
code: a new version has to be approved again and the old one keeps working until then.

  - it always runs in the container: internet, /work and the files you sent (/uploads, read only), nothing else of the server,
    no keys, not your home network
  - the approved code is kept in mytools.json next to config.yaml, where the container cannot change it
  - Settings > Tools lists them: read the code, switch one off, delete it, approve a draft you did not answer in time
"""
import ast
import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path

MAX_TOOLS, MAX_CODE = 40, 12000
RUN_SECONDS = 60
PREFIX = "my_"
TYPES = {"text": "string", "str": "string", "string": "string", "number": "number", "int": "integer", "integer": "integer",
         "float": "number", "bool": "boolean", "boolean": "boolean"}
_lock = threading.RLock()

# Runs inside the container: reads {"code", "args"} from stdin, calls run(**args), prints what it returns behind a marker.
RUNNER = r'''
import sys, json, traceback
d = json.loads(sys.stdin.read())
sys.stdin = open("/dev/null")
ns = {"__name__": "tool"}
try:
    exec(compile(d["code"], "tool.py", "exec"), ns)
    out = ns["run"](**d["args"])
    if out is not None:
        print(out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, default=str))
except SystemExit:
    pass
except BaseException:
    lines = traceback.format_exc().strip().splitlines()
    print("Error: " + "\n".join([l for l in lines if "tool.py" in l][-2:] + lines[-1:]))
    sys.exit(3)
'''


def path():
    import model_config
    return Path(os.environ.get("DAEMON_MYTOOLS") or model_config.CONFIG_PATH.with_name("mytools.json"))


def _read():
    """[{"id": name, "now": approved version or None, "draft": version or None, "on": bool}]; version = {what, args, code, made, result}"""
    try:
        d = json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [t for t in d if isinstance(t, dict) and t.get("id")] if isinstance(d, list) else []


def _write(items):
    import model_config
    model_config.atomic_write(path(), json.dumps(items, ensure_ascii=False, indent=1))


def get(name):
    with _lock:
        return next((t for t in _read() if t["id"] == name), None)


def _change(name, fn):
    """fn(item) changes one entry; returning False deletes it."""
    with _lock:
        items = _read()
        t = next((t for t in items if t["id"] == name), None)
        if t is None:
            raise KeyError(name)
        if fn(t) is False:
            items.remove(t)
        _write(items)


# ───────────────────────── reading what the model wrote ─────────────────────────
def parse_args(text):
    """ "city: text; days: number = 3 - how many days" -> [{"name", "type", "default", "desc"}]"""
    out = []
    for part in re.split(r"[;\n]+", str(text or "")):
        part = part.strip().lstrip("-• ")
        if not part or part.lower() in ("none", "no", "-"):
            continue
        m = re.fullmatch(r"([a-z_]\w*)\s*(?::\s*(\w+))?\s*(?:=\s*(\"[^\"]*\"|'[^']*'|\S+))?\s*(?:[-–:,(]\s*(.*?)\)?)?", part, re.I)
        if not m or (m[2] or "text").lower() not in TYPES:
            raise ValueError(f'cannot read the argument "{part[:60]}": write name: text (or number, bool) = default - what it is')
        a = {"name": m[1], "type": TYPES[(m[2] or "text").lower()], "desc": (m[4] or "").strip()[:200]}
        if m[3] is not None:
            a["default"] = convert(m[3].strip("\"'"), a["type"])
        if any(x["name"] == a["name"] for x in out):
            raise ValueError(f"two arguments are called {a['name']}")
        out.append(a)
    if len(out) > 8:
        raise ValueError("at most 8 arguments")
    return out


def convert(v, kind):
    if kind == "string":
        return v if isinstance(v, str) else str(v)
    if kind == "boolean":
        return v if isinstance(v, bool) else str(v).strip().lower() in ("true", "yes", "1", "on")
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{v!r} is not a number") from None
    return int(f) if kind == "integer" or f.is_integer() else f


def check_code(code, args):
    if len(code) > MAX_CODE:
        raise ValueError(f"the code is too long (at most {MAX_CODE} characters)")
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        raise ValueError(f"the code has a syntax error in line {e.lineno}: {e.msg}") from None
    fn = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "run"), None)
    if fn is None:
        raise ValueError("the code must define run(...), which returns the result as text")
    have = {a.arg for a in fn.args.args + fn.args.kwonlyargs}
    missing = [a["name"] for a in args if a["name"] not in have]
    if missing and not fn.args.kwarg:
        raise ValueError("run() does not take " + ", ".join(missing))
    needed = [a.arg for a in fn.args.args[: len(fn.args.args) - len(fn.args.defaults)]]
    unknown = [n for n in needed if n not in {a["name"] for a in args}]
    if unknown:
        raise ValueError("run() needs " + ", ".join(unknown) + ", which is not in args")


# ───────────────────────── running ─────────────────────────
def execute(code, args, seconds=RUN_SECONDS):
    """(worked, output), worked = None when the workspace itself does not run. In the container, never on the server itself."""
    import tools
    import workspace
    why = workspace.ensure()
    if why:
        return None, "Error: " + why
    cmd = [workspace._engine(), "exec", "-i", "-w", "/work", workspace._cfg()["container"], "timeout", "-k", "5", str(seconds), "python3", "-c", RUNNER]
    try:
        r = subprocess.run(cmd, input=json.dumps({"code": code, "args": args}), capture_output=True, text=True, errors="replace",
                           timeout=seconds + 30, env=workspace._env())
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"Error: {type(e).__name__}"
    out = (r.stdout or "").strip()
    if r.returncode in (124, 137):
        return False, f"Error: stopped after {seconds} s"
    if r.returncode and not out.startswith("Error"):
        out = "Error: " + ((r.stderr or out).strip().splitlines() or ["it failed"])[-1]
    return r.returncode == 0, tools._clip(out or "(no output)")


def _filled(version, args):
    """The arguments as the function expects them. Unknown ones are left out."""
    out = {}
    for a in version["args"]:
        if a["name"] in args:
            out[a["name"]] = convert(args[a["name"]], a["type"])
        elif "default" in a:
            out[a["name"]] = a["default"]
        else:
            raise ValueError(f"{a['name']} is missing")
    return out


def _function(t):
    v = t["now"]

    def fn(**args):
        try:
            return execute(v["code"], _filled(v, args))[1]
        except ValueError as e:
            return f"Error: {e}"
    fn.__name__ = PREFIX + t["id"]
    fn.__doc__ = v["what"]
    props = {a["name"]: {"type": a["type"], **({"description": a["desc"]} if a["desc"] else {})} for a in v["args"]}
    fn.schema = {"type": "function", "function": {"name": fn.__name__, "description": v["what"], "parameters": {
        "type": "object", "properties": props, "required": [a["name"] for a in v["args"] if "default" not in a]}}}
    return fn


def tool_fns():
    """The approved tools that are switched on."""
    try:
        import model_config
        if not model_config.workspace_cfg.get("enabled"):
            return []
        with _lock:
            return [_function(t) for t in _read() if t.get("now") and t.get("on")]
    except Exception as e:
        print("[mytools]", type(e).__name__, e)
        return []


# ───────────────────────── making one ─────────────────────────
def make_tool(name: str, what: str = "", args: str = "", code: str = "", test: str = "") -> str:
    """
    Make a new tool for yourself, or change one (same name), when the user wants a lasting ability you do not have. It is tested, then the user approves it. code "show" prints an existing one, "delete" removes it

    Args:
      name: Short, like exchange_rate
      what: What it does and when to use it, one sentence
      args: Its arguments, like: city: text; days: number = 3 - how many days
      code: Python that defines run(...) with these arguments and returns text. Runs in your workspace: internet, requests, bs4, pandas; no keys, no access to the user's computer
      test: Arguments for a try as JSON, like {"city": "Izmir"}
    """
    import toolguard
    name = str(name).strip().lower()
    name = name[len(PREFIX):] if name.startswith(PREFIX) else name
    old = get(name)
    if str(code).strip().lower() in ("show", "delete", ""):
        if old is None:
            return "Error: there is no such tool. " + ("Yours: " + ", ".join(PREFIX + t["id"] for t in _read()) if _read() else "You have made none yet") + "."
        if str(code).strip().lower() == "delete":
            _change(name, lambda t: False)
            return f"Deleted {PREFIX}{name}."
        v = old.get("draft") or old["now"]
        return f"{v['what']}\nargs: " + "; ".join(f"{a['name']}: {a['type']}" for a in v["args"]) + f"\n{v['code']}"
    if not re.fullmatch(r"[a-z][a-z0-9_]{2,30}", name):
        return "Error: the name needs 3 to 31 small letters, digits or _"
    if old is None and len(_read()) >= MAX_TOOLS:
        return f"Error: there are already {MAX_TOOLS} tools: delete one first"
    code = re.sub(r"^```\w*\n|\n?```\s*$", "", str(code).strip())
    try:
        what = " ".join(str(what).split())[:300]
        if not what:
            raise ValueError("say what the tool does (what)")
        spec = parse_args(args)
        check_code(code, spec)
        given = json.loads(test) if str(test).strip() else {}
        if not isinstance(given, dict):
            raise ValueError("test must be a JSON object")
        version = {"what": what, "args": spec, "code": code, "made": time.time()}
        filled = _filled(version, given)
    except ValueError as e:
        return f"Error: {e}"
    worked, out = execute(code, filled)
    if worked is None:
        return f"{out}\nThis is not about the code: the workspace does not run. Tell the user, do not change the code or try again now."
    if not worked:
        return f"The try failed, nothing was saved. Fix the code and call make_tool again.\n{out}"
    version["result"] = out[:1500]
    version["tried"] = filled
    with _lock:
        items = _read()
        t = next((t for t in items if t["id"] == name), None)
        if t is None:
            t = {"id": name, "now": None, "on": False}
            items.append(t)
        t["draft"] = version
        _write(items)
    ctx = toolguard.current.get()
    if ctx is not None:
        ctx["new_tool"] = name
    return f"The try worked. Result:\n{out[:1500]}"


def detail(name, version):
    """What you see before you say yes."""
    tried = json.dumps(version.get("tried") or {}, ensure_ascii=False)
    return f"{version['what']}\n\n{version['code']}\n\n# tried with {tried}\n# result: {version.get('result', '')[:600]}"


def _finish(out, cancel):
    """After a try that worked (toolguard.run): asks you whether to keep it."""
    import toolguard
    ctx = toolguard.current.get()
    name = ctx.pop("new_tool", None) if ctx else None
    if not name:
        return out
    t = get(name)
    if ctx.get("tool_ok"):                               # the code was approved before the try
        ok, why = True, ""
    else:
        ok, why = toolguard.ask(ctx, "make_tool", f"keep the new tool {PREFIX}{name}: {t['draft']['what']}", cancel, detail(name, t["draft"]), 300)
    if ok:
        approve(name, t["draft"]["made"])
        return out + f"\n\nThe user approved it. {PREFIX}{name} is a tool now, from the next message on."
    if "you said no" in why:
        reject(name)
        return out + "\n\nThe user does not want to keep it. It was not saved."
    return out + f"\n\nNo answer yet. It waits as a draft in Settings > Tools, where the user can switch {PREFIX}{name} on."


make_tool.after = _finish


def approve(name, made):
    """The draft that was shown becomes the tool (made: which draft that was)."""
    def go(t):
        if not t.get("draft") or t["draft"]["made"] != made:
            raise ValueError("there is a newer draft: look at it again")
        t.update(now=t.pop("draft"), on=True)
    _change(name, go)
    print(f"[mytools] {PREFIX}{name} approved")


def reject(name):
    def go(t):
        t.pop("draft", None)
        return bool(t.get("now"))
    _change(name, go)


def view():
    with _lock:
        return [{"name": PREFIX + t["id"], "id": t["id"], "on": bool(t.get("on") and t.get("now")), **{k: ({x: t[k].get(x) for x in ("what", "args", "code", "made", "result")}
                 if t.get(k) else None) for k in ("now", "draft")}} for t in _read()]


TOOLS = {"make_tool": make_tool}
