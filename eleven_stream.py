"""The ElevenLabs voice as a stream: the sound starts while the rest of the sentence is still being made.

One connection (Text to Dialogue WebSocket) per reply. Its sentences go in one after the other, so the voice knows what it just
said and the tone carries over from sentence to sentence. Used for phone calls (elevenlabs.stream) and calls on
the page (elevenlabs.stream_web).

Needs an eleven_v3 / eleven_v4 model (eleven_v4_turbo). When anything goes wrong before a sentence has made a sound, that sentence and
the rest of the reply are spoken the usual way (elevenlabs_tts.py, then Edge, then the local voice).

The service does not say for certain which sound belongs to which sentence. A sentence counts as over when the service says so, when
its letters are all covered, or when nothing more comes. A guess that is a little early loses nothing: the late sound is
played in front of the next sentence, or at the end of the reply.
"""
import base64
import json
import re
import threading
import time
from urllib.parse import urlencode

import numpy as np

import elevenlabs_tts
import model_config

URL = "wss://api.elevenlabs.io/v1/text-to-dialogue/stream-input"      # tests point this at a local fake
RATE = elevenlabs_tts.RATE
BYTES = RATE * 2                              # per second
STEP = 480                                    # sound leaves in whole 10 ms steps (so 24 kHz divides evenly into 8 kHz)
FIRST = BYTES // 5 // STEP * STEP             # 0.2 s are collected before a sentence starts, against stutter
HOLD = BYTES * 3 // 100 // STEP * STEP        # the last 30 ms wait: they are faded out when nothing follows
OPEN_WAIT, SOUND_WAIT = 5, 8                  # seconds for the connection, for the first sound of a sentence
IDLE = 15                                     # the service hangs up after 20 s without a message (a tool that ran long): a new one
AHEAD = 6                                     # seconds of voice made in advance: enough against hiccups, and little is lost when you interrupt
REST = 600                                    # after a failure the usual way is used for this long
_rest = {"until": 0.0, "for": None}
_lock = threading.Lock()


class StreamError(Exception):
    pass


def _what():
    c = model_config.elevenlabs
    return c["api_key"], c["model"], c["voice_id"]


def usable(web=False):
    c = model_config.elevenlabs
    if not c["stream_web" if web else "stream"] or not c["model"].startswith(("eleven_v3", "eleven_v4")) or model_config.edge_tts["primary"]:
        return False
    if _rest["until"] > time.time() and _rest["for"] == _what():       # new settings are tried at once
        return False
    return elevenlabs_tts.state()[0]


def _fail(why, secs=REST):
    with _lock:
        _rest.update({"until": time.time() + secs, "for": _what()})
    print(f"[voice-stream] {why}; speaking sentence by sentence for {secs} s")


def seconds(text):
    """About how long it takes to say."""
    return max(0.4, len(text) / 15)


def _letters(text):
    return sum(ch.isalnum() for ch in text)


