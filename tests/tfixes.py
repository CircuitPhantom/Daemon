"""The fixes of the December 2026 review: long chats, reminders, realtime text, phone, model errors, tasks."""
import os, sys, json, time, asyncio, threading, http.server
sys.path[:0] = ["stubs", "."]
os.environ.update(DAEMON_CONFIG="cfg50.yaml", DAEMON_ENV=os.path.abspath(".env50"), DAEMON_CHATS="chats50", DAEMON_MEMORY="mem50.json",
                  DAEMON_REMINDERS="rem50.json", DAEMON_CALENDAR=os.path.abspath("cal50.json"), DAEMON_FILES=os.path.abspath("files50"),
                  DAEMON_TOOL_LOG=os.path.abspath("tl50"), DAEMON_CARE_STATE=os.path.abspath("cs50"), DAEMON_INBOX=os.path.abspath("ib50"),
                  DAEMON_LLM_USAGE=os.path.abspath("use50.json"))
import shutil
for f in ("cfg50.yaml", ".env50", "mem50.json", "rem50.json", "cal50.json", "tl50", "cs50", "ib50", "use50.json", "tasks.yaml", "tasks_state.json"):
    if os.path.exists(f): os.remove(f)
shutil.rmtree("chats50", ignore_errors=True)
def ok(c, m=""):
    if not c: print("FAIL line", sys._getframe(1).f_lineno, m); sys.exit(1)
import numpy as np
import model_config as mc, conversation as conv, chats, llm, llm_usage, agent, tools, toolguard, reminders, agenda, scheduler, twilio_call
from datetime import datetime, timedelta

# ───── long chats: nothing is dropped silently ─────
A = llm.AttrDict
def call(n, **a): return A(function=A(name=n, arguments=a))
class Fake:
    def __init__(s): s.asked = []; s.fail = False
    def chat(s, model=None, messages=None, tools=None, stream=False, think=None, **k):
        s.asked.append((model, llm.kind.get(), messages))
        if s.fail: raise RuntimeError("down")
        return A(message=A(role="assistant", content="NOTES: the user likes tea", thinking="", tool_calls=None))
fake = Fake(); conv.client = fake
conv.new_chat()
def turn(u, r, tool=0):
    m = {"role": "user", "content": u, "turn": len(conv.cur["log"])}
    conv.messages.append(m)
    for i in range(tool):
        conv.messages.append({"role": "assistant", "content": "", "tool_calls": [call("browser", action="click", ref=i)]})
        conv.messages.append({"role": "tool", "content": "page " + "x" * 900, "tool_name": "browser"})
        if i % 5 == 0: conv.messages.append({"role": "user", "content": "(shot)", "shot": True})
    conv.messages.append({"role": "assistant", "content": r})
    chats.add_turn(conv.cur, u, r, "", [])
turn("old question", "old answer"); turn("BIG", "booked", tool=30)
conv.messages.append({"role": "user", "content": "next", "turn": 2}); conv.trim_history()
txt = json.dumps([m for m in conv.messages[1:]], default=str)
ok("old question" in txt and "BIG" in txt and "booked" in txt, "context survives a 30 round browser turn")
conv.messages.pop(); turn("next", "n"); turn("more", "m"); conv.trim_history()
ok(len(conv.messages) == 1 + 2 + 2 + 2 + 2, [m["role"] for m in conv.messages]); ok("browser x30" in str(conv.messages), "folded")
llm.to_openai_messages(conv.messages)
for i in range(18): turn(f"q{i}", f"a{i}")
chats.save(conv.cur)
fake.fail = True; ok(conv.compact() is False and "old question" in str(conv.messages), "a failed summary loses nothing"); fake.fail = False
mc.llm["summary_model"] = "small/one"
ok(conv.compact() is True, "summarised"); ok(fake.asked[-1][0] == "small/one" and fake.asked[-1][1] == "summary", fake.asked[-1][:2])
ok("old question" in fake.asked[-1][2][1]["content"], "the old part is what is summarised")
up = conv.cur["summary"]["upto"]; ok(8 <= up <= 16 and conv.messages[1]["turn"] == up and "likes tea" in conv.messages[0]["content"], (up, conv.messages[:2]))
ok(conv.compact() is False, "not again at once")
again = chats.load(conv.cur["id"]); conv.activate(again)
ok(conv.messages[1]["turn"] == up and "likes tea" in conv.messages[0]["content"] and len(conv.messages) == 1 + 2 * (22 - up), "after a restart")
conv.new_chat(); ok("likes tea" not in conv.system_msg()["content"], "a new chat has no summary")

