"""Daemon's own Linux workspace on the server: a Podman container with the usual tools and a headless browser.

Two tools for the model (turn them on in Settings > Tools):
  ws_run    run a command in the workspace (Python, Node, ffmpeg, ImageMagick, pandoc, git... and the internet)
  browser   use websites with a real Chromium: open, read, click, type, screenshot

The workspace folder /work is  <Daemon folder>/workspace  on the server (workspace.dir), so read_file, write_file,
list_directory and send_file reach what it makes (as workspace/...). Files you sent to Daemon are in /uploads (read only).
The container cannot see anything else of the server: not Daemon's code, not .env, not your home folder. It has a
memory, CPU and process limit, no way into your home network (block_lan), and the browser closes itself when nobody used it for 10 minutes.

Set up once on the server:   python workspace_setup.py   (builds the image, makes the token, turns it on)
Daemon starts the container when it is first needed (and at start-up); `podman stop daemon-ws` stops it.

config.yaml (see model_config.py):
  workspace:
    enabled: true
    engine: podman
    image: localhost/daemon-workspace
    container: daemon-ws
    dir: ''            # empty = <Daemon folder>/workspace
    port: 8765         # the browser's port, on 127.0.0.1 only
    memory: 2g
    cpus: '2'
    block_lan: true    # only the internet, not your home network (sudo apt install nftables)
    cmd_timeout: 60    # seconds a ws_run command may take when the model does not ask for more (up to 600)
The token between Daemon and the browser is in .env as DAEMON_WORKSPACE_TOKEN.
"""
import base64
import ipaddress
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

_lock = threading.Lock()
_state = {"checked": 0.0, "error": "", "guarded": "", "net": ""}      # guarded: the container start whose network is closed off
MAX_SECONDS = 600


def _cfg():
    import model_config
    return model_config.workspace_cfg


def host_dir():
    import tools
    d = _cfg().get("dir") or ""
    return Path(d).expanduser() if d else tools._files_dir() / "workspace"


def _engine():
    return shutil.which(_cfg().get("engine") or "podman")


def _env():
    return {**os.environ, "DAEMON_WS_TOKEN": _cfg().get("token") or ""}


def _sh(args, timeout=60):
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout, env=_env(), stdin=subprocess.DEVNULL)


def run_args(limits=True):
    """The `podman run` command that makes the container."""
    c = _cfg()
    args = [_engine() or "podman", "run", "-d", "--name", c["container"], "--hostname", "daemon-ws", "--userns=keep-id",
            "-p", f"127.0.0.1:{c['port']}:8765", "-v", f"{host_dir()}:/work:Z", "-e", "DAEMON_WS_TOKEN",
            "-e", "HOME=/work/.home", "--shm-size", "512m", "--restart", "on-failure"]
    try:
        import uploads
        up = uploads.base_dir()
        if up.is_dir():
            args += ["-v", f"{up}:/uploads:ro,Z"]
    except Exception:
        pass
    if limits:
        args += ["--memory", c["memory"], "--memory-swap", c["memory"], "--cpus", str(c["cpus"]), "--pids-limit", "512"]
    return args + [c["image"]]


# The container may use the internet, not the home network (router, other computers, this server): a website could talk the
# model into opening those. The rules are put into the container's network from outside, so nothing inside can remove them.
PRIVATE4 = "0.0.0.0/8, 10.0.0.0/8, 100.64.0.0/10, 127.0.0.0/8, 169.254.0.0/16, 172.16.0.0/12, 192.168.0.0/16"
PRIVATE6 = "::1/128, fc00::/7, fe80::/10"


def net_rules(resolvers):
    dns4 = [r for r in resolvers if ":" not in r]
    dns6 = [r for r in resolvers if ":" in r]
    lines = [f"ip daddr {{ {', '.join(dns4)} }} meta l4proto {{ tcp, udp }} th dport 53 accept"] if dns4 else []
    lines += [f"ip6 daddr {{ {', '.join(dns6)} }} meta l4proto {{ tcp, udp }} th dport 53 accept"] if dns6 else []
    body = "\n    ".join(['oif "lo" accept', "ct state established,related accept"] + lines +
                         [f"ip daddr {{ {PRIVATE4} }} meta l4proto {{ tcp, udp }} reject",
                          f"ip6 daddr {{ {PRIVATE6} }} meta l4proto {{ tcp, udp }} reject"])
    return ("table inet daemon_lan\ndelete table inet daemon_lan\ntable inet daemon_lan {\n  chain out {\n"
            f"    type filter hook output priority 0; policy accept;\n    {body}\n  }}\n}}\n")


