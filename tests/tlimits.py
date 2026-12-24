import os, sys, types
sys.path[:0] = ["stubs", "."]
os.environ.update(DAEMON_CONFIG="cfg34.yaml", DAEMON_ENV=os.path.abspath(".env34"), DAEMON_CHATS="chats34", DAEMON_MEMORY="mem34.json")
os.environ.pop("DAEMON_MAX_OUT", None)
for f in ("cfg34.yaml", ".env34", "mem34.json"):
    if os.path.exists(f): os.remove(f)
def ok(c, m=""):
    if not c: print("FAIL", m); sys.exit(1)
import model_config as mc, agent, tools

# ---- defaults, parsing, saved back ----
ok(mc.limits == {"max_rounds": 6, "browser_rounds": 30, "tool_timeout": 90, "tool_output": 4000, "command_timeout": 20,
                 "fetch_timeout": 15, "spoken_sentences": 12, "history_turns": 20, "history_chars": 60000,
                 "task_rounds": 6, "task_timeout": 300, "task_catchup_hours": 6}, mc.limits)
open("cfg34.yaml", "w").write("limits:\n  max_rounds: 10\n  browser_rounds: 50\n  tool_output: 9000\n  command_timeout: 9999\n  fetch_timeout: abc\n")
mc.load()
ok(mc.limits["max_rounds"] == 10 and mc.limits["browser_rounds"] == 50 and mc.limits["tool_output"] == 9000
   and mc.limits["command_timeout"] == 20 and mc.limits["fetch_timeout"] == 15, mc.limits)
mc.save(); ok("limits:" in open("cfg34.yaml").read() and "browser_rounds: 50" in open("cfg34.yaml").read(), "saved")

# ---- rounds ----
ok(agent._limit(None) == 10 and agent._limit(None, browsed=True) == 50 and agent._limit(14) == 14 and agent._limit(14, True) == 50, "rounds")

class Fn:                                  # a function object with a name, like a tool
    pass
def fake_client(script):
    calls = iter(script)
    class C:
        def chat(self, model=None, messages=None, tools=None, stream=False, **kw):
            name = next(calls, None)
            tc = [types.SimpleNamespace(function=types.SimpleNamespace(name=name, arguments={}))] if name else None
            return types.SimpleNamespace(message=types.SimpleNamespace(content="" if name else "done", thinking="", tool_calls=tc))
    return C()
def browser(**kw): return "page"
def get_time(**kw): return "noon"
browser.__name__, get_time.__name__ = "browser", "get_time"
real = dict(tools.available_functions)
tools.available_functions.update(browser=browser, get_time=get_time)
agent.summarize = lambda c, m, msgs: "summary"
mc.limits["max_rounds"] = 3
reply, _, used = agent.run(fake_client(["get_time"] * 10), "m", False, [get_time], [])
ok(reply == "summary" and len(used) == 3, ("plain tools stop at max_rounds", reply, len(used)))
reply, _, used = agent.run(fake_client(["browser"] * 20), "m", False, [browser], [])
ok(reply == "done" and len(used) == 20, ("the browser gets browser_rounds", reply, len(used)))
reply, _, used = agent.run(fake_client(["browser"] * 80), "m", False, [browser], [])
ok(reply == "summary" and len(used) == 50, len(used))
tools.available_functions.clear(); tools.available_functions.update(real)

# ---- tool output, timeouts ----
ok(agent._out_cap("x") == 9000 and agent._out_cap("computer") == 10000, "output cap")
ok(len(tools._clip("y" * 20000)) < 9100 and "more characters" in tools._clip("y" * 20000), "clip follows the config")
ok(tools._cmd_timeout() == 20 and tools._fetch_timeout() == 15, "command and fetch timeouts")
mc.limits["command_timeout"] = 1
r = tools.execute_command("sleep 3")
ok("still running after 1 s" in r, r)
mc.limits["tool_timeout"] = 30
ws = Fn(); ws.__name__ = "ws_run"
ok(agent._tool_timeout(get_time, {}) == 30 and agent._tool_timeout(ws, {"seconds": 300}) == 345, "tool timeout")
mc.workspace_cfg["cmd_timeout"] = 200
ok(agent._tool_timeout(ws, {}) == 245, "ws_run with the default time limit")
agent.TOOL_TIMEOUT = 2
ok(agent._tool_timeout(get_time, {}) == 2, "a value set in agent.py wins (tests)")
print("limits ok")