# ───── within one turn only the newest pages stay ─────
msgs = [{"role": "user", "content": "go"}]
for i in range(5):
    msgs.append({"role": "tool", "tool_name": "browser", "content": f"P{i} " + "y" * 3000}); msgs.append({"role": "user", "content": "s", "images": ["x"], "shot": True})
agent._forget_old_pages(msgs, 0)
ok([len(m["content"]) > 1000 for m in msgs if m["role"] == "tool"] == [False] * 3 + [True] * 2 and sum("images" in m for m in msgs) == 2, msgs)
ok(agent._out_cap("browser") == 7000 and agent._out_cap("ws_run") == 4000, "caps")

# ───── reminders: until delivered, then a call; repeated ones ─────
sent, calls, up_ = [], [], [False]
scheduler.channels_configured = lambda: True
scheduler.send_message = lambda t: (sent.append(t), (up_[0], "down"))[1]
twilio_call.configured = lambda: True
twilio_call.place_call = lambda t, *a: (calls.append(t), (True, ""))[1]
reminders.shutil.which = lambda n: None
R = reminders.Reminders(); R.add("pills", "in 10 seconds"); t0 = time.time() + 11
mc.notify["twilio_fallback"] = False
for i in range(0, 1200, 5): R.fire_due(t0 + i)
ok(len(R._read()) == 1 and 4 <= len(sent) <= 7 and not calls, ("kept while Signal is down", len(sent)))
up_[0] = True; R.fire_due(t0 + 3000); ok(not R._read() and "was due" in sent[-1], sent[-1])
up_[0] = False; mc.notify["twilio_fallback"] = True; R.add("oven", "in 10 seconds"); t0 = time.time() + 11
for i in range(0, 400, 5): R.fire_due(t0 + i)
ok(calls == ["Reminder. oven"] and not R._read(), ("the phone rings instead", calls))
up_[0] = True; sent.clear(); d = R.add("trash", "every day 18:00"); x = R._read()[0]
ok(reminders.repeat_text(x["repeat"]) == "every day", x); R.fire_due(d.timestamp() + 1)
y = R._read(); ok(len(sent) == 1 and len(y) == 1 and y[0]["id"] == x["id"] and abs(y[0]["due"] - d.timestamp() - 86400) < 3700, y)
R.fire_due(d.timestamp() + 5 * 86400); ok(len(sent) <= 2 and len(R._read()) == 1 and R._read()[0]["due"] > d.timestamp() + 5 * 86400, "days off: at most one")
up_[0] = False; R.fire_due(R._read()[0]["due"] + 1); ok(len(R._read()) == 2, "an undelivered one waits next to the repeated one")
ok(R.cancel("trash") is not None, "cancel")
now = datetime(2026, 12, 22, 15, 0, tzinfo=scheduler.get_tz())
f, k = reminders.parse("every tuesday 9am", "", now); ok(f.strftime("%d %H:%M") == "29 09:00" and reminders.repeat_text(k) == "every Tuesday", (f, k))
f, k = reminders.parse("2027-01-31 08:00", "monthly", now); ok(reminders.next_time(k, f).day == 28, "month end")
for bad in ("every 1 minute", "every day", "every blah 9:00"):
    try: reminders.parse(bad, "", now); ok(False, bad)
    except ValueError: pass
hist = []; tools.hooks["remind"] = lambda *a: (hist.append(a), "Tue")[1]; tools.remind_me("a", "18:00"); tools.remind_me("a", "18:00", "weekly"); ok([len(h) for h in hist] == [2, 3], hist)

# ───── calendar: event reminders are tried again ─────
S = agenda.store; base = datetime.now(scheduler.get_tz()).replace(hour=12, minute=0, second=0, microsecond=0); sent.clear(); calls.clear()
mc.notify["twilio_fallback"] = False
S.add({"title": "exam", "date": base.date().isoformat(), "start": "12:10", "remind": 15})
for i in range(8):
    up_[0] = i >= 3; S._remind(base + timedelta(minutes=i))
ok(len(sent) == 4, ("again until sent, then never again", len(sent)))
mc.calendar_cfg.update(briefing=True, briefing_time="12:00", briefing_skip_empty=False, briefing_call=False); sent.clear(); up_[0] = False
for m in range(0, 14): S.tick(base + timedelta(minutes=m)); up_[0] = m >= 8
ok(sum(t.startswith("📅") for t in sent) == 3, ("the plan is tried every 5 minutes until it is sent", sent))
mc.calendar_cfg["briefing"] = False

