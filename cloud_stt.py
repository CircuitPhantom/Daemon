"""Speech-to-text in the cloud (Groq, OpenAI or any /audio/transcriptions API, or ElevenLabs Scribe), with automatic
fallback to the local Whisper.

Useful when the computer running Daemon is slow at Whisper (phone calls, dashboard voice). config.yaml:

  stt_cloud:
    enabled: true
    provider: openai                              # openai: the /audio/transcriptions API below (Groq, OpenAI...)
                                                  # elevenlabs: ElevenLabs Scribe with the elevenlabs key; the API below
                                                  #   (if set) is then the backup and does the quick live checks (live_voice.py)
    base_url: https://api.groq.com/openai/v1     # Groq has a free tier; OpenAI: https://api.openai.com/v1
    api_key: "gsk_..."                            # .env: DAEMON_STT_CLOUD_API_KEY
    model: whisper-large-v3-turbo                 # OpenAI: whisper-1 or gpt-4o-mini-transcribe
    elevenlabs_model: scribe_v3                  # when it is refused, scribe_v2 is used
    language: ""                                  # e.g. "tr" or "en"; empty = detected (a fixed language is faster and safer for short phrases)
    timeout: 20

If a service fails (key, limit, network) the next one is used for a while (ElevenLabs -> the API -> the local Whisper),
then it is tried again.
"""
import io
import json
import threading
import time
import urllib.error
import urllib.request
import uuid
import wave

import numpy as np

import model_config

COOLDOWN = {"key": 600, "rate": 30, "network": 30}
ELEVEN_URL = "https://api.elevenlabs.io/v1/speech-to-text"
_lock = threading.Lock()
_s = {"down_until": 0.0, "reason": "", "last_ok": 0.0}            # the /audio/transcriptions API
last_used = [""]                                                  # the model of the last transcription, for the log
_refused = set()                                                 # ElevenLabs models this account cannot use
_e = {"down_until": 0.0, "reason": "", "last_ok": 0.0}            # ElevenLabs Scribe


def api_ready():
    """The /audio/transcriptions API (Groq, OpenAI...) is set up."""
    c = model_config.stt_cloud
    return bool(c["enabled"] and c["api_key"] and c["base_url"])


def eleven_ready():
    c = model_config.stt_cloud
    return bool(c["enabled"] and c["provider"] == "elevenlabs" and model_config.elevenlabs["api_key"])


def _up(st):
    with _lock:
        return st["down_until"] <= time.time()


def usable():
    return (eleven_ready() and _up(_e)) or (api_ready() and _up(_s))


def reset():
    with _lock:
        _s.update(down_until=0.0, reason="")
        _e.update(down_until=0.0, reason="")


def status():
    c = model_config.stt_cloud
    active = usable()                                  # outside the lock: usable() takes it too
    with _lock:
        left = max(0, int(_s["down_until"] - time.time()))
        eleft = max(0, int(_e["down_until"] - time.time()))
        out = {"enabled": c["enabled"], "configured": bool(c["api_key"]) or eleven_ready(), "model": c["model"],
               "provider": c["provider"], "active": active, "why": _s["reason"], "retry_in": left}
        if c["provider"] == "elevenlabs":
            out.update(model=c["elevenlabs_model"], eleven_why=_e["reason"], eleven_retry_in=eleft)
        return out


def wav(audio, rate=16000):
    pcm = (np.clip(np.asarray(audio, dtype=np.float32), -1, 1) * 32767).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


