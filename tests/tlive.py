import os, sys, io, json, wave, time, shutil
sys.path[:0] = ["stubs", "."]
os.environ.update(DAEMON_CONFIG="cfg31.yaml", DAEMON_ENV=os.path.abspath(".env31"), DAEMON_CHATS="chats31", DAEMON_MEMORY="mem31.json",
                  DAEMON_REMINDERS="rem31.json", DAEMON_CALENDAR="cal31.json")
for f in ("cfg31.yaml", ".env31", "mem31.json", "rem31.json", "cal31.json"):
    if os.path.exists(f): os.remove(f)
shutil.rmtree("chats31", ignore_errors=True)
shutil.rmtree(os.path.join("sound", "live"), ignore_errors=True)
os.makedirs("sound", exist_ok=True)
def ok(c, m=""):
    if not c: print("FAIL", m); sys.exit(1)
import numpy as np
import model_config as mc

# ---- config: defaults, parsing, saved back, key from .env ----
ok(mc.live_voice["enabled"] and mc.live_voice["backchannels"] and mc.live_voice["model"] == "", mc.live_voice)
open("cfg31.yaml", "w").write("live_voice:\n  timeout_ms: 99999\n  peeks_per_minute: 5\n  model: llama-3.1-8b-instant\n")
open(".env31", "w").write("DAEMON_LIVE_VOICE_API_KEY=lv-secret\n"); os.chmod(".env31", 0o600)
mc.load()
ok(mc.live_voice["timeout_ms"] == 1500 and mc.live_voice["peeks_per_minute"] == 5 and mc.live_voice["model"] == "llama-3.1-8b-instant", mc.live_voice)
ok(mc.live_voice["api_key"] == "lv-secret", "key from .env")
mc.save(); y = open("cfg31.yaml").read(); ok("live_voice:" in y and "lv-secret" not in y, y[-400:])
os.remove(".env31"); open("cfg31.yaml", "w").write(""); mc.load(); ok(mc.live_voice["api_key"] == "", "no key")

import server, ollama, live_voice as lv, cloud_stt
server.conv.client = ollama.Client()
from fastapi.testclient import TestClient

# ---- the rules ----
R = lv.rules
ok(R("So I was thinking that we could") == (False, "next", False), R("So I was thinking that we could"))
ok(R("What time is it?")[0] and R("What time is it?")[1] is None, "question")
ok(R("Turn off the lights.")[0] and R("Turn off the lights.")[1] is None, "command")
ok(R("Yes.")[0] and R("stop")[0], "short answers are done")
ok(not R("I went to the store, and")[0] and not R("Well, um...")[0], "open ends")
ok(R("Yesterday I finally fixed the antenna on the station.") == (True, "next", True), R("Yesterday I finally fixed the antenna on the station."))
ok(R("Hello. What time is it in Tokyo right now?") == (True, None, False) and R("Thanks.") == (True, None, False), "questions and short answers are surely done")
ok(not R("")[0], "empty")
ok(R("I really like it.")[0] and not R("I really like it")[0] and not R("We should go to the.")[0], "weak and strong ends")

# ---- peek: needs the cloud speech-to-text ----
mc.stt_cloud.update(enabled=False, api_key="")
def body(secs=2.0): return np.zeros(int(16000 * secs), dtype=np.float32).tobytes()
c = TestClient(server.app)
d = c.post("/api/live/peek", content=body(), headers={"Content-Type": "application/octet-stream"}).json()
ok(d.get("skip", "").startswith("needs the cloud"), d)
mc.stt_cloud.update(enabled=True, api_key="gsk_x", base_url="https://api.groq.com/openai/v1")
SAID = {"t": "So I was thinking that we could"}
CALLS = []
real_stt = cloud_stt.transcribe
def fake_stt(audio, prompt=None, lang="", quiet=False, timeout=None, peek=False):
    CALLS.append(dict(n=len(audio), quiet=quiet, timeout=timeout, peek=peek))
    if SAID["t"] is None: raise TimeoutError("slow")
    return SAID["t"]
