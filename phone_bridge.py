"""Phone calls you can talk in: Twilio Media Streams <-> Whisper, the model and Kokoro.

Daemon rings you (a [CALL] task) or you ring your Twilio number. Once you pick up, what you say is
transcribed with the same Whisper model as the web UI, answered by the active chat (tools work),
and the reply is spoken with Kokoro. Talking over the reply interrupts it.

This runs as its own small web app on its own port (phone.port, default 8001) and serves nothing
but /phone/*. Only that port is meant to be reachable from the internet, never the dashboard:

    tailscale funnel --bg --https=8443 8001       -> https://<machine>.<tailnet>.ts.net:8443
    config.yaml:  phone: {enabled: true, public_url: "https://<machine>.<tailnet>.ts.net:8443"}

To call Daemon yourself, set your Twilio number's "A call comes in" webhook (HTTP POST) to
<public_url>/phone/incoming. Daemon-initiated calls need no webhook.

Live (phone.live, with live_voice.realtime_model set): your words go to the realtime speech-to-text while you talk
(live_stt.py), so the answer starts without waiting for a transcription, and at each short pause the words so far are
judged (live_voice.py): the end of what you said is answered sooner, a pause for thought gets more time.

Safety: the webhook must carry a valid Twilio signature and come from twilio_to; the audio socket
needs a one-time token that only Daemon's own TwiML contains; one call at a time; every call has a
time limit and hangs up after a stretch of silence.
"""
import asyncio
import base64
import hashlib
import hmac
import io
import json
import queue
import random
import re
import secrets
import threading
import time
import types
import wave
from xml.sax.saxutils import escape

import numpy as np
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import Response

import announce
import live_stt
import live_voice
import eleven_stream
import model_config
import voice_tone
import wakeword

TOKEN_TTL = 120            # seconds a call token stays valid
BARGE_SECONDS = 0.3        # how long you must talk over the reply to interrupt it
FRAME_MS = 20
# Hanging up: only when the goodbye is the whole message or its last sentence ("ok thanks, bye"), not when the word is
# somewhere in a question ("how do I say goodbye in German", "that's all I know, can you explain it").
_POLITE = r"(?:(?:ok(?:ay)?|alright|all right|great|good|perfect|cool|thanks(?: a lot| so much)?|thank you(?: so much| very much)?|well|so|and|no|" \
          r"yes|tamam|teşekkürler|sağ ?ol)[\s,.!]+)*"
BYE = re.compile(r"(?:^|[.!?…]\s+|,\s*)" + _POLITE +
                 r"(?:(?:good ?)?bye(?:[\s,-]*bye)?(?: for now| now| then)?|see you(?: later| soon| tomorrow)?|"
                 r"(?:you can |please |just )*hang up(?: now)?|(?:i think )?(?:that'?s|that is|that will be|that'?ll be) all(?: for (?:now|today))?|"
                 r"görüşürüz|hoşça ?kal|güle güle|(?:telefonu )?kapat(?:abilirsin)?)"
                 r"(?:[\s,]+(?:daemon|thanks|thank you|please|then))*[\s.!…]*$", re.I)
NOISE = {"you", "thank you", "thanks for watching", "thanks"}     # what Whisper invents from line noise

# server.py fills these in so this module never imports the server:
#   turn(text, speak, emit, cancel)   one chat turn, same as the web UI
#   transcribe(audio16k)              Whisper
#   speak(text) -> wav bytes or None  Kokoro
backend = types.SimpleNamespace(turn=None, transcribe=None, speak=None, heard=None, news=None, hang_up=None)

_tokens = {}
_tok_lock = threading.Lock()
_busy = threading.Lock()       # one call at a time
state = {"server": False, "calls": 0, "last": ""}
_current = {"call": None}


# ═══════════════════════════════════════════════════
#  Audio: G.711 mu-law <-> float, resampling (numpy only, audioop is gone in Python 3.13)
# ═══════════════════════════════════════════════════
def mulaw_decode(data):
    u = (~np.frombuffer(data, dtype=np.uint8)).astype(np.int32) & 0xFF
    mag = ((((u & 0x0F) << 3) + 0x84) << ((u >> 4) & 7)) - 0x84
    return (np.where(u & 0x80, -mag, mag) / 32768.0).astype(np.float32)


