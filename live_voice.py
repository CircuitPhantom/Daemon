"""Live voice for the web call: Daemon listens while you talk, not only after you stop.

At each short pause the page sends what it heard so far, and the server answers three questions:
  - are you done, or only thinking?  -> the page answers quickly, or waits longer instead of cutting you off
  - does a short listener sound fit here ("mm-hmm", "right", "oh wow")?  -> the page plays it at once
  - was the short sound you made over Daemon's voice a real interruption, or only "mm-hmm" / a cough?
    -> the reply goes on (it was only made quieter for a moment) instead of stopping

  POST /api/live/peek?mode=listen|barge&lang=     body: float32 16 kHz samples (the last 30 s are used)
       -> {"id", "text", "complete": bool, "cue": clip name or null}       (mode=listen)
       -> {"id", "text", "backchannel": bool}                               (mode=barge)
       -> {"skip": reason}  when it cannot answer: the page then simply waits for the usual silence
  GET  /api/live/clips  -> {"key", "clips": {name: base64 WAV}}   the listener sounds, in the voice of the replies

When the page finishes your turn right after a peek (you said nothing new), it sends the peek id with the recording
(/talk/stream?peek=ID) and the text of the peek is used: one speech-to-text call less, a faster answer.

Only the cloud speech-to-text is used for peeks (the local Whisper is too slow for this), only the last peek_seconds of
what you said are sent, and a failed or rate-limited peek never switches the real turns to another service. With
stt_cloud.provider: elevenlabs the peeks use the other API (Groq) and your turn is transcribed by ElevenLabs Scribe. config.yaml: live_voice (see model_config.py). The pauses are
judged by a model when live_voice.model is set, otherwise by simple rules:
  - a decision model (name has "decision" or "decider": nvidia/nemotron-3.5-decision-8b on NVIDIA, or
    perplexity/pplx-decider-flash-v1.3 on OpenRouter): one quick call to its decisions endpoint that gives the chance
    you are done (done_percent is the line) and picks the sound
  - any other name: a small chat model through /chat/completions (e.g. llama-3.1-8b-instant on Groq, stt_cloud's key) Your own recordings of the listener sounds can go in sound/live/custom/NAME.wav.
"""
import base64
import collections
import glob
import hashlib
import io
import json
import os
import re
import threading
import time
import types
import urllib.request
import uuid
import wave
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

import numpy as np
from fastapi import APIRouter, Body

import cloud_stt
import early
import live_camera
import live_stt
import model_config
import speaker
import voice_tone

backend = types.SimpleNamespace(last_reply=lambda: "", tts=None,           # set by server.py
                                think=lambda text, tone, frame: None, sees=lambda: True)       # starts the answer before it is known that you are done
router = APIRouter()

RATE = 16000
MAX_SAMPLES = RATE * 30
MIN_SAMPLES = int(RATE * 0.3)
CLIP_DIR = os.path.join("sound", "live")

# Listener sounds: name -> the ways the voice says it (each one is a separate recording; the page picks one, never the
# same twice in a row, and plays it a little faster or slower). The model and the rules only pick the name.
CUES = {
    "mm-hmm": ("Mm-hmm.", "Mhm.", "Mm-hm..."), "uh-huh": ("Uh-huh.", "Uh huh..."), "yeah": ("Yeah.", "Yeah...", "Yep."),
    "right": ("Right.", "Right, right."), "okay": ("Okay.", "Okay..."), "got-it": ("Got it.", "Sure."),
    "i-see": ("I see.", "Ah, I see.", "Ahh."), "oh": ("Oh?", "Huh.", "Really?"),
    "oh-wow": ("Oh, wow!", "Wow!", "No way!", "Nice!"), "oh-no": ("Oh no.", "Oh no!", "Oh, dear.", "Ouch."),
    "thinking": ("Hmm.", "Let me see.", "One sec.", "Hmm, okay."),       # when a tool runs before the answer
}
NEUTRAL = ("mm-hmm", "uh-huh", "yeah", "mm-hmm")       # what the rules use, in turn
LISTEN_CUES = [k for k in CUES if k != "thinking"]       # what may be said while you talk