cloud_stt.transcribe = fake_stt
d = c.post("/api/live/peek", content=body(0.1), headers={"Content-Type": "application/octet-stream"}).json()
ok(d == {"skip": "too short"}, d)
mc.live_voice["peeks_per_minute"] = 100
d = c.post("/api/live/peek?mode=listen&lang=en", content=body(3), headers={"Content-Type": "application/octet-stream"}).json()
ok(d["complete"] is False and d["cue"] in lv.CUES and d["id"] and CALLS[-1]["quiet"], (d, CALLS))
ok(CALLS[-1]["peek"] and CALLS[-1]["n"] == 48000, CALLS[-1])
c.post("/api/live/peek", content=body(25), headers={"Content-Type": "application/octet-stream"})
ok(CALLS[-1]["n"] == 16000 * 10, "only the last peek_seconds are sent")
pid_open = d["id"]
SAID["t"] = "What's the weather tomorrow?"
d = c.post("/api/live/peek", content=body(3), headers={"Content-Type": "application/octet-stream"}).json()
ok(d["complete"] is True and d["cue"] is None and d["unsure"] is False, d)
pid_done = d["id"]
mc.live_voice["backchannels"] = False
SAID["t"] = "So I was thinking that we could"
d = c.post("/api/live/peek", content=body(3), headers={"Content-Type": "application/octet-stream"}).json()
ok(d["complete"] is False and d["cue"] is None, "backchannels off on the server")
mc.live_voice["backchannels"] = True
# a failing peek: no cooldown for the real turns
cloud_stt.reset()
SAID["t"] = None
d = c.post("/api/live/peek", content=body(3), headers={"Content-Type": "application/octet-stream"}).json()
ok(d.get("skip", "").startswith("speech-to-text"), d)
ok(cloud_stt.usable(), "a failed peek must not switch the real turns to the local Whisper")

# ---- barge mode ----
for said, bc in (("Mm-hmm.", True), ("Okay, yeah.", True), ("", True), ("Uh-huh", True), ("uh,", True), ("Um...", True), ("Wait, stop.", False), ("Yeah, it did.", False), ("No, I meant tomorrow", False)):
    SAID["t"] = said
    d = c.post("/api/live/peek?mode=barge", content=body(1), headers={"Content-Type": "application/octet-stream"}).json()
    ok(d["backchannel"] is bc, (said, d))

# ---- rate cap ----
mc.live_voice["peeks_per_minute"] = 2; lv._calls.clear()
SAID["t"] = "hello there"
r = [c.post("/api/live/peek", content=body(1), headers={"Content-Type": "application/octet-stream"}).json() for _ in range(3)]
ok("id" in r[0] and "id" in r[1] and r[2] == {"skip": "rate"}, r)
mc.live_voice["peeks_per_minute"] = 100; lv._calls.clear()
mc.live_voice["enabled"] = False
ok(c.post("/api/live/peek", content=body(1), headers={"Content-Type": "application/octet-stream"}).json() == {"skip": "off"}, "off")
mc.live_voice["enabled"] = True

# ---- reuse of the peek text for the turn ----
ok(lv.take("nope", 48000) is None, "unknown id")
ok(lv.take(pid_done, 48000 + 16000 * 10) is None, "too much new audio")
TURNS = []
real_turn = server.conv.turn_job
def spy(text, speak, emit, cancel, audio=None, lang="", **kw):
    TURNS.append((text, audio is not None))
    emit({"type": "done", "user": text, "reply": "", "thinking": "", "tools": [], "rev": 0})
server.conv.turn_job = spy
SAID["t"] = "What's the weather tomorrow?"
d = c.post("/api/live/peek", content=body(3), headers={"Content-Type": "application/octet-stream"}).json()
CALLS.clear()
with c.stream("POST", "/talk/stream?lang=en&peek=" + d["id"], content=body(3.6), headers={"Content-Type": "application/octet-stream"}) as r:
    list(r.iter_lines())
ok(TURNS[-1] == ("What's the weather tomorrow?", False), TURNS)
with c.stream("POST", "/talk/stream?lang=en&peek=" + d["id"], content=body(3.6), headers={"Content-Type": "application/octet-stream"}) as r:
    list(r.iter_lines())