def _multipart(fields, filename, data):
    b = uuid.uuid4().hex
    out = io.BytesIO()
    for k, v in fields.items():
        out.write(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    out.write(f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\nContent-Type: audio/wav\r\n\r\n'.encode())
    out.write(data + f"\r\n--{b}--\r\n".encode())
    return out.getvalue(), f"multipart/form-data; boundary={b}"


def _classify(e):
    if isinstance(e, urllib.error.HTTPError):
        if e.code in (401, 403, 404):
            return "key", f"the speech-to-text service refused the key or model ({e.code})"
        if e.code == 429:
            return "rate", "speech-to-text rate limit"
        return "network", f"speech-to-text error {e.code}"
    return "network", f"{type(e).__name__}: {e}"


def _api(audio, prompt, lang, timeout, service=None):
    """service: (base_url, api_key, model) instead of stt_cloud's (live_voice's own service for the quick checks)."""
    c = model_config.stt_cloud
    base, key, model = service or (c["base_url"], c["api_key"], c["model"])
    fields = {"model": model, "response_format": "json", "temperature": "0"}
    language = lang or c["language"]
    if language:
        fields["language"] = language
    if prompt:
        fields["prompt"] = prompt[:200]
    body, ctype = _multipart(fields, "speech.wav", wav(audio))
    req = urllib.request.Request(base.rstrip("/") + "/audio/transcriptions", data=body, method="POST", headers={
        "Authorization": "Bearer " + key, "Content-Type": ctype, "User-Agent": "daemon/1.0"})
    with urllib.request.urlopen(req, timeout=timeout or c["timeout"]) as r:
        return str(json.loads(r.read()).get("text", "")).strip()


def _eleven(audio, prompt, lang, timeout):
    c = model_config.stt_cloud
    model = c["elevenlabs_model"] or "scribe_v3"
    if model in _refused:
        model = "scribe_v2"
    fields = {"model_id": model, "tag_audio_events": "false"}
    language = lang or c["language"]
    if language:
        fields["language_code"] = language
    body, ctype = _multipart(fields, "speech.wav", wav(audio))
    req = urllib.request.Request(ELEVEN_URL, data=body, method="POST", headers={
        "xi-api-key": model_config.elevenlabs["api_key"], "Content-Type": ctype, "User-Agent": "daemon/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout or c["timeout"]) as r:
            return str(json.loads(r.read()).get("text", "")).strip()
    except urllib.error.HTTPError as e:
        if e.code not in (400, 422) or model == "scribe_v2" or b"model" not in e.read(2000).lower():
            raise
    print(f"[stt-cloud] ElevenLabs does not accept the model {model}: using scribe_v2")
    _refused.add(model)
    return _eleven(audio, prompt, lang, timeout)


def transcribe_with(service, audio, lang="", timeout=None):
    """One try on a given /audio/transcriptions service (base_url, api_key, model); no cooldowns, raises on failure."""
    return _api(audio, None, lang, timeout, service)


def transcribe(audio, prompt=None, lang="", quiet=False, timeout=None, peek=False):
    """Text of a float32 16 kHz array. Raises when every cloud service failed (the caller then uses the local Whisper).
    quiet: a failure does not switch the other callers to another service (used by live_voice's quick peeks).
    peek: a quick live check: the /audio/transcriptions API (Groq) first, so ElevenLabs credits go to the real turns."""
    order = []
    if eleven_ready():
        order.append(("elevenlabs", _eleven, _e))
    if api_ready():
        order.append(("api", _api, _s))
    if peek:
        order.reverse()
    if not quiet:
        order = [o for o in order if _up(o[2])]
    if not order:
        raise RuntimeError("no cloud speech-to-text is set up or available")
    last = None
    for name, fn, st in order:
        try:
            text = fn(audio, prompt, lang, timeout)
        except Exception as e:
            last = e
            if quiet:
                continue
            kind, reason = _classify(e)
            with _lock:
                st.update(down_until=time.time() + COOLDOWN[kind], reason=reason)
            nxt = "the next service" if (name, fn, st) != order[-1] else "the local Whisper"
            print(f"[stt-cloud] {'ElevenLabs' if name == 'elevenlabs' else 'the API'}: {reason}; using {nxt} for now")
            continue
        with _lock:
            st.update(last_ok=time.time(), reason="")
        last_used[0] = model_config.stt_cloud["elevenlabs_model" if name == "elevenlabs" else "model"]
        if name == "elevenlabs" and not quiet:
            print(f"[stt-cloud] ElevenLabs {model_config.stt_cloud['elevenlabs_model']}")
        return text
    raise last
