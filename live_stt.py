"""Realtime speech-to-text for the web call: the words appear while you talk (ElevenLabs Scribe, straight from
ElevenLabs or through OpenRouter).

The page opens  /ws/live-stt  when a call starts and streams the microphone there while you speak (16 kHz, 16-bit PCM).
The server relays it to the realtime model and sends the transcript back as it grows. With it:
  - the pause checks (live_voice.py) judge the words already on hand instead of sending the audio again
  - your turn starts the moment you stop: the final text is ready, no speech-to-text wait
When it is not set up, not reachable or slow, the call works as before (the recording is transcribed when you stop).

Page -> server:  binary frames = audio of the current utterance
                 {"type": "start", "utt": n}    a new utterance begins (its audio follows)
                 {"type": "commit", "utt": n}   it ended: send me its final text
Server -> page:  {"type": "ready"} / {"type": "partial", "utt": n, "text": ...} / {"type": "final", "utt": n, "text": ..., "id": ...}
                 {"type": "error", "message": ...}
The final text is kept under its id for /talk/stream?final=ID (server.py), so the page does not upload the recording.

config.yaml (live_voice):
  realtime_service: elevenlabs                  # with elevenlabs.api_key, paid with its credits; the model below on the address below is
                                                # then the backup. "openrouter" = only that address
  realtime_model: elevenlabs/scribe-v3-live     # empty = off (openrouter)
  realtime_url: wss://openrouter.ai/api/alpha/realtime
  realtime_api_key: ''                          # empty = the key of a section that already uses openrouter.ai
Cost: OpenRouter counts the time a call is open (about $0.22 an hour), ElevenLabs the audio that is sent, so only while you talk.
A service that fails (credits used up, key, network) rests for a while and the other one is used.
"""
import asyncio
import base64
import collections
import json
import threading
import time
import uuid
from urllib.parse import urlencode, urlparse

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

import model_config
import control
import speaker
import voice_tone

router = APIRouter()
_finals = collections.OrderedDict()          # id -> (text, time, tone, whose voice, its id): the final text of an utterance, for /talk/stream?final=
_lock = threading.Lock()
SESSION_SECONDS = 25 * 60                    # OpenRouter ends a Scribe session after 30 minutes: start a new one before, between
                                             # two utterances (one that is running keeps its session)
ELEVEN_URL = "wss://api.elevenlabs.io/v1/speech-to-text/realtime"      # tests point this at a local fake
SMALL = ("commit_throttled", "input_error", "insufficient_audio_activity", "chunk_size_exceeded")     # about one message: the session goes on
IDLE_SECONDS = 8                             # ElevenLabs hangs up after 15 s without a message: a bit of silence is sent before that
REST = {"quota": 3600, "key": 600, "other": 60}      # seconds a service rests after a failure
REST_ALONE = {"quota": 60, "key": 60, "other": 3}    # ...when there is no other one
_down = {}                                   # (service, its address and key) -> until when it rests: new settings are tried at once
KEEP_BYTES = 32000 * 120                     # audio of the running utterance kept for a new session, when the old one breaks (2 min)


def _cfg():
    return model_config.live_voice


def _key():
    c = _cfg()
    if c.get("realtime_api_key"):
        return c["realtime_api_key"]
    host = urlparse(c.get("realtime_url") or "").netloc
    for sect in (c, model_config.stt_cloud, model_config.llm):     # the same service's key from another section
        base = sect.get("base_url") or ""
        if sect.get("api_key") and urlparse(base).netloc == host:
            return sect["api_key"]
    return ""


def services():
    """What is set up, the preferred one first: ["elevenlabs", "openrouter"]."""
    c, out = _cfg(), []
    if not c.get("enabled"):
        return out
    if c.get("realtime_service") == "elevenlabs" and model_config.elevenlabs["api_key"]:
        out.append("elevenlabs")
    if c.get("realtime_model") and c.get("realtime_url") and _key():
        out.append("openrouter")
    return out


def enabled():
    return bool(services())


def _id(service):
    return (service, ELEVEN_URL, model_config.elevenlabs["api_key"]) if service == "elevenlabs" else (service, _cfg().get("realtime_url"), _key())


def up_services():
    return [s for s in services() if _down.get(_id(s), 0) < time.time()]


def rest(service, kind, why):
    """The service failed: the other one is used for a while. Returns the other one, or ""."""
    secs = (REST if len(services()) > 1 else REST_ALONE)[kind]
    _down[_id(service)] = time.time() + secs
    other = next((s for s in up_services() if s != service), "")
    print(f"[live-stt] {service}: {why}; using {other or 'the recording'} for {secs} s")
    return other