def mulaw_encode(x):
    pcm = np.clip(np.asarray(x, dtype=np.float64) * 32768.0, -32768, 32767).astype(np.int32)
    sign = np.where(pcm < 0, 0x80, 0)
    biased = np.minimum(np.abs(pcm), 32635) + 0x84
    exp = np.floor(np.log2(biased >> 7)).astype(np.int32)
    mant = (biased >> (exp + 3)) & 0x0F
    return ((~(sign | (exp << 4) | mant)) & 0xFF).astype(np.uint8).tobytes()


def resample(x, src, dst):
    if src == dst or len(x) == 0:
        return x.astype(np.float32)
    if src > dst and src % dst == 0:                # whole-number step down: average, which also low-passes
        k = src // dst
        n = len(x) // k * k
        return x[:n].reshape(-1, k).mean(axis=1).astype(np.float32)
    n = max(1, int(round(len(x) * dst / src)))
    return np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)


def wav_to_mulaw(wav):
    """PCM16 WAV bytes -> (mu-law bytes at 8 kHz, seconds)."""
    with wave.open(io.BytesIO(wav), "rb") as w:
        rate, ch, raw = w.getframerate(), w.getnchannels(), w.readframes(w.getnframes())
    x = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    x = resample(x, rate, 8000)
    return mulaw_encode(x), len(x) / 8000.0


# ═══════════════════════════════════════════════════
#  Tokens, signatures, TwiML
# ═══════════════════════════════════════════════════
def _cfg():
    p = model_config.phone_cfg
    try:
        port = int(p.get("port"))
    except (TypeError, ValueError):
        port = 8001
    return {
        "enabled": bool(p.get("enabled")),
        "url": str(p.get("public_url") or "").strip().rstrip("/"),
        "port": port,
        "max_s": 60 * max(1, int(p.get("max_minutes") or 10)),
        "silence_s": max(10, int(p.get("silence_seconds") or 30)),
        "level": float(p.get("speech_level") or 0.02),
        "mult": float(p.get("noise_mult") or 4.0),
        "min_speech": int(p.get("min_speech_ms") or 120) / 1000,
        "barge": int(p.get("barge_ms") or 500) / 1000,
        "answer_wait": int(p.get("answer_wait_ms") or 2500) / 1000,
        "live": bool(p.get("live", True)),
        "cues": bool(p.get("cues", True)),
        "max_talk": max(10, int(p.get("max_talk_seconds") or 120)),
    }


def available():
    """True when a conversation call can be placed: bridge on, public address set, Twilio set up."""
    import twilio_call
    c = _cfg()
    return bool(c["enabled"] and c["url"].startswith("https://") and state["server"] and twilio_call.configured())


def issue_token(greeting="", notice="", wait=False):
    tok = secrets.token_urlsafe(24)
    now = time.time()
    with _tok_lock:
        for k in [k for k, v in _tokens.items() if v["exp"] < now]:
            del _tokens[k]
        _tokens[tok] = {"exp": now + TOKEN_TTL, "greeting": greeting, "notice": notice, "wait": wait}
    return tok


def take_token(tok):
    """Single use: a token works once."""
    with _tok_lock:
        v = _tokens.pop(str(tok or ""), None)
    return v if v and v["exp"] >= time.time() else None


def stream_twiml(greeting="", notice="", wait=True):
    """TwiML that connects the call's audio to /phone/stream. wait: Daemon rang you, so give you time to put the phone to your ear."""
    c = _cfg()
    ws = "wss://" + c["url"][len("https://"):] + "/phone/stream"
    tok = issue_token(greeting, notice, wait)
    q = lambda s: escape(s, {'"': "&quot;"})
    return (f'<Response><Connect><Stream url="{q(ws)}">'
            f'<Parameter name="token" value="{q(tok)}"/></Stream></Connect></Response>')


def twilio_signature(url, params, auth_token):
    data = url + "".join(k + str(params[k]) for k in sorted(params))
    mac = hmac.new(auth_token.encode(), data.encode(), hashlib.sha1).digest()
    return base64.b64encode(mac).decode()