# ───── approvals ─────
ok({"ws_run", "browser"} <= set(toolguard.CHOICES), "can be put behind an approval")
mc.security.update(confirm=True, confirm_tools=["browser"], confirm_seconds=15); asked = []
ctx = {"source": "web", "emit": lambda e: e["type"] == "approve" and (asked.append(1), threading.Timer(0.1, toolguard.answer, (e["id"], True)).start())}
toolguard.current.set(ctx)
ok(all(toolguard.check("browser", {})[0] for _ in range(3)) and len(asked) == 1, ("one OK for the whole answer", asked)); toolguard.current.set(None)

# ───── /stop, also in the middle of a tool ─────
c = threading.Event(); conv.running["cancel"] = c; toolguard.current.set({"source": "web", "cancel": c})
threading.Timer(0.3, lambda: ok(conv.signal_quick("/stop") == "Stopped.")).start()
t = time.time(); out = agent.call_tool(lambda: time.sleep(5), {}); ok(time.time() - t < 2 and out.startswith("Stopped"), out)
conv.running["cancel"] = None; toolguard.current.set(None)
ok(conv.signal_quick("/stop").startswith("Nothing") and conv.signal_quick("/help") and conv.signal_quick("hello") is None and conv.signal_quick("/new") is None and "$" in conv.signal_quick("/cost"), "quick")