def _tool(name):
    return shutil.which(name, path=os.environ.get("PATH", "") + ":/usr/sbin:/sbin:/usr/bin:/bin")


def guard_network():
    """Closes the home network to the running container. Returns "" or why it could not."""
    c = _cfg()
    if not c.get("block_lan", True):
        return ""
    try:
        r = _sh([_engine(), "container", "inspect", "-f", "{{.State.Pid}} {{.State.StartedAt}}", c["container"]], 30)
        pid = (r.stdout.split() or [""])[0]
        if r.returncode or not pid.isdigit() or pid == "0":
            return "the container's process was not found"
        if _state["guarded"] == r.stdout.strip():
            return ""
        nft, enter = _tool("nft"), _tool("nsenter")
        if not nft or not enter:
            return "nftables is not installed (sudo apt install nftables)"
        dns = _sh([_engine(), "exec", c["container"], "cat", "/etc/resolv.conf"], 30).stdout
        resolvers = []
        for line in dns.splitlines():
            w = line.split()
            if len(w) > 1 and w[0] == "nameserver":
                try:
                    resolvers.append(str(ipaddress.ip_address(w[1].split("%")[0])))
                except ValueError:
                    pass
        cmd = ([_engine(), "unshare"] if os.geteuid() else []) + [enter, "-t", pid, "-n", nft, "-f", "-"]
        p = subprocess.run(cmd, input=net_rules(resolvers), capture_output=True, text=True, timeout=30, env=_env())
        if p.returncode:
            return "nft: " + ((p.stderr or p.stdout).strip().splitlines() or ["failed"])[-1][:200]
        _state["guarded"] = r.stdout.strip()
        print("[workspace] the home network is closed to the container")
        return ""
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"{type(e).__name__}: {e}"


def _guard():
    why = guard_network()
    if why and why != _state["net"]:
        print(f"[workspace] warning: the container can reach your home network: {why}")
    _state["net"] = why