def valid_signature(url, params, signature, auth_token):
    if not (signature and auth_token):
        return False
    return hmac.compare_digest(twilio_signature(url, params, auth_token), signature)


# ═══════════════════════════════════════════════════
#  Realtime speech-to-text for a call (live_stt.Relay, as for the web page)
# ═══════════════════════════════════════════════════
JUDGE_AT = 0.3             # seconds of quiet before the words so far are judged
END_DONE, END_UNSURE, END_GOING_ON = 0.5, 1.3, 1.8     # silence that ends your turn after the judgement


class PhoneLive:
    """Streams the caller's utterances to the realtime model; the relay's messages come back to send_text()."""

    def __init__(self, call, loop):
        self.call = call
        self.ready = False
        self.q = asyncio.Queue()
        self.relay = live_stt.Relay(self)
        self.task = loop.create_task(self.run())

    async def send_text(self, s):
        try:
            m = json.loads(s)
        except ValueError:
            return
        c, kind = self.call, m.get("type")
        if kind == "ready":
            self.ready = True
        elif kind == "partial" and m.get("utt") == c.rt_utt:
            c.rt_partial = m.get("text") or ""
        elif kind == "final":
            box = c.rt_box(m.get("utt"))
            box[1] = m.get("text") or ""
            box[0].set()
        elif kind == "error":
            print("[phone] realtime speech-to-text:", m.get("message"))
            for box in list(c.rt_final.values()):            # anyone waiting for words falls back to the recording
                box[0].set()

    async def run(self):
        try:
            await self.relay.ensure_up()
            while True:
                kind, val = await self.q.get()
                if kind == "stop":
                    break
                if kind == "start":
                    self.relay.begin(val)
                elif kind == "audio":
                    await self.relay.audio(val)
                elif kind == "commit":
                    await self.relay.commit(val)
        except Exception as e:
            print("[phone] realtime speech-to-text stopped:", e)
        finally:
            await self.relay.close_up()

    def put(self, kind, val=None):          # from the event loop (on_media): kept in order by the queue
        self.q.put_nowait((kind, val))


def _pcm16(frames):
    x = np.concatenate(frames) if len(frames) > 1 else frames[0]
    return (np.clip(x, -1, 1) * 32767).astype("<i2").tobytes()