ok(TURNS[-1] == ("", True), "a peek id is used once")
with c.stream("POST", "/talk/stream?lang=en", content=body(2), headers={"Content-Type": "application/octet-stream"}) as r:
    list(r.iter_lines())
ok(TURNS[-1] == ("", True), "no peek: transcribed as before")
server.conv.turn_job = real_turn

# ---- the pause model ----
import urllib.request as U
SENT = []
class Resp(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): pass
def answer(content):
    def fake(req, timeout=None):
        SENT.append((req.full_url, dict(req.header_items()), json.loads(req.data), timeout))
        if isinstance(content, Exception): raise content
        return Resp(json.dumps({"choices": [{"message": {"content": content}}]}).encode())
    return fake
real_open = U.urlopen
mc.live_voice.update(model="llama-3.1-8b-instant", base_url="", api_key="", timeout_ms=1500)
U.urlopen = answer('{"done": false, "cue": "oh-wow"}')
ok(lv.decide("I got into the chess finals and", "Good luck!") == (False, "oh-wow", False), "model cue")
url, hdr, sent, to = SENT[-1]
ok(url == "https://api.groq.com/openai/v1/chat/completions" and hdr.get("Authorization") == "Bearer gsk_x" and to == 1.5, (url, hdr, to))
ok("Good luck!" in sent["messages"][1]["content"] and sent["model"] == "llama-3.1-8b-instant", sent)
U.urlopen = answer('Sure! {"done": true, "cue": "mm-hmm"}')
ok(lv.decide("Set a timer for ten minutes.") == (True, None, False), "done = no cue")
U.urlopen = answer('{"done": false, "cue": "applause"}')
ok(lv.decide("and then we went to") == (False, None, False), "unknown cue dropped")
U.urlopen = answer("no json here")
ok(lv.decide("and then we went to")[0] is False, "bad answer -> rules")
U.urlopen = answer(TimeoutError("slow"))
ok(lv.decide("What is this?") == (True, None, False), "failure -> rules")
mc.live_voice.update(base_url="https://other.example/v1", api_key="")
SENT.clear(); U.urlopen = answer('{"done": true, "cue": "none"}')
lv.decide("hello there friend.")
ok(not SENT, "another service needs its own key")
# a decision model (NVIDIA Nemotron 3.5 Decision): its own endpoint, the llm's key, probabilities
mc.llm.update(base_url="https://integrate.api.nvidia.com/v1", api_key="nvapi-x")
mc.live_voice.update(model="nvidia/nemotron-3.5-decision-8b", base_url="", api_key="", done_percent=60)
def decided(p, cue):
    return json.dumps({"model": "nvidia/nemotron-3.5-decision-8b", "answers": {
        "done": {"type": "noul", "noul": p, "probabilities": {"yes": p, "no": 1 - p}, "confidence": 0.9},
        "tone": {"type": "choice", "choice": cue, "probabilities": {cue: 0.7}, "confidence": 0.7}}, "usage": {}})
def answer_raw(raw):
    def fake(req, timeout=None):
        SENT.append((req.full_url, dict(req.header_items()), json.loads(req.data), timeout))
        if isinstance(raw, Exception): raise raw
        return Resp(raw.encode())
    return fake
SENT.clear(); U.urlopen = answer_raw(decided(0.2, "bad")); lv._last_tone.update(tone="", at=0)
ok(lv.decide("My laptop fell off the desk and", "Hi!") == (False, "oh-no", False), "decision: going on + cue")
url, hdr, sent, to = SENT[-1]
ok(url == "https://integrate.api.nvidia.com/v1/systemone" and hdr.get("Authorization") == "Bearer nvapi-x", (url, hdr))
ok(sent["model"] == "nvidia/nemotron-3.5-decision-8b" and "My laptop fell" in sent["state"] and "Hi!" in sent["state"], sent)
ok(sent["questions"]["done"]["type"] == "noul" and sent["questions"]["tone"]["type"] == "choice"
   and set(sent["questions"]["tone"]["criteria"]) == set(lv.TONES), sent["questions"])