def _kind(text):
    t = str(text).lower()
    return "quota" if "quota" in t or "credit" in t else "key" if any(w in t for w in ("auth", "401", "403", "terms", "permission", "api key")) else "other"


def eleven_model():
    """scribe_v3_live, or the Scribe model that is set for OpenRouter in ElevenLabs' spelling."""
    m = (_cfg().get("realtime_model") or "").split("/")[-1].split(":")[0].replace("-", "_")
    return m if m.startswith("scribe_") else "scribe_v3_live"


_relay = [None]                              # the call that is on


def tone_now(text):
    """How the words of the running utterance were said (voice_tone.py)."""
    r = _relay[0]
    return r.tone(text) if r is not None else ""


def turn_now():
    """", elevenlabs 87%": the model's own guess that you are done, for the log (live_voice.turn_guess), or ""."""
    r = _relay[0]
    return turn_text(r)


def turn_text(r):
    return f", elevenlabs {r.turn * 100:.0f}% done" if r is not None and isinstance(r.turn, (int, float)) else ""


def who_now(text):
    """("me" | "other" | "", id): whose voice the running utterance is (speaker.py)."""
    r = _relay[0]
    return r.who(text) if r is not None else ("", "")


def take(fid):
    """The final text kept under `fid` (used once), or None."""
    return (take_full(fid) or (None,))[0]


def take_full(fid):
    """(text, tone, who, id of the voice) kept under `fid` (used once), or None."""
    with _lock:
        e = _finals.pop(fid or "", None)
    if not e or time.time() - e[1] > 120:
        return None
    return e[0], *e[2:]


def _keep(text, tone="", who="", vid=""):
    fid = uuid.uuid4().hex[:12]
    with _lock:
        _finals[fid] = (text, time.time(), tone, who, vid)
        while len(_finals) > 16:
            _finals.popitem(last=False)
    return fid


def upstream_url(service="openrouter"):
    c = _cfg()
    lang = (model_config.stt_cloud.get("language") or "en").strip() or "en"
    if service == "elevenlabs":
        return ELEVEN_URL + "?" + urlencode({"model_id": eleven_model(), "language_code": lang, "audio_format": "pcm_16000",
                                             **({"commit_strategy": "turn_prediction", "end_of_turn_threshold": 0.95} if c.get("turn_guess")
                                                and eleven_model() == "scribe_v3_live" else {"commit_strategy": "manual"})})
    q = {"model": c["realtime_model"], "language_code": lang, "audio_format": "pcm_16000", "commit_strategy": "manual"}
    return c["realtime_url"] + ("&" if "?" in c["realtime_url"] else "?") + urlencode(q)


async def _connect(service="openrouter"):
    import websockets
    url = upstream_url(service)
    head = {"xi-api-key": model_config.elevenlabs["api_key"]} if service == "elevenlabs" else {"Authorization": "Bearer " + _key()}
    try:
        return await asyncio.wait_for(websockets.connect(url, max_size=2**22, additional_headers=head), 10)
    except TypeError:                                            # websockets < 14 calls it extra_headers
        return await asyncio.wait_for(websockets.connect(url, max_size=2**22, extra_headers=head), 10)


