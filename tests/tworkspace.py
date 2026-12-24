import os, sys, json, stat, threading, base64, py_compile
sys.path[:0] = ["stubs", "."]
os.environ.update(DAEMON_CONFIG="cfg33.yaml", DAEMON_ENV=os.path.abspath(".env33"), DAEMON_CHATS="chats33", DAEMON_MEMORY="mem33.json",
                  DAEMON_REMINDERS="rem33.json", DAEMON_FILES=os.path.abspath("files33"))
for f in ("cfg33.yaml", ".env33", "mem33.json", "rem33.json", "podman.log", "podman.state"):
    if os.path.exists(f): os.remove(f)
def ok(c, m=""):
    if not c: print("FAIL", m); sys.exit(1)
from http.server import BaseHTTPRequestHandler, HTTPServer

# ---- a fake podman: logs its arguments, keeps a "running" flag, runs exec commands right here ----
FAKE = os.path.abspath("fakepodman")
open(FAKE, "w").write(r'''#!/usr/bin/env python3
import sys, os, json, subprocess
a = sys.argv[1:]
open("podman.log", "a").write(json.dumps({"args": a, "token": os.environ.get("DAEMON_WS_TOKEN", "")}) + "\n")
if a[:2] == ["container", "inspect"]:
    if "Pid" in str(a): print("0 now"); sys.exit(0)
    if not os.path.exists("podman.state"): sys.exit(125)
    print(open("podman.state").read().strip()); sys.exit(0)
if a[0] == "run":
    if os.environ.get("FAKE_NOCGROUP") and "--memory" in a:
        print("Error: crun: the requested cgroup controller `memory` is not available", file=sys.stderr); sys.exit(126)
    open("podman.state", "w").write("true"); print("c0ffee"); sys.exit(0)
if a[0] == "start":
    open("podman.state", "w").write("true"); sys.exit(0)
if a[0] == "restart":
    if os.path.exists("podman.fix"): os.remove("podman.fix")
    sys.exit(0)
if a[0] == "logs": print("browserd crashed"); sys.exit(0)
if a[:3] == ["exec", "daemon-ws", "true"]: sys.exit(0)
if a[0] == "rm":
    if os.path.exists("podman.state"): os.remove("podman.state")
    sys.exit(0)
if a[0] == "exec":
    rest = a[a.index("-w") + 3:]                 # exec -w /work NAME <command...>
    sys.exit(subprocess.run(rest).returncode)
sys.exit(0)
''')
os.chmod(FAKE, os.stat(FAKE).st_mode | stat.S_IEXEC)

# ---- a fake browser service ----
SEEN = []
class H(BaseHTTPRequestHandler):
    def _send(self, code, d):
        b = json.dumps(d).encode(); self.send_response(code); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        self._send(200, {"ok": True})
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        SEEN.append((self.path, self.headers.get("Authorization"), body))
        if self.headers.get("Authorization") != "Bearer " + TOKEN[0]:
            return self._send(401, {"error": "bad token"})
        act = self.path.strip("/")
        if act == "click" and body.get("ref") == 99:
            return self._send(200, {"error": "no element [99] on the page any more", "url": "https://example.com/"})
        d = {"url": "https://example.com/", "title": "Example Domain", "text": "Example Domain\nThis domain is for use in examples.",
             "more_text": 0, "elements": ["[1] a More information... -> https://iana.org/domains/example"], "tabs": 1}
        if act == "screenshot":
            d["screenshot"] = base64.b64encode(b"\xff\xd8\xff\xe0fakejpeg").decode()
        if act == "click":
            d["downloads"] = ["downloads/report.pdf"]
        self._send(200, d)
    def log_message(self, *a): pass
srv = HTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
TOKEN = ["x" * 40]

import model_config as mc, tools, workspace as ws, llm

# ---- config: off by default, the token from .env, saved back without it ----
ok(not mc.workspace_cfg["enabled"] and mc.workspace_cfg["memory"] == "2g", mc.workspace_cfg)
ok("ws_run" in tools.available_functions and "browser" in tools.available_functions, "tools registered")
ok(ws.ws_run("echo hi").startswith("Error: the workspace is off"), "off")
open(".env33", "w").write(f"DAEMON_WORKSPACE_TOKEN={TOKEN[0]}\n"); os.chmod(".env33", 0o600)
open("cfg33.yaml", "w").write(f"workspace:\n  enabled: true\n  engine: {FAKE}\n  port: {srv.server_address[1]}\n  cmd_timeout: 99999\n")
mc.load()
c = mc.workspace_cfg
ok(c["enabled"] and c["token"] == TOKEN[0] and c["cmd_timeout"] == 60 and c["port"] == srv.server_address[1], c)
mc.save(); ok(TOKEN[0] not in open("cfg33.yaml").read(), "token stays out of config.yaml")
ok(str(ws.host_dir()) == os.path.abspath("files33/workspace"), ws.host_dir())

# ---- ws_run: makes the container, then runs commands in it ----
out = ws.ws_run("echo hello && pwd >/dev/null")
ok(out == "hello", out)
log = [json.loads(l) for l in open("podman.log")]
run = next(l for l in log if l["args"][0] == "run")
a = run["args"]
ok("--userns=keep-id" in a and f"127.0.0.1:{c['port']}:8765" in a and f"{ws.host_dir()}:/work:Z" in a and a[-1] == c["image"]
   and "--memory" in a and "--pids-limit" in a, a)