U.urlopen = answer_raw(decided(0.2, "bad")); r = lv.decide("and the battery is dead too")
ok(r[1] in lv.NEUTRAL, ("the same strong sound is not said twice in a row", r))
lv._last_tone.update(tone="", at=0)
U.urlopen = answer_raw(decided(0.2, "good")); ok(lv.decide("we got a new sponsor and")[1] == "oh-wow", "good news")
U.urlopen = answer_raw(decided(0.2, "plan")); ok(lv.decide("first I will order the parts and")[1] in ("okay", "got-it"), "plan")
U.urlopen = answer_raw(json.dumps({"answers": {"done": {"noul": 0.2}, "tone": {"choice": "bad", "probabilities": {"bad": 0.2}}}}))
lv._last_tone.update(tone="", at=0); ok(lv.decide("and so")[1] in lv.NEUTRAL, "unsure tone -> neutral")
U.urlopen = answer_raw(decided(0.2, "none")); ok(lv.decide("hey so")[1] is None, "nothing to react to")
U.urlopen = answer_raw(decided(0.95, "mm-hmm")); ok(lv.decide("What's the weather tomorrow?") == (True, None, False), "decision: surely done")
lv._last_tone.update(tone="", at=0); U.urlopen = answer_raw(decided(0.7, "bad")); ok(lv.decide("and my screen broke.") == (True, "oh-no", True), "decision: probably done, sound first")
U.urlopen = answer_raw(decided(0.5, "none")); ok(lv.decide("so then we") == (False, None, False), "below the line, no sound")
mc.live_voice["done_percent"] = 40
U.urlopen = answer_raw(decided(0.5, "none")); ok(lv.decide("so then we")[0] is True, "the line is a setting")
U.urlopen = answer_raw(json.dumps({"answers": {"done": {"probabilities": {"yes": 0.1}}, "tone": {"choice": "story"}}}))
ok(lv.decide("and the other thing")[0] is False and lv.decide("and the other thing")[1] in lv.NEUTRAL, "probability from probabilities.yes")
U.urlopen = answer_raw(json.dumps({"error": {"message": "bad"}})); ok(lv.decide("What is this?") == (True, None, False), "odd answer -> rules")
U.urlopen = answer_raw(TimeoutError("slow")); ok(lv.decide("and then we went to")[0] is False, "failure -> rules")
# OpenRouter: same request on /decisions, its own key
mc.live_voice.update(model="perplexity/pplx-decider-flash-v1.3:free", base_url="https://openrouter.ai/api/v1", api_key="sk-or-x", done_percent=60)
SENT.clear(); U.urlopen = answer_raw(decided(0.3, "explaining"))
ok(lv.decide("so the way it works is")[1] in ("i-see", "right"), "openrouter decider")
ok(SENT[-1][0] == "https://openrouter.ai/api/v1/decisions" and SENT[-1][1].get("Authorization") == "Bearer sk-or-x", SENT[-1][:2])
U.urlopen = answer_raw(json.dumps({"answers": {"done": {"type": "refusal"}, "cue": {"type": "refusal"}}}))
ok(lv.decide("What is this?") == (True, None, False), "refusal -> rules")
U.urlopen = real_open
mc.live_voice.update(model="", base_url="", done_percent=60)

# ---- cloud speech-to-text: ElevenLabs Scribe for the turns, the API (Groq) for the peeks ----
cloud_stt.transcribe = real_stt
cloud_stt.reset()
HIT = []
def stt_server(fail=()):
    def fake(req, timeout=None):
        host = "eleven" if "elevenlabs" in req.full_url else "api"
        HIT.append((host, dict(req.header_items()), req.data))
        if host in fail:
            import urllib.error
            raise urllib.error.HTTPError(req.full_url, 429, "limit", {}, io.BytesIO(b"{}"))
        return Resp(json.dumps({"text": f"from {host}"}).encode())
    return fake