# ═══════════════════════════════════════════════════
#  One call
# ═══════════════════════════════════════════════════
class Call:
    def __init__(self, ws, loop, info):
        c = _cfg()
        self.ws, self.loop, self.info = ws, loop, info
        self.sid = ""
        self.max_s, self.silence_s = c["max_s"], c["silence_s"]
        self.vad = wakeword.Segmenter(c["level"], c["mult"], c["min_speech"])
        self.vad.max_utterance = c["max_talk"]
        self.barge_s = c["barge"]
        self.answer_wait = c["answer_wait"]
        self.over_reply = False                     # the utterance that is running began over the reply and has not stopped it
        self.utterances = queue.Queue()
        self.cancel = threading.Event()
        self.speaking_until = 0.0
        self.talk_since = None
        self.notice = info.get("notice") or ""
        self.end_after = False
        self.closed = False
        self.started = time.monotonic()
        self.last_active = time.monotonic()
        self.turn_running = False
        self.reset_marks()
        self.live = PhoneLive(self, loop) if c["live"] and live_stt.enabled() else None
        self.toned = (None, "")                     # the words judged last and how they were said
        self.rt_utt, self.rt_partial, self.rt_final, self.rt_buf = 0, "", {}, []
        self.pause_no, self.judged_no, self.was_quiet = 0, -1, False
        self.cues = {}                              # listener sounds as mu-law, filled in the background
        self.last_cue, self.last_take = 0.0, None
        if c["cues"] and live_voice._cfg()["enabled"] and live_voice._cfg()["backchannels"]:
            threading.Thread(target=self.load_cues, daemon=True, name="phone-cues").start()

    def rt_box(self, utt):
        return self.rt_final.setdefault(utt, [threading.Event(), None])

    # -- sending audio to the caller (thread-safe) --
    def _send(self, obj):
        if self.closed:
            return
        fut = asyncio.run_coroutine_threadsafe(self.ws.send_text(json.dumps(obj)), self.loop)
        try:
            fut.result(timeout=10)
        except Exception:
            self.closed = True

    def play_wav(self, wav):
        if not wav or self.closed:
            return
        return self.play_mulaw(*wav_to_mulaw(wav))

    def play_pcm(self, pcm, rate):
        """A bit of a streamed sentence (16-bit mono)."""
        if not pcm or self.closed:
            return 0.0
        x = resample(np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0, rate, 8000)
        return self.play_mulaw(mulaw_encode(x), len(x) / 8000.0) or 0.0

    def play_mulaw(self, ulaw, secs):
        for i in range(0, len(ulaw), 4000):          # 0.5 s per message
            self._send({"event": "media", "streamSid": self.sid,
                        "media": {"payload": base64.b64encode(ulaw[i:i + 4000]).decode()}})
        self.speaking_until = max(self.speaking_until, time.monotonic()) + secs
        self.last_active = time.monotonic()
        return secs

    def say(self, text):
        self.cancel = cancel = threading.Event()             # you may start talking over the greeting
        rest = [p for p in re.split(r"(?<=[.!?…])\s+", text.strip()) if p]
        if eleven_stream.usable():
            live = eleven_stream.Stream()                    # the first words come at once, however long the text is
            try:
                while rest and not cancel.is_set():
                    for pcm in live.say(rest[0], cancel):
                        if cancel.is_set():
                            return
                        self.play_pcm(pcm, eleven_stream.RATE)
                    rest.pop(0)
                for pcm in live.finish(cancel):
                    self.play_pcm(pcm, eleven_stream.RATE)
                return
            except eleven_stream.StreamError:
                text = " ".join(rest)
            finally:
                live.close()
        try:
            self.play_wav(backend.speak(text))
        except Exception as e:
            print("[phone] could not speak:", e)

    # -- listener sounds: "mm-hmm" while you talk, "hmm, let me see" when the answer takes a while --
    def load_cues(self):
        try:
            for name, takes in live_voice.clips()["clips"].items():
                self.cues[name] = [wav_to_mulaw(base64.b64decode(t)) for t in takes]
        except Exception as e:
            print("[phone] no listener sounds:", e)

    def play_cue(self, name):
        """Like on the web page: not at the start, not too often, never over the reply, not the same recording twice."""
        now = time.monotonic()
        takes = self.cues.get(name) or []
        gap = 7 if name in live_voice.NEUTRAL else 3
        if not takes or self.closed or now < self.speaking_until or now - self.last_cue < gap:
            return False
        options = [i for i in range(len(takes)) if (name, i) != self.last_take or len(takes) == 1]
        i = random.choice(options)
        self.last_cue, self.last_take = now, (name, i)
        self._send({"event": "media", "streamSid": self.sid, "media": {"payload": base64.b64encode(takes[i][0]).decode()}})
        return True

    def think_aloud(self, cancel, sent):
        """A tool runs and Daemon has not said anything yet: one short sound ("one sec"), so the line does not feel dead."""
        if not cancel.wait(0.6) and self.turn_running and not sent.is_set():
            self.play_cue("thinking")

    def interrupt(self):
        """Stops the reply. Called from the event loop (on_media), so the message is queued, not awaited."""
        self.cancel.when = time.time()                      # the server works out from this what the caller heard
        self.cancel.heard = self.heard_now()
        self.cancel.set()
        if self.cancel.heard and self.clips and backend.heard:   # also when the server had already sent the whole reply
            try:
                backend.heard(self.clips[0][0], *self.cancel.heard)
            except Exception as e:
                print("[phone] could not report the cut:", e)
        self.speaking_until = 0.0
        if not self.closed:
            self.loop.create_task(self.ws.send_text(json.dumps({"event": "clear", "streamSid": self.sid})))

    # -- how far the caller has heard: Twilio sends a "mark" back when the audio before it has played --
    def reset_marks(self):
        self.clips, self.done_seq, self.mark_at, self.first_at = [], -1, None, None

    def on_mark(self, name):
        try:
            turn, seq = (int(x) for x in str(name).split(":"))
        except ValueError:
            return
        if self.clips and turn == self.clips[0][0]:
            self.done_seq, self.mark_at = seq, time.time()

    def heard_now(self):
        """(seq of the clip that was playing, seconds into it), or None when nothing was sent yet."""
        if not getattr(self, "clips", None):
            return None
        nxt = self.done_seq + 1
        started = self.mark_at if self.mark_at is not None else self.first_at
        if nxt > self.clips[-1][1]:
            return (nxt, 0.0)                              # all sent audio was heard
        return (nxt, max(0.0, time.time() - started)) if started else (nxt, 0.0)

    # -- hearing the caller --
    def on_media(self, payload):
        announce.present("phone")
        x = resample(mulaw_decode(base64.b64decode(payload)), 8000, 16000)
        was_speaking = self.vad.speaking
        utt = self.vad.feed(x)
        uid = self.live_audio(x, was_speaking, utt) if self.live else None
        now = time.monotonic()
        if self.vad.speaking:
            self.last_active = now
            if now < self.speaking_until:                   # talking over the reply
                self.over_reply = self.over_reply or self.talk_since is None and not was_speaking
                self.talk_since = self.talk_since or now
                if now - self.talk_since >= self.barge_s and not self.only_listening(now - self.talk_since):
                    print("[phone] interrupted")
                    self.interrupt()
                    self.talk_since, self.over_reply = None, False
        else:
            self.talk_since = None
        if utt is not None:
            # a "yes" right at the end of the reply is an answer: only sounds well inside it can be listener sounds
            self.utterances.put((utt, uid, self.over_reply and now + 1.0 < self.speaking_until))
        if not self.vad.speaking:
            self.over_reply = False

    def only_listening(self, secs):
        """You talk over the reply: is it only "mm-hmm", "okay", "right"? With realtime words they decide; without any
        words yet it gets a little longer than barge_ms before the reply stops."""
        if self.live is None or not self.live.ready or secs >= self.barge_s + 0.9:
            return False
        words = self.rt_partial.strip()
        return not words or bool(live_voice.BACKCHANNEL.match(words))

    def live_audio(self, x, was_speaking, utt):
        """Streams the utterance to the realtime model and judges its pauses. Returns its number when it just ended."""
        v = self.vad
        if not was_speaking and v.speaking:                  # it starts: the pre-roll goes first
            self.rt_utt += 1
            self.rt_partial = ""
            self.live.put("start", self.rt_utt)
            self.rt_buf = list(v.rec)
            v.end_silence = wakeword.END_SILENCE
            self.was_quiet = False
        elif v.speaking:
            self.rt_buf.append(x)
        ended = was_speaking and not v.speaking
        if self.rt_buf and (ended or len(self.rt_buf) >= 5):  # 100 ms at a time
            self.live.put("audio", _pcm16(self.rt_buf))
            self.rt_buf = []
        if ended:
            self.live.put("commit", self.rt_utt)
            v.end_silence = wakeword.END_SILENCE
            return self.rt_utt if utt is not None else None    # too short: its words are not waited for
        if v.speaking:
            quiet = v.silence > 0
            if quiet and not self.was_quiet:
                self.pause_no += 1                              # a new pause
            if not quiet and self.was_quiet:
                v.end_silence = wakeword.END_SILENCE            # you went on: the last judgement no longer holds
            self.was_quiet = quiet
            if (quiet and v.silence >= JUDGE_AT and self.judged_no != self.pause_no and self.live.ready
                    and self.rt_partial.strip()):
                self.judged_no = self.pause_no
                v.end_silence = END_GOING_ON                    # until the judgement is back, do not cut you off
                self.loop.run_in_executor(None, self.judge, self.rt_partial, self.pause_no)
        return None

    toned = (None, "")

    def tone(self, parts, text):
        """How it was said (voice_tone.py). The same words keep the tone they got at the pause."""
        said = live_voice.words(text)
        if self.toned[0] != said:
            self.toned = (said, voice_tone.judge(np.concatenate(parts), text) if parts else "")
        return self.toned[1]

    def judge(self, text, pause_no):
        """In a helper thread: are you done, or only pausing? Sets how much more silence ends your turn."""
        try:
            tone = self.tone(list(self.vad.rec or ()), text)
            complete, cue, unsure = live_voice.decide_early(text, live_voice.backend.last_reply() or "", tone)
        except Exception as e:
            print("[phone] could not judge the pause:", e)
            complete, cue, unsure = False, None, False
        end = END_DONE if complete and not unsure else END_UNSURE if complete else END_GOING_ON
        print(f"[phone] pause: {text[-60:]!r} -> {('probably done' if unsure else 'done') if complete else 'going on'}"
              f"{live_stt.turn_text(self.live.relay) if self.live else ''}")

        def apply():
            if self.pause_no == pause_no and self.vad.speaking:
                self.vad.end_silence = end
        if cue and self.pause_no == pause_no and self.vad.speaking and len(self.vad.rec or ()) * FRAME_MS >= 2500:
            self.play_cue(cue)
        self.loop.call_soon_threadsafe(apply)

    # -- the conversation (runs in its own thread) --
    def worker(self):
        greeting = self.info.get("greeting")
        if greeting:
            if self.info.get("wait"):
                self.picked_up()
            self.say(greeting)
        while not self.closed:
            try:
                utt = self.utterances.get(timeout=0.5)
            except queue.Empty:
                self.maybe_news()
                continue
            if utt is None:
                return
            try:
                self.handle(*utt)
            except Exception as e:
                print("[phone] turn failed:", e)

    def picked_up(self):
        """Daemon rang you: a moment of quiet until the phone is at your ear. Your "hello" is let finish, and is not a question."""
        t0, heard, quiet = time.monotonic(), False, 0.0
        while not self.closed:
            time.sleep(0.05)
            waited = time.monotonic() - t0
            if waited > 7:                                      # someone keeps talking, or the line is noisy
                break
            if self.vad.speaking:
                heard, quiet = True, 0.0
                continue
            quiet += 0.05
            if waited >= self.answer_wait or heard and quiet >= 0.3:
                break
        while not self.utterances.empty():
            u = self.utterances.get_nowait()
            if u is None:                                       # hung up
                self.utterances.put(None)
                return
            if u[1] is not None:
                self.rt_final.pop(u[1], None)

    def maybe_news(self):
        """Nobody talks: the moment to say that a job is done (announce.py)."""
        now = time.monotonic()
        if backend.news and announce.waiting() and not self.vad.speaking and now > self.speaking_until + 1.2 and now - self.last_active > 1.2:
            self.run_turn(backend.news)

    def handle(self, audio, uid=None, over_reply=False):
        text = None
        if uid is not None:                                # the realtime words of this utterance, if they come in time
            box = self.rt_box(uid)
            box[0].wait(1.5)
            text = box[1]
            self.rt_final.pop(uid, None)
            if text is not None and not text.strip() and len(audio) > 16000:
                text = None                                # a second or more of speech but no words: transcribe it
            if text is not None:
                text = text.strip()
                print("[phone] you (realtime):", text)
        if text is None:
            text = (backend.transcribe(audio) or "").strip()
            print("[phone] you:", text)
        if not text or (text.lower().strip(" .!?,") in NOISE and len(audio) < 16000):
            text = ""                                      # noise: the server only goes on with a cut reply, if there is one
        if over_reply and (not text or live_voice.BACKCHANNEL.match(text)):
            print("[phone] only a listener sound over the reply:", repr(text))
            return
        if over_reply and time.monotonic() < self.speaking_until:      # short but meant ("stop"): the rest is not played
            self.speaking_until = 0.0
            self._send({"event": "clear", "streamSid": self.sid})
        if BYE.search(text):
            self.end_after = True
        if self.notice and text:                           # the first thing you say answers the call's message
            text = f'(Re: "{self.notice}")\n{text}'
            self.notice = ""
        audio = np.asarray(audio, dtype=np.float32)
        tone = self.tone([audio], text) if text else ""
        voice_tone.learn(audio, text)
        self.run_turn(lambda emit, cancel: backend.turn(text, True, emit, cancel), tone)

    def run_turn(self, turn, tone=""):
        """One turn: turn(emit, cancel) runs it, its voice goes to the caller."""
        self.cancel = threading.Event()
        cancel = self.cancel
        cancel.tone = tone
        self.turn_running = True
        self.reset_marks()

        sent, aloud = threading.Event(), []

        def emit(ev):
            if ev.get("type") == "tool_start" and self.cues and not aloud:       # once per answer
                aloud.append(1)
                threading.Thread(target=self.think_aloud, args=(cancel, sent), daemon=True).start()
            if ev.get("type") == "audio" and ev.get("audio") and not cancel.is_set():
                sent.set()
                secs = self.play_wav(base64.b64decode(ev["audio"]))
                if secs and ev.get("seq") is not None:
                    if self.first_at is None:
                        self.first_at = time.time()
                    self.clips.append((ev.get("turn", 0), ev["seq"], secs))
                    self._send({"event": "mark", "streamSid": self.sid, "mark": {"name": f"{ev.get('turn', 0)}:{ev['seq']}"}})

            if ev.get("type") == "audio_part" and not cancel.is_set():           # a sentence that is still being made (eleven_stream.py)
                sent.set()
                key = (ev.get("turn", 0), ev["seq"])
                secs = self.play_pcm(base64.b64decode(ev["audio"]), ev["rate"])
                if self.first_at is None:
                    self.first_at = time.time()
                if self.clips and self.clips[-1][:2] == key:
                    self.clips[-1] = (*key, self.clips[-1][2] + secs)
                else:
                    self.clips.append((*key, secs))
                if ev["last"]:
                    self._send({"event": "mark", "streamSid": self.sid, "mark": {"name": f"{key[0]}:{key[1]}"}})

        try:
            turn(emit, cancel)
        finally:
            self.turn_running = False
            self.last_active = time.monotonic()

    # -- timeouts, run from the async side --
    def over_time(self):
        return time.monotonic() - self.started > self.max_s

    def idle(self):
        now = time.monotonic()
        return (not self.turn_running and now > self.speaking_until
                and now - self.last_active > self.silence_s)

    def finished(self):
        return self.end_after and not self.turn_running and time.monotonic() > self.speaking_until + 0.8