class Relay:
    """One call: the page's socket and the session with the realtime model (opened again when it ends)."""

    def __init__(self, page):
        self.page = page
        self.up = None
        self.up_task = None
        self.opened = 0.0
        self.service, self.sent_at, self.told = "", 0.0, False
        self.turn, self.open_words = None, False    # the model's own guess that you are done (turn_guess); words not committed yet
        self.guesses = False                        # this session ends utterances by itself (turn_guess)
        self.utt = 0
        self.waiting = collections.deque()          # utterances whose final text is due, oldest first
        self.text = collections.defaultdict(str)   # committed text so far per utterance (a long one can come in pieces)
        self.pieces = 0                             # how many such pieces: their audio is not kept
        self.lock = asyncio.Lock()
        self.began = 0.0
        self.talking = False                        # an utterance is running
        self.kept, self.kept_bytes, self.whole = [], 0, True      # its audio that no committed text covers yet

        self.hands, self.hands_utt = False, None    # may these words control the laptop? (the page's calls)
        self.toned = (None, "")                     # the words judged last and their tone
        self.whose, self.who_lock = (None, ("", "")), threading.Lock()

    def heard(self):
        import numpy as np
        pcm = b"".join(list(self.kept))
        return np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype="<i2").astype(np.float32) / 32768

    def tone(self, text, final=False):
        """The same words always get the same tone: the answer that was started early counts on it."""
        said = voice_tone.re.findall(r"[\w']+", (text or "").lower())
        if self.toned[0] != said:
            self.toned = (said, voice_tone.judge(self.heard(), text) if self.whole and not self.pieces else "")
        if final and self.whole and not self.pieces:
            voice_tone.learn(self.heard(), text)
        return self.toned[1]

    def who(self, text):
        """Takes a moment (not on the event loop). The same words are only looked at once."""
        if not speaker.on():
            return "", ""
        said = voice_tone.re.findall(r"[\w']+", (text or "").lower())
        with self.who_lock:
            if self.whose[0] != said:
                sound = self.heard()
                got = speaker.who(sound)
                if got[0] == "other" and self.tone(text) == "whisper":      # a whisper sounds like nobody
                    got = ("", "")
                self.whose = (said, got)
            return self.whose[1]

    def told_hands(self, text):
        """Control mode works while you talk: it gets the words as they come (control.py)."""
        if self.hands and control.control.on and self.talking:
            control.control.hear(text, first=self.hands_utt != self.utt, who=self.who if speaker.on() else None)
            self.hands_utt = self.utt

    async def send_page(self, msg):
        try:
            await self.page.send_text(json.dumps(msg))
        except Exception:
            pass

    def begin(self, utt):
        """A new utterance starts."""
        self.utt, self.talking, self.began = utt, True, time.time()
        self.text.pop(utt, None)
        self.kept, self.kept_bytes, self.whole = [], 0, True
        self.pieces, self.toned = 0, (None, "")
        self.turn, self.open_words = None, False
        self.whose = (None, ("", ""))

    def _keep(self, pcm):
        self.kept.append(pcm)
        self.kept_bytes += len(pcm)
        while self.kept_bytes > KEEP_BYTES:
            self.kept_bytes -= len(self.kept.pop(0))
            self.whole = False                      # a new session could no longer hear all of it

    async def ensure_up(self):
        async with self.lock:
            if self.up is not None and (self.talking and self.kept or time.time() - self.opened < SESSION_SECONDS):
                return True
            await self.close_up()
            why = ""
            for s in up_services():
                try:
                    guesses = s == "elevenlabs" and "turn_prediction" in upstream_url(s)
                    self.up, self.service, self.guesses = await _connect(s), s, guesses
                    break
                except Exception as e:
                    code = getattr(getattr(e, "response", None), "status_code", "") or getattr(e, "status_code", "")
                    why = f"{type(e).__name__} {code}".strip()
                    rest(s, _kind(f"{code} {e}"), f"could not connect ({why}: {str(e)[:120]})")
            if self.up is None:
                if why or not self.told:                            # said once, not for every bit of audio while it rests
                    self.told = True
                    await self.send_page({"type": "error", "message": f"realtime speech-to-text unavailable ({why or 'resting after a failure'})"})
                return False
            self.told = False
            self.opened = self.sent_at = time.time()
            if self.service == "elevenlabs":
                asyncio.create_task(self.stay_open(self.up))
            self.up_task = asyncio.create_task(self.from_up(self.up))
            if self.talking and self.kept:            # the old session broke while you were talking: say it all again to the new one
                print("[live-stt] new session in the middle of an utterance: sending its audio again")
                data = b"".join(self.kept)
                for i in range(0, len(data), 32000):
                    await self._send(data[i:i + 32000])
            return True

    async def stay_open(self, up):
        """ElevenLabs hangs up when nothing comes for 15 s. Between your sentences a tenth of a second of silence keeps it open."""
        while self.up is up:
            await asyncio.sleep(1)
            if self.up is up and not self.talking and time.time() - self.sent_at > IDLE_SECONDS:
                try:
                    await self._send(bytes(3200))
                except Exception:
                    return

    async def _send(self, pcm, commit=False):
        self.sent_at = time.time()
        await self.up.send(json.dumps({"message_type": "input_audio_chunk", "audio_base_64": base64.b64encode(pcm).decode(),
                                       **({"commit": True} if commit else {})}))

    async def close_up(self):
        up, self.up = self.up, None
        if up is not None:
            try:
                await up.close()
            except Exception:
                pass

    async def from_up(self, up):
        service = self.service
        try:
            async for raw in up:
                try:
                    m = json.loads(raw)
                except ValueError:
                    continue
                kind = m.get("message_type", "")
                if kind == "session_started":
                    await self.send_page({"type": "ready"})
                elif kind == "partial_transcript":
                    if not self.talking and not m.get("text"):
                        continue                                    # the silence that keeps the session open
                    if m.get("turn_probability") is not None:
                        self.turn = m["turn_probability"]
                    self.open_words = bool((m.get("text") or "").strip())
                    self.told_hands((self.text[self.utt] + " " + (m.get("text") or "")).strip())
                    await self.send_page({"type": "partial", "utt": self.utt,
                                          "text": (self.text[self.utt] + " " + (m.get("text") or "")).strip()})
                elif kind.startswith("committed_transcript"):
                    if kind != "committed_transcript":
                        continue                                    # the same text again with timestamps
                    self.open_words = False
                    if not self.waiting and not (m.get("text") or "").strip():
                        continue
                    if not self.waiting:                            # the model commits long speech by itself: only a part of it
                        self.text[self.utt] = (self.text[self.utt] + " " + (m.get("text") or "")).strip()
                        self.pieces += 1
                        self.kept, self.kept_bytes = self.kept[-10:], sum(map(len, self.kept[-10:]))
                        await self.send_page({"type": "partial", "utt": self.utt, "text": self.text[self.utt]})
                        continue
                    utt = self.waiting.popleft()
                    await self.final(utt, m.get("text") or "")
                elif (kind in ("error", "rate_limited", "warning", "unaccepted_terms", "queue_overflow", "resource_exhausted", *SMALL)
                      or kind.lower().endswith(("error", "_exceeded")) or "error" in m):
                    msg = m.get("error") or m.get("message") or m.get("warning") or kind
                    print(f"[live-stt] {kind}: {str(msg)[:200]}")
                    if kind == "warning":
                        continue
                    if kind in SMALL:
                        if self.waiting:
                            utt = self.waiting.popleft()
                            if self.text.get(utt):                  # nothing new since the part that is already there
                                await self.final(utt, "")
                            else:
                                await self.send_page({"type": "error", "message": str(msg)[:200]})
                        continue
                    # a new session (on the other service, if there is one) gets the audio of a running utterance again;
                    # for one that just ended the recording is used
                    other = "" if kind == "session_time_limit_exceeded" else rest(service, _kind(f"{kind} {msg}"), kind)
                    if self.waiting or not other:
                        self.waiting.clear()
                        await self.send_page({"type": "error", "message": str(msg)[:200]})
                    await up.close()
                    break
        except Exception as e:
            print(f"[live-stt] the session ended ({type(e).__name__})")
        finally:
            if self.up is up:
                self.up = None                                      # the next audio opens a new session
                if self.waiting:                                    # these texts will never come: the recording is used
                    self.waiting.clear()
                    await self.send_page({"type": "error", "message": "the realtime session was lost"})

    async def final(self, utt, more):
        text = (self.text.pop(utt, "") + " " + more).strip()
        who = await asyncio.to_thread(self.who, text) if text else ("", "")
        tone = self.tone(text, final=who[0] != "other")
        await self.send_page({"type": "final", "utt": utt, "text": text, "id": _keep(text, tone, *who)})

    async def audio(self, pcm):
        if not await self.ensure_up():
            self.whole = False
            return
        if self.talking:
            self._keep(pcm)
        try:
            await self._send(pcm)
        except Exception:
            self.up = None                          # kept: the next audio opens a new session and sends it again

    async def commit(self, utt):
        if self.up is None and self.talking and self.kept and self.whole:
            await self.ensure_up()                  # it broke at the very end
        self.talking = False
        broken = not self.whole and self.opened > self.began
        if self.up is None or broken:
            await self.send_page({"type": "error", "message": "no realtime session for this utterance"})
            return
        if self.guesses and self.pieces and not self.open_words and self.text.get(utt):      # the model already ended it by itself
            await self.final(utt, "")
            return
        self.waiting.append(utt)
        try:
            await self._send(bytes(3200), commit=True)               # the commit needs an audio chunk to ride on
        except Exception:
            self.up = None
            await self.send_page({"type": "error", "message": "the realtime session was lost"})