mc.elevenlabs["api_key"] = "xi-key"
mc.stt_cloud.update(provider="elevenlabs", elevenlabs_model="scribe_v2", language="en")
ok(mc.DEFAULTS["stt_cloud"]["elevenlabs_model"] == "scribe_v3", "the newer model is the default")
U.urlopen = stt_server()
ok(cloud_stt.transcribe(np.zeros(16000, dtype=np.float32)) == "from eleven", HIT)
host, hdr, data = HIT[-1]
ok(hdr.get("Xi-api-key") == "xi-key" and b'name="model_id"\r\n\r\nscribe_v2' in data and b'name="language_code"\r\n\r\nen' in data
   and b'tag_audio_events' in data, (hdr, data[:300]))
ok(cloud_stt.transcribe(np.zeros(16000, dtype=np.float32), quiet=True, peek=True) == "from api", "peeks use the API first")
# an account that cannot use scribe_v3 yet: scribe_v2, and the refusal is remembered
_ask = []
def _no_v3(req, timeout=None):
    import urllib.error
    _ask.append("v3" if b"scribe_v3" in req.data else "v2")
    if _ask[-1] == "v3":
        raise urllib.error.HTTPError(req.full_url, 400, "bad", {}, io.BytesIO(b'{"detail":{"status":"invalid_model_id"}}'))
    return Resp(json.dumps({"text": "from v2"}).encode())
mc.stt_cloud["elevenlabs_model"] = "scribe_v3"; U.urlopen = _no_v3
ok([cloud_stt.transcribe(np.zeros(16000, dtype=np.float32)) for _ in range(2)] == ["from v2"] * 2 and _ask == ["v3", "v2", "v2"], _ask)
mc.stt_cloud["elevenlabs_model"] = "scribe_v2"
U.urlopen = stt_server(fail=("eleven",))
ok(cloud_stt.transcribe(np.zeros(16000, dtype=np.float32)) == "from api", "ElevenLabs down -> the API")
HIT.clear(); U.urlopen = stt_server()
ok(cloud_stt.transcribe(np.zeros(16000, dtype=np.float32)) == "from api" and [h[0] for h in HIT] == ["api"], "ElevenLabs rests for a while")
cloud_stt.reset()
U.urlopen = stt_server(fail=("api",))
ok(cloud_stt.transcribe(np.zeros(16000, dtype=np.float32), quiet=True, peek=True) == "from eleven", "API down: the peek still gets an answer")
ok(cloud_stt._up(cloud_stt._s) and cloud_stt._up(cloud_stt._e), "quiet failures set no cooldown")
U.urlopen = stt_server(fail=("eleven", "api"))
try:
    cloud_stt.transcribe(np.zeros(16000, dtype=np.float32)); ok(False, "both down should raise")
except Exception:
    pass
ok(not cloud_stt.usable(), "both resting -> the local Whisper")
# live_voice's own speech-to-text for the checks (Groq), the turns on another service (OpenRouter)
cloud_stt.reset(); HIT.clear()
mc.stt_cloud.update(provider="openai", base_url="https://openrouter.ai/api/v1", api_key="sk-or-x", model="openai/whisper-large-v3-turbo")
mc.live_voice.update(stt_base_url="https://api.groq.com/openai/v1", stt_api_key="gsk_own", stt_model="whisper-large-v3-turbo")
def stt_hosts(req, timeout=None):
    HIT.append((req.full_url, dict(req.header_items()), req.data))
    return Resp(json.dumps({"text": "and then we"}).encode())
U.urlopen = stt_hosts
cloud_stt.transcribe = real_stt
mc.live_voice["peeks_per_minute"] = 100; lv._calls.clear()
d = c.post("/api/live/peek", content=body(2), headers={"Content-Type": "application/octet-stream"}).json()
ok(d["text"] == "and then we" and HIT[-1][0] == "https://api.groq.com/openai/v1/audio/transcriptions"
   and HIT[-1][1].get("Authorization") == "Bearer gsk_own" and b"whisper-large-v3-turbo" in HIT[-1][2], (d, HIT[-1][:2]))