# ═══════════════════════════════════════════════════
#  The web app (own port, only /phone/*)
# ═══════════════════════════════════════════════════
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@app.post("/hook/{tid}/{secret}")
async def public_hook(request: Request, tid: str, secret: str):
    """Webhooks from the internet (GitHub...), only when triggers.public_hooks is on."""
    import api_config
    if not model_config.triggers["public_hooks"]:
        return Response("not found", status_code=404)
    return await api_config.hook(request, tid, secret)


@app.get("/mcp-client.json")
def mcp_client_document():
    """Who Daemon is, for the sign-in services of MCP servers (mcp_oauth.py). They have to be able to read it."""
    import mcp_oauth
    if not mcp_oauth.public_doc_url():
        return Response("not found", status_code=404)
    return Response(json.dumps(mcp_oauth.public_doc()), media_type="application/json", headers={"Cache-Control": "max-age=300"})


def _twiml(body, status=200):
    return Response(content=f'<?xml version="1.0" encoding="UTF-8"?>{body}', status_code=status,
                    media_type="text/xml")


@app.post("/phone/incoming")
async def incoming(request: Request):
    """Twilio calls this when someone rings your Twilio number."""
    import twilio_call
    c, tw = _cfg(), twilio_call._cfg()
    form = {k: str(v) for k, v in (await request.form()).items()}
    url = c["url"] + "/phone/incoming"
    if not (c["enabled"] and tw["token"] and valid_signature(
            url, form, request.headers.get("x-twilio-signature", ""), tw["token"])):
        return _twiml("<Response><Reject/></Response>", 403)
    caller = re.sub(r"[\s\-()]", "", form.get("From", ""))
    if not tw["to"] or caller != tw["to"]:                  # only you
        print("[phone] rejected a call from", caller or "unknown")
        return _twiml("<Response><Reject/></Response>")
    if _busy.locked():
        return _twiml('<Response><Say>Daemon is busy right now.</Say></Response>')
    return _twiml(stream_twiml(greeting="Daemon here. What can I do for you?", wait=False))