# A pause after one of these words is a pause for thought, not the end of what you say (even when the transcript
# put a full stop there); after the WEAK ones only when there is no full stop.
OPEN_END = set("""a an the and but or so because since if when while although though unless until whether than as
of to for with from in on at by about into onto over under between after before that which whose whom my your his her
its our their these those every each very really just also plus yet uh um erm er gonna wanna gotta kinda sorta""".split())
WEAK_END = set("""i i'm im you we they he she it is are was were be been being am do does did have has had will would can
could should may might must shall let let's like maybe probably then this some any no not more most less who where""".split())
QUESTION_START = re.compile(r"^\W*(what|why|how|when|where|who|which|can|could|would|will|should|do|does|did|is|are|was|"
                            r"were|have|has|tell me|explain|give me|show me|find|play|turn|set|remind|open|call)\b", re.I)
BACKCHANNEL = re.compile(
    r"^\W*(?:(?:uh[- ]?huh|mhm+|mm+(?:[- ]?hmm+)?|hmm+|yeah|yes|yep|ok(?:ay)?|right|sure|i see|got it|cool|nice|wow|oh|"
    r"ah|uh|um+|erm?|hm|so|alright|true|exactly|totally|go on|thank you|thanks|evet|tamam|hı ?hı|anladım)\W*){1,3}$", re.I)

_side = ThreadPoolExecutor(2, thread_name_prefix="live")      # the voice check runs beside the judgement
_lock = threading.Lock()
_calls = collections.deque()                 # times of the last peeks (rate cap)
_cache = collections.OrderedDict()           # id -> {"text", "n", "at", "whole"}
_clips = {"key": None, "data": None}
_clip_lock = threading.Lock()
_warned = set()


def _cfg():
    return model_config.live_voice


def _warn_once(key, msg):
    if key not in _warned:
        _warned.add(key)
        print(f"[live] {msg}")


def own_stt():
    """live_voice's own speech-to-text for the checks: (base_url, api_key, model), or None = stt_cloud's."""
    c = _cfg()
    if not c["stt_base_url"]:
        return None
    key = c["stt_api_key"]
    if not key and urlparse(c["stt_base_url"]).netloc == urlparse(model_config.stt_cloud["base_url"]).netloc:
        key = model_config.stt_cloud["api_key"]
    return (c["stt_base_url"], key, c["stt_model"] or model_config.stt_cloud["model"]) if key else None


def stt_ready():
    return bool(own_stt()) or cloud_stt.api_ready() or cloud_stt.eleven_ready()


def _allow():
    now = time.time()
    with _lock:
        while _calls and now - _calls[0] > 60:
            _calls.popleft()
        if len(_calls) >= _cfg()["peeks_per_minute"]:
            return False
        _calls.append(now)
        return True


def _remember(text, n, whole):
    pid = uuid.uuid4().hex[:12]
    with _lock:
        _cache[pid] = {"text": text, "n": n, "at": time.time(), "whole": whole}
        while len(_cache) > 8:
            _cache.popitem(last=False)
    return pid


def take(pid, n_samples):
    """The text of peek `pid` for a recording of n_samples, if it still covers it (the rest is only silence), else None."""
    if not pid:
        return None
    with _lock:
        e = _cache.pop(pid, None)
    if not e or not e["whole"] or time.time() - e["at"] > 60:
        return None
    if model_config.stt_cloud["provider"] == "elevenlabs" and cloud_stt.api_ready():
        return None                         # the peek came from the quick service: your turn gets the better transcription
    if not (e["n"] <= n_samples <= e["n"] + RATE * 4):
        return None
    return e["text"]


def words(text):
    return re.findall(r"[\w']+", text.lower())


def rules(text):
    """(complete, cue, unsure) from the transcript alone. unsure: a finished statement in something longer ("...and my
    screen broke.") where a story often goes on: a listener sound, then a short wait before answering."""
    t = text.strip()
    w = words(t)
    if not w:
        return False, None, False
    last = w[-1]
    closed = t.endswith((".", "!", "?"))
    if t.endswith("?"):
        complete = True
    elif t.endswith(("...", "…", ",", "-", "—", ";", ":")) or last in OPEN_END or (last in WEAK_END and not closed):
        complete = False
    elif QUESTION_START.match(t):
        complete = True
    elif len(w) <= 3:
        complete = True                     # "yes", "stop", "thanks a lot"
    else:
        complete = closed
    last_sentence = re.split(r"(?<=[.!?])\s+", t)[-1]
    cue, unsure = None, False
    if not complete and len(w) >= 6 and not QUESTION_START.match(t):
        cue = "next"                        # the caller picks a neutral sound
    elif complete and t.endswith((".", "!")) and len(w) >= 6 and len(words(last_sentence)) >= 4 \
            and not QUESTION_START.match(last_sentence):
        cue, unsure = "next", True
    return complete, cue, unsure