ok(cloud_stt.transcribe(np.zeros(16000, dtype=np.float32)) == "and then we" and "openrouter.ai" in HIT[-1][0], "turns stay on stt_cloud")
mc.live_voice.update(stt_api_key="")
ok(lv.own_stt() is None and lv.stt_ready(), "another host and no key: back to stt_cloud")
mc.live_voice.update(stt_base_url="", stt_model="")
mc.stt_cloud.update(provider="elevenlabs", base_url="https://api.groq.com/openai/v1", api_key="gsk_x", model="whisper-large-v3-turbo")
cloud_stt.reset(); U.urlopen = real_open
ok(cloud_stt.status()["provider"] == "elevenlabs" and cloud_stt.status()["model"] == "scribe_v2", cloud_stt.status())
# no peek text for the turn when the turn has the better service
lv._remember("x", 1, True)
pid = list(lv._cache)[-1]
ok(lv.take(pid, 16000) is None, "elevenlabs: the turn is transcribed again")
mc.stt_cloud["provider"] = "openai"
pid = lv._remember("x", 16000, True); ok(lv.take(pid, 16000) == "x", "openai: reused")
mc.stt_cloud["api_key"] = ""; mc.stt_cloud["provider"] = "elevenlabs"
ok(lv.stt_ready(), "ElevenLabs alone is enough for the peeks")
mc.stt_cloud.update(api_key="gsk_x", provider="openai")
cloud_stt.transcribe = fake_stt

# ---- the listener sounds ----
def wav_with_silence(secs_quiet=0.4, secs_sound=0.3, rate=24000):
    q = np.zeros(int(rate * secs_quiet), dtype="<i2"); s = (np.sin(np.arange(int(rate * secs_sound)) / 5) * 8000).astype("<i2")
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes(np.concatenate([q, s, q]).tobytes())
    return b.getvalue()
SPOKEN = []
lv.backend.tts = lambda text: (SPOKEN.append(text), wav_with_silence())[1]
lv._clips.update(key=None, data=None)
d = c.get("/api/live/clips").json()
TAKES = sum(len(t) for t in lv.CUES.values())
ok(set(d["clips"]) == set(lv.CUES) and len(SPOKEN) == TAKES and "Mm-hmm." in SPOKEN and "Oh, dear." in SPOKEN, (list(d["clips"]), SPOKEN))
ok(all(isinstance(v, list) and len(v) == len(lv.CUES[k]) for k, v in d["clips"].items()), "every take is sent")
import base64
with wave.open(io.BytesIO(base64.b64decode(d["clips"]["mm-hmm"][0]))) as w:
    secs = w.getnframes() / w.getframerate()
ok(0.3 <= secs < 0.45, f"silence trimmed: {secs}")
SPOKEN.clear(); lv._clips.update(key=None, data=None)
c.get("/api/live/clips"); ok(not SPOKEN, "made once, then read from sound/live")
os.makedirs(os.path.join("sound", "live", "custom"), exist_ok=True)
open(os.path.join("sound", "live", "custom", "yeah.wav"), "wb").write(b"RIFFmine")
lv._clips.update(key=None, data=None)
ok([base64.b64decode(x) for x in c.get("/api/live/clips").json()["clips"]["yeah"]] == [b"RIFFmine"], "own recording wins")
mc.elevenlabs["voice_id"] = "other"
SPOKEN.clear(); c.get("/api/live/clips"); ok(len(SPOKEN) == TAKES - len(lv.CUES["yeah"]), "another voice: made again")
mc.live_voice["backchannels"] = False
ok(c.get("/api/live/clips").json()["clips"] == {}, "off: no sounds")
mc.live_voice["backchannels"] = True
ok(c.get("/api/live/status").json()["judge"] == "rules", "status")

# ---- the page has the parts ----
page = open("index.html").read()
for s in ("/api/live/peek", "/api/live/clips", "chk-live", "chk-bc", "&peek=", "softCommit", "duck(true)", "armThinking", "playbackRate"):
    ok(s in page, s)
shutil.rmtree(os.path.join("sound", "live"), ignore_errors=True)
print("live voice ok")