@router.websocket("/ws/live-stt")
async def live_stt_socket(ws: WebSocket):
    await ws.accept()
    if not enabled():
        await ws.send_text(json.dumps({"type": "error", "message": "realtime speech-to-text is not set up (live_voice.realtime_service)"}))
        await ws.close()
        return
    r = _relay[0] = Relay(ws)
    r.hands = True
    await r.ensure_up()
    try:
        while True:
            m = await ws.receive()
            if m.get("type") == "websocket.disconnect":
                break
            if m.get("bytes"):
                if len(m["bytes"]) <= 64000:                         # at most 2 s of audio in one frame
                    await r.audio(m["bytes"])
                continue
            try:
                msg = json.loads(m.get("text") or "{}")
            except ValueError:
                continue
            if msg.get("type") == "start":
                r.begin(int(msg.get("utt") or 0))
            elif msg.get("type") == "commit":
                await r.commit(int(msg.get("utt") or r.utt))
    except WebSocketDisconnect:
        pass
    finally:
        if _relay[0] is r:
            _relay[0] = None
        await r.close_up()


@router.get("/api/live/stt")
def realtime_status():
    s = (up_services() or services() or [""])[0]
    return {"realtime": bool(s), "service": s, "model": eleven_model() if s == "elevenlabs" else _cfg().get("realtime_model") or ""}