PROMPT = """You listen to someone talking to their voice assistant. They just paused. Decide two things.
done: true if they have finished and expect the assistant to answer now; false if they are only pausing mid-thought
(an unfinished sentence, a list or a story that is clearly going on, "and...", "so...", thinking aloud).
cue: only when done is false and they are telling something longer (at least a sentence), the short sound an attentive
listener would make here, else "none". Pick from: {cues}.
Fit it to the content: "oh-wow" for surprising or exciting news, "oh-no" for something bad that happened to them,
"i-see" or "right" for an explanation, "mm-hmm" or "uh-huh" for a story going on, "okay" or "got-it" for instructions.
Never a cue after a question or a command.
Reply with JSON only: {{"done": true|false, "cue": "..."}}"""


def is_decision(model):
    """A decision model (NVIDIA Nemotron Decision, Perplexity Decider...): probabilities instead of text."""
    return bool(re.search(r"decision|decider", model or "", re.I))


def decision_path(base):
    """NVIDIA serves decision models on /systemone; OpenRouter and the others on /decisions."""
    return "/systemone" if "nvidia.com" in urlparse(base).netloc else "/decisions"


def _service():
    """(base_url, key) for the pause model. Empty base_url: the LLM's service for a decision model (NVIDIA), else the
    speech-to-text one (Groq). Empty key: the key of whichever of those two is the same service."""
    c = _cfg()
    default = model_config.llm["base_url"] if is_decision(c["model"]) else model_config.stt_cloud["base_url"]
    base = (c["base_url"] or default or "").rstrip("/")
    key = c["api_key"]
    if not key:
        host = urlparse(base).netloc
        for sect in (model_config.stt_cloud, model_config.llm):
            if sect.get("api_key") and urlparse(sect.get("base_url") or "").netloc == host:
                key = sect["api_key"]
                break
    return base, key


def _post(url, body, key, timeout):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST", headers={
        "Authorization": "Bearer " + key, "Content-Type": "application/json", "Accept": "application/json",
        "User-Agent": "daemon/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


# The decision model sorts what you said; the sound comes from that (a model asked "which sound?" picks "mm-hmm" nearly
# every time). Strong reactions are not repeated back to back: the second one in a row becomes a neutral sound.
TONES = {
    "bad": "something bad, sad, annoying or painful happened to them: an accident, something broke or was lost, a failure",
    "good": "good or exciting news: a success, a win, something they are proud or happy about",
    "surprising": "something surprising, strange or unexpected, but not clearly good or bad",
    "explaining": "explaining how something works, giving reasons or details",
    "plan": "a plan, steps, a list of things to do, or instructions",
    "story": "telling what happened or what they did, nothing emotional yet",
    "none": "a question, a command, a greeting or something short with nothing to react to",
}
TONE_CUES = {"bad": ("oh-no",), "good": ("oh-wow",), "surprising": ("oh",), "explaining": ("i-see", "right"),
             "plan": ("okay", "got-it"), "story": NEUTRAL, "none": ()}
_last_tone = {"tone": "", "at": 0.0}


def cue_for(tone):
    options = TONE_CUES.get(tone, NEUTRAL)
    if not options:
        return None
    strong = tone in ("bad", "good", "surprising")
    if strong and _last_tone["tone"] == tone and time.time() - _last_tone["at"] < 30:
        tone, options = "story", NEUTRAL                  # "oh no" once, then the story goes on
    _last_tone.update(tone=tone if strong else _last_tone["tone"], at=time.time() if strong else _last_tone["at"])
    _turn_cue[0] += 1
    return options[_turn_cue[0] % len(options)]