ok(run["token"] == TOKEN[0] and TOKEN[0] not in " ".join(a), "the token goes in the environment, not on the command line")
ex = [l["args"] for l in log if l["args"][0] == "exec"][-1]
ok(ex[:4] == ["exec", "-w", "/work", "daemon-ws"] and ex[4:8] == ["timeout", "-k", "5", "60"] and ex[8:10] == ["bash", "-lc"], ex)
ok("[exit code 3]" in ws.ws_run("echo no; exit 3"), "exit code")
ws.ws_run("true", seconds=5000)
ok([l["args"] for l in map(json.loads, open("podman.log")) if l["args"][0] == "exec"][-1][7] == "600", "600 s at most")
ok("stopped after 5 s" in ws.ws_run("sleep 6", seconds=5), "a command that runs too long is killed")

# ---- start a stopped container; no cgroup limits -> without them ----
open("podman.state", "w").write("false"); ws._state["checked"] = 0
ws.ws_run("true")
ok("start" in [l["args"][0] for l in map(json.loads, open("podman.log"))][-4:], "stopped -> podman start")
os.remove("podman.state"); ws._state["checked"] = 0
os.environ["FAKE_NOCGROUP"] = "1"
ok(ws.ws_run("echo again") == "again", "runs without limits")
runs = [l["args"] for l in map(json.loads, open("podman.log")) if l["args"][0] == "run"]
ok("--memory" in runs[-2] and "--memory" not in runs[-1], runs[-2:])
del os.environ["FAKE_NOCGROUP"]

# ---- browser ----
out = tools.available_functions["browser"]("open", url="example.com")
ok("Page: Example Domain" in out and "[1] a More information" in out and "use the number as ref" in out, out)
path, auth, body = SEEN[-1]
ok(path == "/open" and auth == "Bearer " + TOKEN[0] and body["url"] == "example.com", SEEN[-1])
out = ws.browser("click", ref=1)
ok("Downloaded: workspace/downloads/report.pdf" in out, out)
ok(ws.browser("click", ref=99).startswith("Error: no element [99]"), "errors come back as text")
ok(ws.browser("fly").startswith("Error: action must be"), "unknown action")
shots = []
tools.shots.set(shots)
tools.hooks["vision"] = lambda: True
out = ws.browser("screenshot")
ok(len(shots) == 1 and "follows in the next message" in out and "screenshots/screen-" in out, (out, len(shots)))
tools.hooks["vision"] = lambda: False
out = ws.browser("screenshot"); ok("cannot look at pictures" in out and len(shots) == 1, out)
# ---- it runs, but its network helper is gone (Daemon was restarted): started again by itself ----
real = ws._probe
open("podman.fix", "w").close()
ws._probe = lambda t=2: "down" if os.path.exists("podman.fix") else real(t)
n = len(open("podman.log").readlines()); ws._state["checked"] = 0
ok(ws.ws_run("echo back") == "back", "reachable again")
ok([l["args"][0] for l in map(json.loads, open("podman.log").readlines()[n:])].count("restart") == 1, "one restart")
# only the browser service is broken: commands still work, the browser says why
ws._wait = lambda *a: False; ws._state["checked"] = 0; ws._probe = lambda t=2: "down"
ok(ws.ws_run("echo still") == "still", "commands work without the browser"); ws._state["checked"] = 0
ok("browserd crashed" in ws.browser("state"), ws.browser("state"))
ws._probe = lambda t=2: "busy"; ws._state.update(checked=__import__("time").time(), error=""); n = len(open("podman.log").readlines())
ok(ws.ws_run("echo busy") == "busy" and len(open("podman.log").readlines()) == n + 1, "a slow page does not hold up commands")
import importlib; importlib.reload(ws)
# in a systemd service, podman is started outside of it; when systemd-run cannot do that, directly
os.makedirs("fakesd", exist_ok=True); open("fakesd/systemd-run", "w").write('#!/bin/bash\n[ -n "$SD_FAIL" ] && { echo "Failed to connect to bus" >&2; exit 1; }\necho "$@" >> sd.log\nwhile [[ $1 == --* ]]; do shift; done\nexec "$@"\n'); os.chmod("fakesd/systemd-run", 0o755)
if os.path.exists("sd.log"): os.remove("sd.log")
os.environ.update(INVOCATION_ID="x", PATH=os.path.abspath("fakesd") + ":" + os.environ["PATH"]); open("podman.state", "w").write("false")
ok(ws.ws_run("echo sd") == "sd" and "--user --scope" in open("sd.log").read() and " start daemon-ws" in open("sd.log").read(), "scope")
os.environ["SD_FAIL"] = "1"; open("podman.state", "w").write("false"); ws._state["checked"] = 0; ok(ws.ws_run("echo direct") == "direct", "without systemd-run"); del os.environ["INVOCATION_ID"]
TOKEN[0] = "y" * 40
ok("token does not match" in ws.browser("state"), "bad token")

# ---- the tool descriptions fit, the container files are there ----
for f in ws.TOOLS.values():
    sc = llm.tool_schema(f)["function"]
    ok(len(sc["description"]) <= 160 and sc["parameters"]["required"] == list(sc["parameters"]["required"]), sc)
ok(llm.tool_schema(ws.browser)["function"]["parameters"]["required"] == ["action"], "only action is required")
print("workspace ok")
