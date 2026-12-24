"""You hang up while Daemon still works on what you asked: it goes on, and the answer comes on Signal."""
import os, sys, json, time, shutil, threading, stat
sys.path[:0] = ["stubs", "."]
D = os.path.abspath("d71"); shutil.rmtree(D, ignore_errors=True); os.makedirs(D + "/files")
os.environ.update(DAEMON_CONFIG=D + "/c.yaml", DAEMON_ENV=D + "/.env", DAEMON_CHATS=D + "/chats", DAEMON_MEMORY=D + "/m.json", DAEMON_JOBS=D + "/jobs.json", DAEMON_INBOX=D + "/inbox.json",
                  DAEMON_REMINDERS=D + "/r.json", DAEMON_CALENDAR=D + "/cal.json", DAEMON_TRIGGERS=D + "/t.json", DAEMON_TOOL_LOG=D + "/log.jsonl", DAEMON_CARE_STATE=D + "/care.json", HOME=D)
os.makedirs("sound", exist_ok=True)
def ok(c, m=""):
    if not c: print("FAIL", m); sys.exit(1)
def wait(cond, t=6):
    end = time.time() + t
    while time.time() < end:
        r = cond()
        if r: return r
        time.sleep(0.02)
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as N
import server, llm, outside, trick, agent, tools, toolguard, workspace, mytools, undo, promises, cards, agenda, memstore, inbox, triggers, scheduler, announce, jobs, model_config as mc
from fastapi.testclient import TestClient
conv = server.conv
tools._files_dir = lambda: Path(D + "/files")
# a "podman" that runs the command right here
open(D + "/podman", "w").write('#!/bin/bash\nwhile [ "$1" != timeout ]; do shift; done\ncd /tmp && exec "$@"\n'); os.chmod(D + "/podman", 0o755)
workspace.ensure = lambda: ""; workspace._engine = lambda: D + "/podman"; mc.workspace_cfg["enabled"] = True
ASKED, SCRIPT = [], []
def msg(content="", calls=None): return N(message=N(content=content, thinking="", tool_calls=calls, role="assistant"))
def call(name, /, **a): return N(function=N(name=name, arguments=a))
class Cloud:
    reply = '{"items": []}'
    def list(self): return N(models=[])
    def chat(self, model, messages, tools=None, stream=False, think=None):
        ASKED.append({"messages": [dict(m) for m in messages], "tools": [t.__name__ for t in tools or []]})
        if not stream: return msg(Cloud.reply)
        part = SCRIPT.pop(0) if SCRIPT else "ok"
        return iter([msg(part) if isinstance(part, str) else msg("", part)])
llm.CLOUD = Cloud(); llm.configured = lambda: True
SENT = []; tools.hooks["send_message"] = scheduler.send_message = lambda t: (SENT.append(t), (True, ""))[1]; toolguard.ask_signal["send"] = scheduler.send_message
mc.available_tools[:] = [tools.available_functions[n] for n in ("fetch_url", "web_search", "read_file", "calendar_add", "calendar_delete", "remind_me", "add_trigger", "start_job", "ws_run", "execute_command", "browser", "send_message", "show_card", "open_url")]
mc.memory.update(enabled=True, auto_save=True); mc.security["confirm_tools"] = []
c = TestClient(server.app)
def say(text, *script, answer=None):
    """One message; answer: True/False to the first question for approval, None = not answered."""
    SCRIPT[:] = list(script); seen = []
    def yes():
        r = wait(toolguard.open_requests)
        if r: seen.append(r[0]); toolguard.answer(r[0]["id"], answer)
    if answer is not None: threading.Thread(target=yes, daemon=True).start()
    with c.stream("POST", "/api/say/stream", json={"text": text, "speak": False}) as r: ev = [json.loads(x) for x in r.iter_lines() if x]
    ok(ev[-1]["type"] == "done", ev[-1])
    return ev, [e for e in ev if e["type"] == "tool"], seen