CUE_MEANING = {
    "none": "no sound: they asked a question or gave a command, said something short, or there is nothing to react to",
    "mm-hmm": "a story or explanation is going on", "uh-huh": "a story is going on", "yeah": "agreeing, casual",
    "right": "following an argument or explanation", "okay": "taking in instructions or a plan",
    "i-see": "understanding new information", "oh": "mild surprise", "oh-wow": "surprising, impressive or exciting news",
    "got-it": "noting a detail they will need", "oh-no": "something bad that happened to them",
}


def _decision_call(text, last_reply, base, key):
    """A decision model: POST {base}/systemone (NVIDIA) or {base}/decisions (OpenRouter), one forward pass, a probability
    per option. Same request on both: state + typed questions (noul = yes/no, choice)."""
    c = _cfg()
    state = (f'Assistant\'s last reply: "{last_reply[-300:]}"\n' if last_reply else "") + \
        f'The user is talking to their voice assistant and just paused. What they said so far: "{text[-600:]}"'
    body = {"model": c["model"], "state": state, "questions": {
        "done": {"type": "noul",
                 "instructions": "Has the user finished, so the assistant should answer now?",
                 "criteria": {"true": "finished: a complete question, request, command or answer",
                              "false": "only pausing mid-thought: an unfinished sentence, a list or story that is going on, thinking aloud"}},
        "tone": {"type": "choice",
                 "instructions": "What is the latest thing they said about? Judge the content, the last sentence first.",
                 "criteria": TONES},
    }}
    try:
        out = _post(base + decision_path(base), body, key, c["timeout_ms"] / 1000)
    except Exception as e:
        detail = str(e)
        if hasattr(e, "read"):
            try:
                detail += " " + e.read().decode("utf-8", "replace")[:400]
            except Exception:
                pass
        _warn_once("decision:" + type(e).__name__ + str(getattr(e, "code", "")),
                   f"the decision model failed ({type(e).__name__}: {detail}), using the rules")
        return None
    ans = out.get("answers") if isinstance(out, dict) else None
    if not isinstance(ans, dict):
        return None
    d = ans.get("done") if isinstance(ans.get("done"), dict) else {}
    p = d.get("noul")
    if not isinstance(p, (int, float)) or isinstance(p, bool):
        p = (d.get("probabilities") or {}).get("yes") if isinstance(d.get("probabilities"), dict) else None
    if not isinstance(p, (int, float)) or isinstance(p, bool):
        return None
    line = c["done_percent"] / 100
    done = p >= line
    unsure = done and p < min(0.97, line + 0.25)        # probably done, but a story may go on: sound first, then a short wait
    q = ans.get("tone") if isinstance(ans.get("tone"), dict) else {}
    tone = str(q.get("choice") or "")
    probs = q.get("probabilities") if isinstance(q.get("probabilities"), dict) else {}
    sure = probs.get(tone)
    if tone not in TONES or (isinstance(sure, (int, float)) and sure < 0.35):
        tone = "story"                                    # not clear: a neutral sound
    return done, cue_for(tone), unsure


def _model_call(text, last_reply):
    c = _cfg()
    base, key = _service()
    if not (c["model"] and base and key):
        return None
    if is_decision(c["model"]):
        return _decision_call(text, last_reply, base, key)
    ctx = f'The assistant said before: "{last_reply[-300:]}"\n' if last_reply else ""
    body = {"model": c["model"], "temperature": 0, "max_tokens": 30,
            "messages": [{"role": "system", "content": PROMPT.format(cues=", ".join(LISTEN_CUES))},
                         {"role": "user", "content": f'{ctx}What they said so far: "{text[-600:]}"'}]}
    try:
        out = _post(base + "/chat/completions", body, key, c["timeout_ms"] / 1000)["choices"][0]["message"]["content"] or ""
    except Exception as e:
        _warn_once("model:" + type(e).__name__, f"the pause model failed ({type(e).__name__}: {str(e)[:120]}), using the rules")
        return None
    m = re.search(r"\{.*\}", out, re.S)
    try:
        d = json.loads(m.group(0)) if m else None
    except ValueError:
        d = None
    if not isinstance(d, dict) or not isinstance(d.get("done"), bool):
        return None
    cue = str(d.get("cue") or "none").strip().lower().replace(" ", "-")
    return d["done"], (cue if cue in LISTEN_CUES else None), False