class Stream:
    """The voice of one reply. say() and finish() yield PCM (16-bit mono, RATE)."""

    def __init__(self):
        self.ws, self.error, self.used = None, "", 0.0
        self.dead = False
        self.ready = threading.Event()
        self.said, self.first, self.ends, self.open_end = 0, None, [], False
        self.t0 = time.time()
        self.opened = 0.0
        threading.Thread(target=self._open, daemon=True, name="voice-stream").start()     # ready when the first sentence is

    def _open(self):
        try:
            from websockets.sync.client import connect
            c = model_config.elevenlabs
            q = {"model_id": c["model"], "output_format": f"pcm_{RATE}", "sync_alignment": "true"}
            if c["language"]:
                q["language_code"] = c["language"]
            self.voice = elevenlabs_tts.resolve_voice()
            ws = connect(URL + "?" + urlencode(q), additional_headers={"xi-api-key": c["api_key"]}, open_timeout=OPEN_WAIT,
                         close_timeout=1, max_size=2**23)
            ws.send(json.dumps({"voices": [self.voice]}))
            self.ws, self.used, self.opened = ws, time.time(), time.time() - self.t0
            if self.dead:                               # cut off while it was connecting
                self._hang_up()
        except Exception as e:
            code = getattr(getattr(e, "response", None), "status_code", "")
            self.error = f"could not connect ({type(e).__name__} {code}: {str(e)[:120]})"
        finally:
            self.ready.set()

    def _hang_up(self):
        ws, self.ws = self.ws, None
        if ws is not None:
            threading.Thread(target=self._bye, args=(ws,), daemon=True).start()

    @staticmethod
    def _bye(ws):
        try:
            ws.close()
        except Exception:
            pass

    def close(self):
        self.dead = True
        self._hang_up()
        if self.said:
            print(f"[voice-stream] {self.said} sentences, connected in {self.opened:.2f} s, first sound {self.first or 0:.2f} s after its text "
                  f"(ends: {', '.join(self.ends[:6])})")

    def keep(self):
        """Nothing to say for a moment: keeps the connection, and with it the tone."""
        if self.ws is not None and 8 < time.time() - self.used < IDLE:
            try:
                self.ws.send('{"keep_alive": true}')
                self.used = time.time()
            except Exception:
                pass                                     # say() notices and opens a new one

    def _recv(self, wait):
        """The next message, or None when nothing came in time."""
        try:
            raw = self.ws.recv(timeout=wait)
        except TimeoutError:
            return None
        except Exception as e:
            raise StreamError(f"the connection broke ({type(e).__name__}: {str(e)[:100]})")
        try:
            m = json.loads(raw)
        except ValueError:
            return {}
        if m.get("error"):
            raise StreamError(f"{m['error']}: {str(m.get('message') or '')[:140]}")
        return m

    def _give_up(self, e, cancel):
        self.dead = True
        self._hang_up()
        if not cancel.is_set():
            _fail(str(e))

    def say(self, text, cancel, plain=None):
        """The sound of one sentence. StreamError = it made none, speak it the usual way."""
        if self.dead:
            raise StreamError("closed")
        end = time.time() + OPEN_WAIT + 1
        while not self.ready.wait(0.05):
            if cancel.is_set():
                return
            if time.time() > end:
                self.error = "no connection in time"
                break
        if self.ws is not None and time.time() - self.used > IDLE:
            self._hang_up()
            self._open()
        if self.ws is None:
            e = StreamError(self.error or "no connection")
            self._give_up(e, cancel)
            raise e
        if not elevenlabs_tts.room(len(text)):               # credits or your own limit: that way explains itself
            self.dead = True
            raise StreamError("no credits left")
        t0, plain = time.time(), plain if plain is not None else text
        out = _Smooth()
        made = False
        try:
            try:
                self.ws.send(json.dumps({"inputs": [{"text": text.strip() + " ", "voice_id": self.voice, "new_turn": False}], "flush": True}))
            except Exception as e:
                raise StreamError(f"the connection broke ({type(e).__name__})")
            self.used = time.time()
            elevenlabs_tts.spoke(len(text))
            self.said += 1
            want, got, size, last, how = _letters(plain), 0, 0, time.time(), ""
            while not how:
                if cancel.is_set():
                    return
                m = self._recv(0.05)
                now = time.time()
                if m is None or not m:
                    quiet = now - last
                    if not size:
                        if quiet > SOUND_WAIT:
                            raise StreamError(f"no sound within {SOUND_WAIT} s")
                    elif want and got >= want and quiet > 0.25:
                        how = "letters"
                    elif quiet > (0.4 if size / BYTES > 0.7 * seconds(plain) else 1.2):
                        how = "quiet"
                    continue
                if m.get("audio"):
                    pcm = base64.b64decode(m["audio"])
                    if not size and self.first is None:
                        self.first = now - t0
                    size, last = size + len(pcm), now
                    got += _letters("".join((m.get("alignment") or {}).get("chars") or []))
                    for x in out.feed(pcm):
                        made = True
                        yield x
                if m.get("is_final_audio_for_turn") and size:
                    how = "told"
                if m.get("is_final"):
                    how = "closed"
                    self.dead = True
            self.ends.append(how)
            self.open_end = how in ("letters", "quiet")
            for x in out.end():
                made = True
                yield x
        except StreamError as e:
            self._give_up(e, cancel)
            if not made:
                raise
            for x in out.end():
                yield x

    def finish(self, cancel):
        """After the last sentence: what was still on its way."""
        if self.ws is None or self.dead or not self.open_end or cancel.is_set():
            return
        out, last, end = _Smooth(), time.time(), time.time() + 6
        try:
            self.ws.send(json.dumps({"close_socket": True}))
            while time.time() < end and time.time() - last < 1 and not cancel.is_set():
                m = self._recv(0.05)
                if m and m.get("audio"):
                    last = time.time()
                    yield from out.feed(base64.b64decode(m["audio"]))
                if m and m.get("is_final"):
                    break
        except Exception:
            pass                                             # everything was said already
        if not cancel.is_set():
            yield from out.end()


class _Smooth:
    """Whole 10 ms steps, a small reserve at the start, and no click at the end."""

    def __init__(self):
        self.buf, self.started = b"", False

    def feed(self, pcm):
        self.buf += pcm
        if len(self.buf) < (HOLD + STEP if self.started else HOLD + FIRST):
            return
        n = (len(self.buf) - HOLD) // STEP * STEP
        self.started = True
        head, self.buf = self.buf[:n], self.buf[n:]
        yield head

    def end(self):
        if not self.buf:
            return
        x = np.frombuffer(self.buf[: len(self.buf) // 2 * 2], dtype="<i2").astype(np.float32)
        n = min(len(x), HOLD // 2)
        if n:
            x[-n:] *= np.linspace(1.0, 0.0, n, dtype=np.float32)
        self.buf = b""
        raw = x.astype("<i2").tobytes() + bytes(BYTES * 8 // 100)
        yield raw + bytes(-len(raw) % STEP)