@app.websocket("/phone/stream")
async def stream(ws: WebSocket):
    await ws.accept()
    loop = asyncio.get_running_loop()
    call = None
    watcher = None
    try:
        while True:
            msg = json.loads(await ws.receive_text())
            ev = msg.get("event")
            if ev == "start":
                start = msg.get("start") or {}
                info = take_token((start.get("customParameters") or {}).get("token"))
                if info is None:
                    print("[phone] stream refused: bad or reused token")
                    await ws.close(code=1008)
                    return
                if not _busy.acquire(blocking=False):
                    await ws.close(code=1013)
                    return
                try:
                    call = Call(ws, loop, info)
                except Exception:
                    _busy.release()                     # never leave the line "busy" forever
                    raise
                _current["call"] = call
                call.sid = start.get("streamSid") or msg.get("streamSid") or ""
                state["calls"] += 1
                state["last"] = time.strftime("%H:%M:%S")
                print("[phone] call connected")
                threading.Thread(target=call.worker, daemon=True, name="phone-worker").start()
                watcher = asyncio.create_task(_watch(call))
            elif ev == "mark" and call is not None:
                call.on_mark((msg.get("mark") or {}).get("name"))
            elif ev == "media" and call is not None:
                track = (msg.get("media") or {}).get("track", "inbound")
                if track == "inbound":
                    call.on_media(msg["media"]["payload"])
            elif ev == "stop":
                break
    except WebSocketDisconnect:
        pass
    except Exception as e:
        print("[phone] stream error:", e)
    finally:
        if watcher:
            watcher.cancel()
        if call is not None:
            call.closed = True
            announce.gone("phone")
            if not (call.turn_running and backend.hang_up and backend.hang_up(call.cancel)):       # else it finishes what you asked
                call.cancel.set()
            if call.live is not None:
                call.live.put("stop")
            call.utterances.put(None)
            _current["call"] = None
            _busy.release()
            print("[phone] call ended")