_turn_cue = [0]


def decide(text, last_reply=""):
    """(complete, cue name or None, unsure). The model when set up, else the rules. unsure: probably done, but the page
    plays the sound and waits a little longer before answering, in case the story goes on."""
    r = _model_call(text, last_reply)
    complete, cue, unsure = r if r is not None else rules(text)
    if not _cfg()["backchannels"] or (complete and not unsure):
        return complete, None, unsure
    if cue == "next":
        _turn_cue[0] += 1
        cue = NEUTRAL[_turn_cue[0] % len(NEUTRAL)]
    return complete, cue, unsure


def _maybe_done(text):
    """Worth starting the answer now? Everything except what is plainly unfinished (rules() wants a full stop too, which
    the realtime words often do not have yet)."""
    t, w = text.strip(), words(text)
    if not w or t.endswith(("...", "…", ",", "-", "—", ";", ":")) or w[-1] in OPEN_END:
        return False
    return rules(t)[0] or (w[-1] not in WEAK_END and len(w) >= 4)


def decide_early(text, last_reply="", tone="", frame=""):
    """decide(), and at the same time the model already starts on the answer (early.py)."""
    think = _cfg()["early"]
    started = think and _maybe_done(text)
    if started:
        backend.think(text, tone, frame)
    complete, cue, unsure = decide(text, last_reply)
    if not complete:
        early.drop()
    elif think and not started:
        backend.think(text, tone, frame)
    return complete, cue, unsure