import voice, base64, struct
from functools import wraps
SPOKE = []; voice.tts_wav = lambda s, text, **k: (SPOKE.append(text), b"RIFF" + struct.pack("<I", 1036) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, 8000, 16000, 2, 16) + b"data" + struct.pack("<I", 1000) + bytes(1000))[1]
GO = threading.Event()
def slow(url, **k): GO.wait(8); return "The library is open until 18."
f = wraps(tools.available_functions["fetch_url"])(slow); tools.available_functions["fetch_url"] = f; mc.available_tools[:] = [f] + [x for x in mc.available_tools if x.__name__ != "fetch_url"]
def turn(text, script, speak=True, source="web"):
    SCRIPT[:] = list(script); evs = []; cancel = threading.Event(); done = threading.Event()
    def go(): conv.turn_job(text, speak, evs.append, cancel, source=source); done.set()
    threading.Thread(target=go, daemon=True).start(); return evs, cancel, done

# ───── hung up during a tool ─────
GO.clear(); evs, cancel, done = turn("when does the library close?", [[call("fetch_url", url="https://library.example")], "It closes at 18."])
ok(wait(lambda: any(e["type"] == "tool_start" for e in evs)), evs); ok(c.post("/api/call/finish").json() == {"finishes": True}, "goes on"); GO.set(); ok(done.wait(8), "ends")
ok(SENT == ["📞 It closes at 18."] and not SPOKE and not any(e["type"].startswith("audio") for e in evs) and conv.cur["log"][-1]["reply"] == "It closes at 18.", (SENT, SPOKE))
tool = [m for m in ASKED[-1]["messages"] if m["role"] == "tool"][-1]["content"]; ok("has hung up" in tool, tool)
ok(not c.post("/api/call/finish").json()["finishes"], "nothing runs any more")

# ───── the page's stream ends: the turn does not ─────
SENT.clear(); GO.clear(); SCRIPT[:] = [[call("fetch_url", url="https://library.example")], "At 18."]
resp = conv.stream_job(lambda emit, cancel: conv.turn_job("library?", True, emit, cancel)); ok(wait(lambda: conv.running["ctx"] is not None), "running")
import asyncio
async def leave():
    it = resp.body_iterator; await it.__anext__(); ok(conv.hang_up(), "carried"); await it.aclose()
asyncio.run(leave()); GO.set(); ok(wait(lambda: SENT) == ["📞 At 18."], SENT)
# without saying so (Stop, a new message) it stops as before
SENT.clear(); GO.clear(); SCRIPT[:] = [[call("fetch_url", url="https://library.example")], "At 18."]
resp = conv.stream_job(lambda emit, cancel: conv.turn_job("library?", True, emit, cancel)); ok(wait(lambda: conv.running["ctx"] is not None), "running")
async def stop():
    it = resp.body_iterator; await it.__anext__(); await it.aclose()
asyncio.run(stop()); GO.set(); ok(wait(lambda: not conv.lock.locked()) and not SENT, SENT)

# ───── when the answer is already being said, hanging up is just hanging up ─────
GO.set(); evs, cancel, done = turn("hi", ["Hello there. How are you?"]); ok(wait(lambda: SPOKE), "speaks"); ok(done.wait(8) and not conv.hang_up(), "over"); 
evs, cancel, done = turn("hi", ["ok"], speak=False); done.wait(8); ok(not conv.hang_up(), "typed messages are not calls")

# ───── what needs a yes is asked on the phone; what you see on the page is not used ─────
SENT.clear(); GO.clear(); mc.security["confirm_tools"] = ["calendar_add"]
evs, cancel, done = turn("check the library and add it to my calendar", [[call("fetch_url", url="https://library.example")], [call("show_card", kind="note", title="x", content="y")], [call("calendar_add", title="Library", date="tomorrow")], "Added."], source="phone")
ok(wait(lambda: any(e["type"] == "tool_start" for e in evs)), "tool"); ok(conv.hang_up(cancel) and not conv.hang_up(threading.Event()), "the phone's own turn"); GO.set()
ok(wait(lambda: any("wants to use calendar_add" in s for s in SENT)), SENT); ok(toolguard.answer_text("yes"), "yes"); ok(done.wait(8) and SENT[-1] == "📞 Added." and len(agenda.store._events) == 1, SENT)
ok(any(e["type"] == "tool" and "cannot see a screen" in e["output"] for e in evs), "no cards"); mc.security["confirm_tools"] = []
# switched off
mc.live_voice["finish"] = False; GO.clear(); evs, cancel, done = turn("library?", [[call("fetch_url", url="https://library.example")], "x"]); wait(lambda: conv.running["ctx"]); ok(not conv.hang_up(), "off"); GO.set(); done.wait(8)
print("hangup ok")