async def _watch(call):
    """Hangs up when time is up, nobody talks, or you said goodbye."""
    try:
        while not call.closed:
            await asyncio.sleep(0.5)
            why = None
            if call.over_time():
                why = "We have reached the time limit. Goodbye."
            elif call.idle():
                why = "I can't hear you anymore, so I'm hanging up. Goodbye."
            elif call.finished():
                why = ""
            if why is None:
                continue
            if why:
                await asyncio.get_running_loop().run_in_executor(None, call.say, why)
                await asyncio.sleep(max(0.0, call.speaking_until - time.monotonic()) + 0.8)
            call.closed = True
            await call.ws.close()
            return
    except Exception as e:
        print("[phone] watcher:", e)


# ═══════════════════════════════════════════════════
#  Own server on its own port, started from server.py
# ═══════════════════════════════════════════════════
_srv = {"server": None, "thread": None}


def start_server():
    c = _cfg()
    if not c["enabled"] or _srv["thread"]:
        return False
    try:
        import websockets          # noqa: F401  uvicorn needs one of these for the audio socket
    except ImportError:
        try:
            import wsproto         # noqa: F401
        except ImportError:
            if c["enabled"]:
                print("[phone] pip install websockets   (needed for phone calls)")
                return False
    import uvicorn
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=c["port"], log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True, name="phone-server")
    t.start()
    end = time.monotonic() + 8
    while not server.started and t.is_alive() and time.monotonic() < end:
        time.sleep(0.05)
    if not server.started:                       # most often: the port is already in use
        server.should_exit = True
        state["server"] = False
        print(f"[phone] bridge could not start on port {c['port']} (is it in use? change phone.port)")
        return False
    _srv.update(server=server, thread=t)
    state["server"] = True
    print(f"[phone] bridge listening on 127.0.0.1:{c['port']} (public: {c['url'] or 'public_url is not set'})")
    return True


def stop_server():
    srv, t = _srv["server"], _srv["thread"]
    if srv:
        srv.should_exit = True
        if t:
            t.join(timeout=5)
    _srv.update(server=None, thread=None)
    state["server"] = False