# ───── model errors ─────
hits, script = [], []
class H(http.server.BaseHTTPRequestHandler):
    def log_message(s, *a): pass
    def do_POST(s):
        b = json.loads(s.rfile.read(int(s.headers["content-length"]))); hits.append(b); what = script.pop(0) if script else "ok"
        if isinstance(what, int):
            s.send_response(what); s.end_headers(); s.wfile.write(b'{"error":{"message":"busy"}}'); return
        s.send_response(200); s.end_headers(); w = lambda d: s.wfile.write(b"data: " + (d if isinstance(d, bytes) else json.dumps(d).encode()) + b"\n\n")
        if what == "nothing": return
        if what == "halfcall": w({"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": "write_file", "arguments": '{"file": "a'}}]}}]}); return
        w({"choices": [{"delta": {"content": "half an "}}]})
        if what == "cut": return
        w({"choices": [{"delta": {"content": "answer"}, "finish_reason": "stop"}]}); w({"choices": [], "model": b["model"], "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.002}}); w(b"[DONE]")
v = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H); threading.Thread(target=v.serve_forever, daemon=True).start()
mc.llm.update(base_url=f"http://127.0.0.1:{v.server_port}", api_key="k", model="main", fallback_models="", retries=2); llm._pause = lambda e, a: 0.01
def ask(**k): hits.clear(); return "".join(m.message.content for m in llm.Client().chat(messages=[{"role": "user", "content": "h"}], stream=True, **k))
script[:] = [503, 429]; ok(ask() == "half an answer" and len(hits) == 3, "retried")
script[:] = ["nothing"]; ok(ask() == "half an answer" and len(hits) == 2, "a stream without a word starts over")
script[:] = ["halfcall"]; ok(ask() == "half an answer" and len(hits) == 2, "half a tool call never runs")
script[:] = ["cut"]; r = ask(); ok(r.startswith("half an ") and "lost here" in r and len(hits) == 1, r)
script[:] = [503, 503, 503]
try: ask(); ok(False, "should fail")
except RuntimeError as e: ok("503" in str(e) and len(hits) == 3, e)
script[:] = [401]
try: ask(); ok(False)
except RuntimeError: ok(len(hits) == 1, "a refused key is not retried")
mc.llm["fallback_models"] = "second, third"; script[:] = [503, 503, 503]; ok(ask() == "half an answer" and [h["model"] for h in hits] == ["main"] * 3 + ["second"], hits)
llm_usage.is_openrouter = lambda base=None: True; ask(); ok(hits[0]["models"] == ["main", "second", "third"], hits[0])
s = llm_usage.summary(); ok(s["today"]["calls"] == 5 and abs(s["today"]["cost"] - 0.002 * s["today"]["calls"]) < 1e-9 and "chat" in s["kinds"], s)
llm_usage._get = lambda path, key, timeout=8: {"/models": {"data": [{"id": "deepseek/deepseek-v4.1-flash", "canonical_slug": "deepseek/deepseek-v4.1-flash-1214", "architecture": {"input_modalities": ["text", "image"]}}, {"id": "openai/gpt-oss-120b", "architecture": {"input_modalities": ["text"]}}]},
    "/key": {"data": {"usage_daily": 0.4, "usage_monthly": 3.1, "limit_remaining": None}}, "/credits": {"data": {"total_credits": 10, "total_usage": 9.5}}}[path]
import uploads
ok(uploads.model_sees("deepseek/deepseek-v4.1-flash-1214:nitro") and not uploads.model_sees("openai/gpt-oss-120b"), "images: from the model list")
ok(llm_usage.account(0)["left"] is None, "no balance without a management key"); mc.llm["management_key"] = "m"; a = llm_usage.account(0); ok(a["left"] == 0.5 and a["left_of"] == "account" and a["spent_today"] == 0.4, a)

# ───── tasks missed while the server was off ─────
T = scheduler.Scheduler(fake); T.trigger = lambda i, manual=False: ran.append(i); ran = []
T.create({"name": "daily", "prompt": "x", "cron": "0 9 * * *"}); T.create({"name": "often", "prompt": "x", "cron": "*/10 * * * *"}); did = T._tasks[0]["id"]
at = lambda h, m=0: base.replace(hour=h, minute=m)
def state(awake, fired=None): scheduler.STATE_PATH.write_text(json.dumps({"awake": awake.timestamp(), "fired": fired or {}}))
for awake, now, want in ((at(8), at(10), [did]), (at(8), at(8, 30), []), (at(9, 1), at(10), []), (at(8), at(20), [])):
    ran.clear(); state(awake); T._catch_up(now); ok(ran == want, (awake, now, ran))
ran.clear(); state(at(8), {did: at(9).timestamp() + 5}); T._catch_up(at(10)); ok(ran == [], "it had already run")

# ───── phone: long talk, goodbye, realtime text in pieces ─────
import wakeword, phone_bridge as P, live_stt as L
seg = wakeword.Segmenter(); seg.max_utterance = 120; rng = np.random.default_rng(0); outs = []
for i in range(600):
    a = seg.feed(rng.normal(0, 0.1 if 5 < i < 560 else .001, 1280).astype("float32"))
    if a is not None: outs.append(len(a) / 16000)
ok(len(outs) == 1 and outs[0] > 40, ("44 s of talking stay one turn", outs))
for t_, w in (("that's all I know about the topic, can you explain it", 0), ("how do I say goodbye in German", 0), ("bye", 1), ("Okay, thanks. Bye!", 1), ("thanks, bye bye", 1), ("That's all, thank you.", 1), ("you can hang up now", 1), ("why did he hang up on me", 0), ("goodbye daemon", 1), ("görüşürüz", 1), ("And then he said that's all", 0), ("Is that all?", 0), ("no that's all for now", 1)):
    ok(bool(P.BYE.search(t_)) == bool(w), t_)
class Page:
    def __init__(s): s.m = []
    async def send_text(s, t): s.m.append(json.loads(t))
class Up:
    def __init__(s): s.q = asyncio.Queue(); s.n = 0; s.dead = False
    async def send(s, t):
        if s.dead: raise OSError("gone")
        m = json.loads(t); s.n += len(m["audio_base_64"]) * 3 // 4 // 3200
        if m.get("commit"): await s.q.put({"message_type": "committed_transcript", "text": f"tail {s.n - 1}"})
    async def close(s): await s.q.put(None)
    def __aiter__(s): return s
    async def __anext__(s):
        m = await s.q.get()
        if m is None: raise StopAsyncIteration
        return json.dumps(m)
async def rel():
    ups = []
    async def conn(service=""): u = Up(); ups.append(u); return u
    L.services = lambda: ["openrouter"]; L._connect = conn; pg = Page(); r = L.Relay(pg); fin = lambda: [m["text"] for m in pg.m if m["type"] == "final"]
    r.begin(1)
    for i in range(40): await r.audio(b"0" * 3200)
    await ups[0].q.put({"message_type": "committed_transcript", "text": "FIRST PART"}); await asyncio.sleep(.02)
    for i in range(5): await r.audio(b"0" * 3200)
    await r.commit(1); await asyncio.sleep(.02); ok(fin() == ["FIRST PART tail 45"], fin())
    pg.m.clear(); r.begin(2)
    for i in range(10): await r.audio(b"0" * 3200)
    r.opened -= 26 * 60
    for i in range(5): await r.audio(b"0" * 3200)
    await r.commit(2); await asyncio.sleep(.02); ok(len(ups) == 1, "no new session in the middle of an utterance")
    r.begin(3); await r.audio(b"0" * 3200); ok(len(ups) == 2, "a new one before the next")
    for i in range(9): await r.audio(b"0" * 3200)
    ups[1].dead = True; await r.audio(b"0" * 3200)
    pg.m.clear(); await r.audio(b"0" * 3200); await r.commit(3); await asyncio.sleep(.02); ok(fin() == ["tail 12"], ("everything was sent again", fin(), len(ups)))
    r.begin(4); await r.audio(b"0" * 3200); pg.m.clear(); r.waiting.append(4); await ups[2].q.put(None); await asyncio.sleep(.02); ok(pg.m and "lost" in pg.m[-1]["message"], pg.m)
asyncio.run(rel())
print("ok")
