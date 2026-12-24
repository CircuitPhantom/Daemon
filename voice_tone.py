"""How you said it, not only what: whispering, or talking fast because you are in a hurry.

Daemon then whispers back, or answers in a sentence (conversation.py puts one line about it in front of your message and
makes the voice quieter). It is worked out here from the sound itself, no service is asked:
  whisper   the vocal cords are still, so the sound has no pitch: almost no part of it repeats 70 to 400 times a second.
            The loudness is not used, browsers and phones even it out
  hurry     clearly more syllables per second than usual, and than YOU usually speak (the last 30 longer things you said)

config.yaml: live_voice.match_tone (default true).
"""
import collections
import re
import statistics
import threading

import numpy as np

import model_config

RATE = 16000
FRAME, HOP = 640, 320                       # 40 ms, every 20 ms
MAX_SECONDS = 20                            # only the end of something very long is looked at
WHISPER_ACTIVE = 0.6                        # seconds of sound needed before it can count as a whisper
WHISPER_VOICED = 0.10                       # normal speech has pitch in about half of it or more
HURRY_RATE, HURRY_FACTOR = 6.0, 1.3         # syllables per second; times your own usual rate
_rates = collections.deque(maxlen=30)
_lock = threading.Lock()

NOTES = {
    "whisper": "The user is whispering. Whisper back: calm, short sentences, nothing loud or excited.",
    "hurry": "The user talks fast, as if in a hurry. Give only the answer, in one or two short sentences: no small talk, "
             "no follow-up question unless you cannot go on without it.",
}


def _runs(mask, gap):
    """The mask with holes of up to `gap` frames filled (the short stops inside words and between them)."""
    m = mask.copy()
    on = np.nonzero(mask)[0]
    for a, b in zip(on, on[1:]):
        if 1 < b - a <= gap + 1:
            m[a:b] = True
    return m


def measure(audio):
    """{"active": seconds with sound, "speech": the same with short stops filled in, "voiced": part of it that has a pitch}"""
    x = np.asarray(audio, dtype=np.float32)[-RATE * MAX_SECONDS:]
    if x.size < FRAME * 4:
        return {"active": 0.0, "speech": 0.0, "voiced": 1.0}
    n = 1 + (x.size - FRAME) // HOP
    frames = np.lib.stride_tricks.sliding_window_view(x, FRAME)[::HOP][:n]
    frames = frames - frames.mean(axis=1, keepdims=True)
    level = np.sqrt((frames ** 2).mean(axis=1))
    top = float(np.percentile(level, 95))
    floor = float(np.percentile(level, 10))
    active = level > max(0.002, top * 0.12, min(floor * 2.5, top * 0.5))
    if not active.any():
        return {"active": 0.0, "speech": 0.0, "voiced": 1.0}
    spec = np.fft.rfft(frames[active] * np.hanning(FRAME), 2048, axis=1)
    freq = np.fft.rfftfreq(2048, 1 / RATE)
    spec[:, (freq < 60) | (freq > 1200)] = 0                    # the pitch and its first overtones
    ac = np.fft.irfft(np.abs(spec) ** 2, axis=1)
    win = np.fft.irfft(np.abs(np.fft.rfft(np.hanning(FRAME), 2048)) ** 2)
    lo, hi = RATE // 400, RATE // 70
    norm = ac[:, lo:hi] / np.maximum(ac[:, :1], 1e-12) / (win[lo:hi] / win[0])
    voiced = float((norm.max(axis=1) > 0.75).mean())
    return {"active": float(active.sum() * HOP / RATE), "speech": float(_runs(active, 12).sum() * HOP / RATE), "voiced": voiced}


def syllables(text):
    t = text.lower()
    if (model_config.stt_cloud.get("language") or "en").startswith("en"):
        t = re.sub(r"(?<=[^\W\d_]{2})e\b", "", t)               # the silent e of "time"
    return len(re.findall(r"[aeiouyàâäéèêëîïôöùûüıáíóú]+", t)) + 2 * len(re.findall(r"\d", t))


def _rate(audio, text, m):
    """Syllables per second, or None when it is too short (or longer than what was measured) to say."""
    syl = syllables(text or "")
    if len(audio) > RATE * MAX_SECONDS or syl < 10 or m["speech"] < 1.0:
        return None
    return syl / m["speech"]


def learn(audio, text):
    """A whole turn: its speed counts for what is usual for you."""
    if model_config.live_voice.get("match_tone") and len(audio):
        rate = _rate(audio, text, measure(audio))
        if rate:
            with _lock:
                _rates.append(rate)


def judge(audio, text):
    """"whisper", "hurry" or "" for a recording (float32, 16 kHz) and its words."""
    if not model_config.live_voice.get("match_tone") or audio is None or not len(audio):
        return ""
    try:
        m = measure(audio)
    except Exception as e:
        print("[tone] could not measure:", e)
        return ""
    if m["active"] >= WHISPER_ACTIVE and m["voiced"] < WHISPER_VOICED:
        return "whisper"
    rate = _rate(audio, text, m)
    if rate is None:
        return ""
    with _lock:
        usual = statistics.median(_rates) if len(_rates) >= 5 else 0
    return "hurry" if rate > max(HURRY_RATE, usual * HURRY_FACTOR if usual else HURRY_RATE + 0.5) else ""


def note(tone):
    return NOTES.get(tone, "")