def _probe(timeout=2):
    """The browser service: "ok", "busy" (it is there but does not answer now: a page is loading) or "down" (nothing there)."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{_cfg()['port']}/health", timeout=timeout) as r:
            return "ok" if json.loads(r.read()).get("ok") is True else "down"
    except Exception as e:
        why = getattr(e, "reason", e)
        return "busy" if isinstance(why, TimeoutError) or "timed out" in str(why) else "down"


def _health(timeout=2):
    return _probe(timeout) == "ok"


def _wait(seconds, busy_ok=False):
    end = time.monotonic() + seconds
    while True:
        p = _probe(1)
        if p == "ok" or (p == "busy" and busy_ok):
            return True
        if time.monotonic() > end:
            return False
        time.sleep(0.5)


def _launch(args, timeout):
    """`podman run / start / restart` away from Daemon's own service. Podman leaves a helper behind that carries the container's
    network; as a part of the service it would be killed whenever Daemon restarts, and the container would run on without any
    network. So systemd gives it a place of its own."""
    if os.environ.get("INVOCATION_ID") and shutil.which("systemd-run"):
        r = _sh(["systemd-run", "--user", "--scope", "--quiet", "--collect", *args], timeout)
        if r.returncode == 0 or not any(w in (r.stderr or "") for w in ("Failed to connect to bus", "Failed to start transient", "unrecognized option", "unknown option")):
            return r
        print("[workspace] systemd-run did not work, starting it directly:", (r.stderr or "").strip()[:200])
    return _sh(args, timeout)


def ensure(browser=False):
    """Starts the container if it is not running, and starts it again when its network is gone. Returns "" or the reason it
    cannot run. browser: its browser service is needed too, not only commands."""
    c = _cfg()
    if not c.get("enabled"):
        return "the workspace is off (run python workspace_setup.py on the server)"
    if not _engine():
        return f"{c.get('engine') or 'podman'} is not installed on the server (sudo apt install podman)"
    if len(c.get("token") or "") < 16:
        return "the workspace has no token (run python workspace_setup.py on the server)"
    with _lock:
        if time.time() - _state["checked"] < 20 and not _state["error"] and _probe(1) in (("ok",) if browser else ("ok", "busy")):
            return ""
        try:
            r = _sh([_engine(), "container", "inspect", "-f", "{{.State.Running}}", c["container"]], 30)
            fresh = True
            if r.returncode != 0:                                     # no container yet: make it
                (host_dir() / ".home").mkdir(parents=True, exist_ok=True)
                r = _launch(run_args(), 120)
                if r.returncode != 0 and "cgroup" in (r.stderr or "").lower():
                    print("[workspace] this system does not allow memory/CPU limits for rootless containers: running without them")
                    _sh([_engine(), "rm", "-f", c["container"]], 60)
                    r = _launch(run_args(limits=False), 120)
                if r.returncode != 0:
                    err = (r.stderr or r.stdout or "").strip().splitlines()
                    raise RuntimeError("could not start the workspace: " + (err[-1] if err else "podman failed") +
                                       (" (was the image built? python workspace_setup.py)" if "image" in " ".join(err).lower() else ""))
            elif r.stdout.strip() != "true":
                r = _launch([_engine(), "start", c["container"]], 60)
                if r.returncode != 0:
                    raise RuntimeError("could not start the workspace: " + (r.stderr or r.stdout).strip()[-300:])
            else:
                fresh = False
            up = _wait(20 if fresh else 3, not browser)
            if not up and not fresh and browser and _probe(1) == "busy":
                up = _wait(35)                                        # a slow page is loading
            if not up:                                                # it runs, but nobody can reach it: its network helper is gone
                print("[workspace] the container runs but cannot be reached: starting it again")
                r = _launch([_engine(), "restart", "-t", "3", c["container"]], 60)
                if r.returncode != 0:
                    raise RuntimeError("could not restart the workspace: " + (r.stderr or r.stdout).strip()[-300:])
                up = _wait(20, not browser)
            if not up:
                last = _sh([_engine(), "logs", "--tail", "3", c["container"]], 30)
                say = " | ".join((last.stdout + last.stderr).strip().splitlines()[-3:])[:300]
                why = "the workspace runs but its browser service does not answer" + (f": {say}" if say else f" (podman logs {c['container']})")
                if browser or _sh([_engine(), "exec", c["container"], "true"], 30).returncode:
                    raise RuntimeError(why)
                print(f"[workspace] {why}. Commands still work")
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as e:
            _state.update(checked=time.time(), error=str(e))
            return str(e)
        _guard()
        if browser or not _state.get("current"):
            _renew()
        _state.update(checked=time.time(), error="")
        return ""


def _renew():
    """The browser service inside the container is older than workspace/browserd.py here: put the new one in. The image stays as it is
    (a container made anew from it gets this again)."""
    src = Path(__file__).with_name("workspace") / "browserd.py"
    try:
        want = int(re.search(r"^VERSION = (\d+)", src.read_text(encoding="utf-8"), re.M).group(1))
        with urllib.request.urlopen(f"http://127.0.0.1:{_cfg()['port']}/health", timeout=3) as r:
            have = int(json.loads(r.read()).get("version") or 1)
    except (OSError, ValueError, AttributeError):
        return
    _state["current"] = True
    if have >= want:
        return
    c = _cfg()["container"]
    r = _sh([_engine(), "cp", str(src), f"{c}:/opt/browserd.py"], 60)
    if r.returncode == 0:
        r = _launch([_engine(), "restart", "-t", "3", c], 60)
    if r.returncode:
        print("[workspace] the browser service could not be renewed (python workspace_setup.py --rebuild does it):", (r.stderr or r.stdout).strip()[-200:])
        return
    _wait(20)
    _state["guarded"] = ""
    _guard()
    print(f"[workspace] the browser service was renewed ({have} -> {want})")


# ── you watch the browser, and take it over ──
hold = {"on": False, "at": 0.0, "used": False}       # you have the browser: Daemon waits
HOLD_IDLE = 90                                       # seconds without you after which it goes on by itself


def view(since=0):
    """The newest picture of the browser: {"open", "n", "jpg", "held"}. Waits a few seconds for a new one."""
    if hold["on"]:
        hold["at"] = time.time()
    if not _cfg().get("enabled") or _probe(1) == "down":
        return {"open": False, "n": 0, "held": hold["on"]}
    req = urllib.request.Request(f"http://127.0.0.1:{_cfg()['port']}/frame?since={int(since)}", headers={"Authorization": "Bearer " + (_cfg().get("token") or "")})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            d = json.loads(r.read())
    except urllib.error.HTTPError as e:
        return {"open": False, "n": 0, "held": hold["on"], "error": "the browser service is too old: restart Daemon" if e.code == 404 else f"it answered {e.code}"}
    except OSError:
        return {"open": True, "n": since, "held": hold["on"]}
    return {**d, "held": hold["on"]}


def take(on):
    """You take the browser over, or give it back."""
    if on:
        err = ensure(browser=True)
        if err:
            raise ValueError(err)
    hold.update(on=bool(on), at=time.time(), used=hold["used"] and not on)
    if on:
        hold["used"] = True
    print("[workspace] you " + ("took the browser over" if on else "gave the browser back"))


def hand(a):
    if not hold["on"]:
        raise ValueError("take over first")
    hold["at"] = time.time()
    d = _call("hand", {k: a.get(k) for k in ("do", "x", "y", "dy", "text")}, 30)
    if d.get("error"):
        raise ValueError(d["error"])


def _wait_for_you():
    """Before the model does something in the browser: not while you have it. True when you had it since its last action."""
    try:
        import toolguard
        cancel = (toolguard.current.get() or {}).get("cancel")
    except Exception:
        cancel = None
    while hold["on"]:
        if time.time() - hold["at"] > HOLD_IDLE:
            take(False)
            break
        if cancel is not None and cancel.is_set():
            break
        time.sleep(0.3)
    was, hold["used"] = hold["used"], False
    return was


def warm_up():
    """At server start: bring the container up in the background, so the first tool call is quick."""
    if _cfg().get("enabled"):
        err = ensure()
        print("[workspace] " + (err or "ready"))


def status():
    c = _cfg()
    return {"enabled": bool(c.get("enabled")), "engine": bool(_engine()), "running": _health(1), "dir": str(host_dir()),
            "error": _state["error"], "lan_open": _state["net"]}


# ───────────────────────── tools ─────────────────────────
def ws_run(cmnd: str, seconds: int = 0) -> str:
    """
    Run bash in your own always-on Linux box on the server (Python, Node, ffmpeg, internet). /work = workspace/ for send_file.
    Files the user sent are in /uploads. Also: pandoc, git.
    Python has pandas, numpy, matplotlib, requests, bs4, openpyxl, python-docx, pypdf, pillow; ImageMagick, curl,
    sqlite3 and jq are installed. It cannot reach the user's computer or Daemon itself

    Args:
      cmnd: Bash command, run in /work (pipes, &&, pip and npm install work)
      seconds: Time limit; 0 = about a minute, up to 600 for long work

    Returns:
      output: Combined stdout and stderr
    """
    import tools
    err = ensure()
    if err:
        return "Error: " + err
    c = _cfg()
    try:
        t = int(seconds or 0)
    except (TypeError, ValueError):
        t = 0
    t = max(5, min(MAX_SECONDS, t or int(c["cmd_timeout"])))
    try:
        r = _sh([_engine(), "exec", "-w", "/work", c["container"], "timeout", "-k", "5", str(t), "bash", "-lc", cmnd], t + 30)
    except subprocess.TimeoutExpired:
        return f"Error: no answer from the workspace after {t + 30} s"
    out = ((r.stdout or "") + (r.stderr or "")).strip() or "(no output)"
    if r.returncode in (124, 137):                            # timeout: TERM after t seconds, KILL 5 s later
        out += f"\n[stopped after {t} s: give a larger seconds value, or run it in the background with nohup ... &]"
    elif r.returncode:
        out += f"\n[exit code {r.returncode}]"
    return tools._clip(out)


def _call(action, payload, timeout=60):
    data = json.dumps(payload).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{_cfg()['port']}/{action}", data=data, method="POST", headers={
        "Authorization": "Bearer " + (_cfg().get("token") or ""), "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def _page_text(d):
    if d.get("error"):
        return "Error: " + d["error"] + (f"\n(page: {d['url']})" if d.get("url") else "")
    if "tabs" in d and isinstance(d["tabs"], list):
        return "Tabs:\n" + "\n".join(d["tabs"])
    if d.get("ok") and len(d) == 1:
        return "Browser closed."
    lines = [f"Page: {d.get('title') or '(no title)'}", f"URL: {d.get('url', '')}"]
    if isinstance(d.get("tabs"), int) and d["tabs"] > 1:
        lines.append(f"Open tabs: {d['tabs']} (action=tabs to list them)")
    if d.get("downloads"):
        lines.append("Downloaded: " + ", ".join(f"workspace/{x}" if not x.startswith("(") else x for x in d["downloads"]))
    text = (d.get("text") or "").strip()
    if text:
        limit = 6000 if "elements" not in d else 1500
        lines += ["", "Text:" if "elements" not in d else "Text (start):", text[:limit]]
        more = d.get("more_text", 0) + max(0, len(text) - limit)
        if more:
            lines.append(f"[{more} more characters: action=text" + (", or scroll" if "elements" in d else "") + "]")
    els = d.get("elements") or []
    if els:
        lines += ["", "Elements (use the number as ref):"]
        used = 0
        for i, e in enumerate(els):
            if used + len(e) > 3500:
                lines.append(f"[{len(els) - i} more: scroll to see them]")
                break
            lines.append(e)
            used += len(e) + 1
    return "\n".join(lines)


def browser(action: str, url: str = "", ref: int = 0, text: str = "", submit: bool = False, x: int = 0, y: int = 0) -> str:
    """
    Use websites in a real browser. Elements come numbered: use the number as ref. Never pay, post or delete unless asked.
    The numbers change after every action. Logins stay between uses. Never type a password the user did not give you for
    this

    Args:
      action: open|state|text|click|type|select|press|scroll|back|screenshot|tabs|tab|close
      url: Address for open
      ref: Element number from the last result (click, type, select) or tab number (tab)
      text: Text to type, option to select, key to press (Enter, Escape...), or down/up for scroll
      submit: true = press Enter after typing (sends a search or form)
      x: Click without ref: x in the 1280x800 screenshot
      y: Click without ref: y in the 1280x800 screenshot

    Returns:
      page: Title, address, start of the text and the numbered elements
    """
    import tools
    act = str(action or "").strip().lower()
    if act not in {"open", "state", "text", "click", "type", "select", "press", "scroll", "back", "screenshot", "tabs", "tab", "close"}:
        return "Error: action must be one of open, state, text, click, type, select, press, scroll, back, screenshot, tabs, tab, close"
    err = ensure(browser=True)
    if err:
        return "Error: " + err
    yours = _wait_for_you()
    if yours and act != "open":
        act = "state"                                        # the numbers of the elements are not the same any more
    payload = {"url": url, "ref": ref, "text": text, "submit": submit in (True, "true", "True", 1, "1"), "x": x, "y": y}
    try:
        d = _call(act, payload)
    except urllib.error.HTTPError as e:
        return f"Error: the browser service answered {e.code}" + (" (the token does not match: run python workspace_setup.py)" if e.code == 401 else "")
    except Exception as e:
        _state["checked"] = 0.0
        return f"Error: the browser did not answer ({type(e).__name__}: {e})"
    shot = d.pop("screenshot", None)
    out = _page_text(d)
    if yours:
        out = "(The user had taken the browser over and has given it back. Your last action was not done: this is the page as they left it. Go on from here.)\n" + out
    if shot:
        raw = base64.b64decode(shot)
        name = tools._save_shot(raw, "jpg")
        sees = bool((tools._hook("vision") or (lambda: False))())
        box = tools.shots.get()
        if sees and box is not None:
            box.append(shot)
            out += f"\n\nScreenshot (1280x800) follows in the next message. File: {name}"
        else:
            out += f"\n\nScreenshot saved as {name}; the current model cannot look at pictures."
    return out


TOOLS = {"ws_run": ws_run, "browser": browser}