def _float32(data):
    return np.frombuffer(data[: len(data) // 4 * 4], dtype=np.float32).copy()


@router.post("/api/live/judge")
def judge(body: dict = Body(...)):
    """The same decision as a peek, for words the page already has (realtime speech-to-text): no audio, no transcription."""
    if not _cfg()["enabled"]:
        return {"skip": "off"}
    text = str((body or {}).get("text") or "").strip()[-1500:]
    if not re.search(r"\w", text):
        return {"skip": "no words"}
    t0 = time.time()
    tone, voice = live_stt.tone_now(text), _side.submit(live_stt.who_now, text)
    complete, cue, unsure = decide_early(text, backend.last_reply() or "", tone, str((body or {}).get("frame") or ""))
    if voice.result()[0] == "other":                      # someone else talks: no sound, no answer
        early.drop()
        cue = None
    print(f"[live] pause: {text[-60:]!r} -> {('probably done' if unsure else 'done') if complete else 'going on'}{', ' + cue if cue else ''} "
          f"(realtime text, judged {time.time() - t0:.2f} s{live_stt.turn_now()})")
    return {"text": text, "complete": complete, "cue": cue, "unsure": unsure, "tone": tone}


@router.post("/api/live/peek")
def peek(mode: str = "listen", lang: str = "", frame: str = "", data: bytes = Body(..., media_type="application/octet-stream")):
    c = _cfg()
    if not c["enabled"]:
        return {"skip": "off"}
    if not stt_ready():
        return {"skip": "needs the cloud speech-to-text (stt_cloud)"}
    audio = _float32(data)
    n = int(audio.size)
    if n < MIN_SAMPLES:
        return {"skip": "too short"}
    if mode == "barge" and speaker.who(audio)[0] == "other" and voice_tone.judge(audio, "") != "whisper":
        return {"id": "", "text": "", "backchannel": True, "other": True}        # the TV does not cut Daemon off
    if not _allow():
        return {"skip": "rate"}
    window = min(MAX_SAMPLES, RATE * c["peek_seconds"])
    whole = n <= window
    t0 = time.time()
    try:
        tmo = max(1.0, c["timeout_ms"] / 1000 * 2)
        svc = own_stt()
        text = (cloud_stt.transcribe_with(svc, audio[-window:], lang=lang, timeout=tmo) if svc else
                cloud_stt.transcribe(audio[-window:], lang=lang, quiet=True, peek=True, timeout=tmo))
    except Exception as e:
        return {"skip": f"speech-to-text: {type(e).__name__}"}
    t1 = time.time()
    if mode == "barge":
        bc = not re.search(r"\w", text) or bool(BACKCHANNEL.match(text))
        print(f"[live] over the voice: {text!r} -> {'only a backchannel' if bc else 'interruption'} ({t1 - t0:.2f} s)")
        return {"id": _remember(text, n, whole), "text": text, "backchannel": bc}
    tone = voice_tone.judge(audio[-window:], text)
    # when the end of a long talk was judged alone, its words are not the whole turn: no answer is started
    complete, cue, unsure = decide_early(text, backend.last_reply() or "", tone, frame) if whole else decide(text, backend.last_reply() or "")
    print(f"[live] pause: {text[-60:]!r} -> {('probably done' if unsure else 'done') if complete else 'going on'}{', ' + cue if cue else ''} "
          f"(stt {t1 - t0:.2f} s, judged {time.time() - t1:.2f} s)")
    return {"id": _remember(text, n, whole), "text": text, "complete": complete, "cue": cue, "unsure": unsure, "tone": tone}


# ---------- the listener sounds ----------
def _voice_key():
    e, ed, t = model_config.elevenlabs, model_config.edge_tts, model_config.tts
    parts = [ed.get("primary"), ed.get("enabled"), ed.get("voice"), e.get("enabled"), e.get("voice_id"), e.get("model"),
             e.get("local_only"), bool(e.get("api_key")), t.get("voice"), t.get("lang")]
    return hashlib.sha1(repr(parts).encode()).hexdigest()[:10]


def _trim(wav_bytes, keep_ms=40):
    """Cut the silence before and after a short clip, so it plays the moment it is needed."""
    try:
        with wave.open(io.BytesIO(wav_bytes)) as w:
            ch, sw, rate = w.getnchannels(), w.getsampwidth(), w.getframerate()
            raw = w.readframes(w.getnframes())
        if sw != 2:
            return wav_bytes
        x = np.frombuffer(raw, dtype="<i2").reshape(-1, ch)
        loud = np.nonzero(np.abs(x).max(axis=1) > 500)[0]
        if not loud.size:
            return wav_bytes
        pad = int(rate * keep_ms / 1000)
        x = x[max(0, loud[0] - pad): loud[-1] + pad]
        out = io.BytesIO()
        with wave.open(out, "wb") as w:
            w.setnchannels(ch)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(x.tobytes())
        return out.getvalue()
    except Exception:
        return wav_bytes


def clips():
    key = _voice_key()
    with _clip_lock:
        if _clips["key"] == key and _clips["data"]:
            return {"key": key, "clips": _clips["data"]}
        folder = os.path.join(CLIP_DIR, key)
        os.makedirs(folder, exist_ok=True)
        data = {}
        for name, takes in CUES.items():
            custom = sorted(glob.glob(os.path.join(CLIP_DIR, "custom", name + ".wav")) +
                            glob.glob(os.path.join(CLIP_DIR, "custom", name + "-*.wav")))
            paths = custom or [os.path.join(folder, f"{name}-{i + 1}.wav") for i in range(len(takes))]
            for path, words_ in zip(paths, takes if not custom else [None] * len(paths)):
                if os.path.exists(path) or not backend.tts or words_ is None:
                    continue
                try:
                    wav_bytes = backend.tts(words_)
                except Exception as e:
                    print(f"[live] could not make the {name!r} sound ({words_!r}): {e}")
                    wav_bytes = None
                if wav_bytes:
                    with open(path, "wb") as f:
                        f.write(_trim(wav_bytes))
            found = []
            for path in paths:
                if os.path.exists(path):
                    with open(path, "rb") as f:
                        found.append(base64.b64encode(f.read()).decode())
            if found:
                data[name] = found
        _clips.update(key=key, data=data)
        return {"key": key, "clips": data}


@router.get("/api/live/clips")
def get_clips():
    if not (_cfg()["enabled"] and _cfg()["backchannels"]):
        return {"key": None, "clips": {}}
    return clips()


@router.get("/api/live/status")
def status():
    c = _cfg()
    return {"enabled": c["enabled"], "backchannels": c["backchannels"], "stt": stt_ready(),
            "judge": "model " + c["model"] if c["model"] else "rules",
            "camera": live_camera.on(), "camera_px": c["camera_px"], "sees": backend.sees(),
            "only_me": speaker.on()}
